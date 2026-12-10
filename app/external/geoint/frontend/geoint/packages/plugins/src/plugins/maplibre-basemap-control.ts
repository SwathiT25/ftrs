import { useAppStore } from "@geoint/core";
import {
  BasemapControl,
  DEFAULT_BASEMAPS,
  DEFAULT_BASEMAP_PROVIDERS,
  type BasemapChangeEvent,
  type BasemapDefinition,
  type BasemapControlEventPayload,
  type BasemapControlOptions,
  type ManagedRasterBasemap,
} from "maplibre-gl-basemap-control";
import type { GeoIntAppAPI, GeoIntMapControlPosition, GeoIntPlugin } from "../types";

/**
 * Provider ids this control offers that need no paid/billed account: OSM,
 * CARTO, and OpenFreeMap. Every other provider the package ships (Google,
 * Mapbox, TomTom, HERE, Amazon Location, MapTiler, Protomaps' hosted service,
 * Stadia/Stamen) needs an API key tied to a billed account, so GeoInt never
 * offers them here — this control passes no credentials at all and filters
 * the catalog down to just the free providers instead of surfacing basemaps
 * that would only ever show a "missing key" error.
 *
 * Esri is deliberately excluded too, even though its basemaps here need no
 * key: this package's "esri" provider is `server.arcgisonline.com`'s standard
 * World_Imagery/World_Street_Map/etc. MapServer endpoints, which this codebase
 * excludes everywhere else for ambiguous/restrictive terms (see the Earth
 * Satellite/OSM basemaps in ellipsoids.ts, which use USGS's public-domain
 * imagery instead) — kept consistent here even though this control isn't
 * currently registered (see usePlugins.ts).
 */
const FREE_BASEMAP_PROVIDERS = new Set(["osm", "carto", "openfreemap"]);

const FREE_BASEMAPS = DEFAULT_BASEMAPS.filter((basemap) =>
  FREE_BASEMAP_PROVIDERS.has(basemap.provider),
);
const FREE_BASEMAP_PROVIDER_LIST = DEFAULT_BASEMAP_PROVIDERS.filter((provider) =>
  FREE_BASEMAP_PROVIDERS.has(provider.id),
);

let basemapControlPosition: GeoIntMapControlPosition = "top-left";

/**
 * User-facing strings the panel cannot translate itself. Defaults are English;
 * the desktop shell pushes translated values via {@link setBasemapControlLabels}
 * since this package is framework-agnostic and has no direct access to
 * react-i18next.
 */
export interface BasemapControlLabels {
  /**
   * Builds the confirmation shown before a style basemap replaces the stacked
   * raster basemaps, given the style basemap name and how many will be removed
   * (always at least one).
   */
  confirmStyleReplace: (basemapName: string, count: number) => string;
}

let labels: BasemapControlLabels = {
  confirmStyleReplace: (basemapName, count) =>
    count === 1
      ? `Switching to "${basemapName}" replaces the whole map style and will remove the stacked basemap you added. Continue?`
      : `Switching to "${basemapName}" replaces the whole map style and will remove the ${count} stacked basemaps you added. Continue?`,
};

/** Override the panel strings (called from the app layer with translated text). */
export function setBasemapControlLabels(next: Partial<BasemapControlLabels>): void {
  labels = { ...labels, ...next };
}

let basemapControl: BasemapControl | null = null;
// GeoInt layer ids of registered raster basemaps, keyed by basemap id. In
// multiple mode several raster basemaps can be registered at once.
const registeredRasterLayers = new Map<string, string>();
// The most recent style-basemap swap and the background style URL it replaced,
// so a failed provider style (e.g. an Amazon Location basemap with an invalid
// API key) can roll the background back instead of leaving a blank map. The
// control restores the previous basemap itself when that was one of its own
// style basemaps, but it cannot know GeoInt's background style when the
// previous basemap was a stacked raster, so GeoInt keeps this fallback. See
// opengeos/GeoInt#913.
let styleChangeFallback: { attemptedUrl: string; previousUrl: string } | null = null;

export const BASEMAP_CONTROL_PLUGIN_ID = "maplibre-gl-basemap-control";

/**
 * The live BasemapControl instance while the plugin is active, or null when it
 * is deactivated. Mirrors getActiveTimeSliderControl; used by tests to assert
 * the panel state seeded on (re)activation.
 */
export function getActiveBasemapControl(): BasemapControl | null {
  return basemapControl;
}

export const maplibreBasemapControlPlugin: GeoIntPlugin = {
  id: BASEMAP_CONTROL_PLUGIN_ID,
  name: "Basemaps",
  version: "0.3.0",
  activate: (app: GeoIntAppAPI) => {
    if (!basemapControl) {
      basemapControl = new BasemapControl(getBasemapControlOptions(app));
      basemapControl.on("basemapchange", (event) => {
        handleBasemapChange(app, event);
      });
      basemapControl.on("basemapremove", (event) => {
        handleBasemapRemove(app, event);
      });
      basemapControl.on("error", (event) => {
        handleBasemapError(app, event);
      });
    }

    const added = app.addMapControl(basemapControl, basemapControlPosition);
    if (!added) {
      basemapControl = null;
      return false;
    }
    // Re-link raster basemap layers restored from a reopened project (or kept
    // from a previous activation in this session) so that a later switch to a
    // style basemap or a removal can unregister them (the module state does not
    // survive a new session).
    relinkRestoredRasterBasemaps();
    // Seed the fresh control instance with every basemap already on the map —
    // the active style basemap plus any stacked rasters we just relinked — so
    // the reopened panel highlights them as active and a re-click on a stacked
    // raster removes it. Without the raster ids the new instance only knows the
    // style basemap and shows restored overlays as inactive. When rasters are
    // stacked the map is in overlay mode, so restore that too.
    const activeStyleId = getBasemapIdForStyleUrl(app.getActiveBasemap());
    const stackedRasterIds = [...registeredRasterLayers.keys()];
    const activeBasemapIds = [
      ...new Set(
        [activeStyleId, ...stackedRasterIds].filter((id): id is string => typeof id === "string"),
      ),
    ];
    basemapControl.setState({
      activeBasemapId: activeStyleId,
      activeBasemapIds,
      ...(stackedRasterIds.length > 0 ? { allowMultiple: true } : {}),
    });
    setTimeout(() => basemapControl?.expand(), 0);
  },
  deactivate: (app: GeoIntAppAPI) => {
    if (!basemapControl) return;
    // Closing the control must not throw away the stacked raster basemaps the
    // user assembled — they are real layers in the Layers panel. Keep them in
    // the store and only drop the module-level link tracking; a later
    // reactivation relinks them from the store via relinkRestoredRasterBasemaps
    // (the same path a reopened project takes). See #1113 follow-up.
    registeredRasterLayers.clear();
    app.removeMapControl(basemapControl);
    basemapControl = null;
    // Drop any pending style-failure fallback so a later reactivation cannot
    // act on it against a fresh control instance.
    styleChangeFallback = null;
  },
  getMapControlPosition: () => basemapControlPosition,
  setMapControlPosition: (app: GeoIntAppAPI, position: GeoIntMapControlPosition) => {
    basemapControlPosition = position;
    if (!basemapControl) return;
    app.removeMapControl(basemapControl);
    const added = app.addMapControl(basemapControl, basemapControlPosition);
    if (!added) return false;
    basemapControl.setState({
      activeBasemapId: getBasemapIdForStyleUrl(app.getActiveBasemap()),
    });
    setTimeout(() => basemapControl?.expand(), 0);
  },
};

function getBasemapControlOptions(app: GeoIntAppAPI): BasemapControlOptions {
  return {
    collapsed: false,
    position: basemapControlPosition,
    title: "Basemaps",
    // No provider credentials are ever passed here (see FREE_BASEMAP_PROVIDERS
    // above) -- only free providers are offered, and none of them need a key.
    basemaps: FREE_BASEMAPS,
    providers: FREE_BASEMAP_PROVIDER_LIST,
    includeDefaultBasemaps: false,
    // A style basemap (e.g. OpenFreeMap 3D) swaps the whole map style and so
    // discards every stacked raster basemap. In stack mode that silently wiped
    // a carefully assembled stack, so confirm before the rasters are lost. See
    // issue #551.
    confirmStyleReplace: ({ basemap, replacedBasemapIds }) => {
      const count = replacedBasemapIds.length;
      // Nothing stacked to lose: never prompt (and avoids a "remove 0" message).
      if (count === 0) return true;
      // Native dialog, matching the existing window.confirm usage in the shell.
      // In a sandboxed cross-origin iframe (e.g. the Jupyter embed) confirm is
      // suppressed and returns false, so the switch is simply blocked there.
      // That fails safe: the stacked basemaps are kept and nothing is lost.
      return window.confirm(labels.confirmStyleReplace(basemap.name, count));
    },
  };
}

function handleBasemapChange(app: GeoIntAppAPI, event: BasemapControlEventPayload): void {
  // Narrows the BasemapControlEventPayload union so event.basemap is accessible.
  if (event.type !== "basemapchange") return;
  // Any fresh user selection (a different style, or a raster overlay) supersedes
  // a pending style-failure fallback, so drop it here before the early returns
  // below. The control's own rollback carries `restored` and must keep it.
  if (!event.restored) styleChangeFallback = null;
  const { source } = event.basemap;
  if (source.type === "raster") {
    registerRasterBasemap(app, event.basemap, event);
    return;
  }
  // Only a style/vector-style basemap actually replaces the whole map style
  // (and so drops every managed raster overlay). Bail out on any other type
  // before touching the layer manager, so an unrecognized future source type
  // does not evict the raster overlays without replacing the style.
  if (source.type !== "style" && source.type !== "vector-style") return;
  // Provider style basemaps (Amazon Location, MapTiler, Mapbox, ...) carry a
  // templated source.url with `{api-key}`/`{aws-region}` placeholders that the
  // control substitutes from the user's credentials. Apply the resolved URL the
  // control reports rather than the raw template, which would otherwise reach
  // MapLibre unsubstituted and fail to load, blanking the map. Plain style
  // basemaps have no placeholders and report no resolvedStyleUrl, so fall back
  // to source.url. See opengeos/GeoInt#913.
  const styleUrl = event.resolvedStyleUrl ?? source.url;
  // Remember the background to roll back to if this style fails to load, but not
  // for the control's own rollback event (which carries `restored`), so a failed
  // swap's fallback survives the rollback that follows it.
  if (!event.restored) {
    styleChangeFallback = {
      attemptedUrl: styleUrl,
      previousUrl: app.getActiveBasemap(),
    };
  }
  unregisterAllRasterBasemaps(app);
  app.setBasemap(styleUrl);
}

// Roll the background style back when a provider style basemap fails to load
// (e.g. an invalid API key 403s its tiles). The control restores the previous
// basemap itself when that was one of its own style basemaps; this backstop
// covers the case it cannot — when the replaced background was a GeoInt style
// the control does not own (the user had a raster basemap stacked on top). Only
// acts when the failed style is still applied, so it never clobbers a newer
// successful change. See opengeos/GeoInt#913.
function handleBasemapError(app: GeoIntAppAPI, event: BasemapControlEventPayload): void {
  if (event.type !== "error") return;
  const fallback = styleChangeFallback;
  if (!fallback) return;
  styleChangeFallback = null;
  if (app.getActiveBasemap() !== fallback.attemptedUrl) return;
  if (fallback.previousUrl && fallback.previousUrl !== fallback.attemptedUrl) {
    app.setBasemap(fallback.previousUrl);
  }
}

function handleBasemapRemove(app: GeoIntAppAPI, event: BasemapControlEventPayload): void {
  // Narrows the BasemapControlEventPayload union so event.basemap is accessible.
  if (event.type !== "basemapremove") return;
  const layerId = registeredRasterLayers.get(event.basemap.id);
  if (!layerId) return;
  app.unregisterExternalNativeLayer?.(layerId);
  registeredRasterLayers.delete(event.basemap.id);
}

function registerRasterBasemap(
  app: GeoIntAppAPI,
  basemap: BasemapDefinition,
  event: BasemapChangeEvent,
): void {
  if (basemap.source.type !== "raster") return;
  const managedRaster = getManagedRaster(event, basemap);
  if (!managedRaster || !app.registerExternalNativeLayer) return;

  const layerId = `basemap-${basemap.id}`;
  // In replace mode the control keeps a single raster basemap, so drop any
  // other registered raster basemaps. In add mode they stack, so keep them; if
  // this basemap is already registered (a duplicate add event), there is
  // nothing to do.
  if (event.mode !== "add") {
    unregisterRasterBasemapsExcept(app, basemap.id);
  } else if (registeredRasterLayers.has(basemap.id)) {
    return;
  }

  app.registerExternalNativeLayer({
    id: layerId,
    name: basemap.name,
    type: "raster",
    source: {
      attribution: basemap.attribution,
      maxzoom: basemap.source.maxzoom,
      minzoom: basemap.source.minzoom,
      scheme: basemap.source.scheme,
      sourceId: managedRaster.sourceId,
      tileSize: basemap.source.tileSize ?? 256,
      tiles: basemap.source.tiles,
      type: "raster",
    },
    nativeLayerIds: [managedRaster.layerId],
    sourceId: managedRaster.sourceId,
    sourceIds: [managedRaster.sourceId],
    beforeId: managedRaster.beforeId,
    metadata: {
      basemapId: basemap.id,
      basemapProvider: basemap.provider,
      category: basemap.category,
      externalNativeLayer: true,
      identifiable: false,
      sourceKind: "maplibre-basemap-control",
      // Tile URL template lives in metadata, not sourcePath, which is reserved
      // for local file paths (GeoJSON, FlatGeobuf, etc.).
      tileType: "raster",
      tileUrl: basemap.source.tiles.length > 0 ? basemap.source.tiles[0] : undefined,
    },
  });
  registeredRasterLayers.set(basemap.id, layerId);
}

function unregisterAllRasterBasemaps(app: GeoIntAppAPI): void {
  for (const layerId of registeredRasterLayers.values()) {
    app.unregisterExternalNativeLayer?.(layerId);
  }
  registeredRasterLayers.clear();
}

function unregisterRasterBasemapsExcept(app: GeoIntAppAPI, keepBasemapId: string): void {
  // Snapshot the entries so deleting from the Map mid-loop is safe.
  for (const [basemapId, layerId] of [...registeredRasterLayers.entries()]) {
    if (basemapId === keepBasemapId) continue;
    app.unregisterExternalNativeLayer?.(layerId);
    registeredRasterLayers.delete(basemapId);
  }
}

function relinkRestoredRasterBasemaps(): void {
  if (registeredRasterLayers.size > 0) return;
  const restored = useAppStore
    .getState()
    .layers.filter((layer) => layer.metadata?.sourceKind === "maplibre-basemap-control");
  for (const layer of restored) {
    const basemapId = layer.metadata?.basemapId;
    if (typeof basemapId === "string") {
      registeredRasterLayers.set(basemapId, layer.id);
    } else if (layer.id.startsWith("basemap-")) {
      // Fallback for projects saved before basemapId was stored in metadata.
      // The layer id is deterministic (`basemap-${basemap.id}`), so the
      // original basemap id can be recovered by stripping the prefix.
      registeredRasterLayers.set(layer.id.slice("basemap-".length), layer.id);
    }
  }
}

function getManagedRaster(
  event: BasemapChangeEvent,
  basemap: BasemapDefinition,
): ManagedRasterBasemap | null {
  if (event.managedRaster) {
    return event.managedRaster;
  }

  // Fallback for library versions that omit `managedRaster` on the event. These
  // ids must mirror the native source/layer ids maplibre-gl-basemap-control
  // creates: `${CONTROL_SOURCE_PREFIX}-${id}` for the source and the bare
  // `${id}` for the layer (CONTROL_LAYER_PREFIX is empty). Verified against
  // maplibre-gl-basemap-control@0.2.2.
  return {
    sourceId: `maplibre-basemap-control-source-${basemap.id}`,
    layerId: basemap.id,
    beforeId: normalizeBeforeId(event.state.beforeId),
  };
}

function normalizeBeforeId(value: string | undefined | null): string | undefined {
  if (value == null) return undefined;
  const trimmed = value.trim();
  if (!trimmed || trimmed.toLowerCase() === "none") return undefined;
  return trimmed;
}

function getBasemapIdForStyleUrl(url: string): string | undefined {
  if (url === "https://tiles.openfreemap.org/styles/positron") {
    return "openfreemap-positron";
  }
  if (url === "https://tiles.openfreemap.org/styles/bright") {
    return "openfreemap-bright";
  }
  if (url === "https://tiles.openfreemap.org/styles/liberty") {
    return "openfreemap-liberty";
  }
  if (url === "https://tiles.openfreemap.org/styles/dark") {
    return "openfreemap-dark";
  }
  if (url === "https://tiles.openfreemap.org/styles/fiord") {
    return "openfreemap-fiord";
  }
  return undefined;
}
