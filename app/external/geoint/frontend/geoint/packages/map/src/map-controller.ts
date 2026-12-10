import { guardQueryRenderedFeatures } from "./safe-query";
import {
  BLANK_BASEMAP,
  COMPOSITE_BASEMAP_PREFIX,
  DEFAULT_BASEMAP,
  DEFAULT_PROJECT_PREFERENCES,
  OSM_STANDARD_BASEMAP_SENTINEL,
  OSM_DARK_BASEMAP_SENTINEL,
  ESRI_SATELLITE_BASEMAP_SENTINEL,
  ESRI_STREETS_BASEMAP_SENTINEL,
  ESRI_TOPOGRAPHIC_BASEMAP_SENTINEL,
  getOsmLiveServerTileUrl,
  getPlanetaryBasemapByStyleUrl,
  PLANETARY_BASEMAP_SENTINEL_PREFIX,
  useAppStore,
} from "@geoint/core";
import type {
  GeoIntLayer,
  LayerStyle,
  MapPreferences,
  MapProjection,
  MapViewState,
  PlanetaryBasemap,
  StoryChapterAnimation,
  StoryChapterLocation,
} from "@geoint/core";
import bbox from "@turf/bbox";
import type { Feature, FeatureCollection, Geometry } from "geojson";
import maplibregl from "maplibre-gl";
import { BasemapSelectorControl } from "./basemap-selector-control";
import { CollapsedAttributionControl } from "./collapsed-attribution-control";
import {
  circleLayerId,
  fillExtrusionLayerId,
  fillLayerId,
  getLayerBounds,
  highlightCircleLayerId,
  highlightFillLayerId,
  highlightLineLayerId,
  highlightSourceId,
  lineLayerId,
  sourceId,
} from "./geojson-loader";
import {
  mbtilesStyleLayerIds,
  removeLayerFromMap,
  syncLayer,
  vectorTileStyleLayerIds,
} from "./layer-sync";
import { globeSafeMaxZoom } from "./globe-fit-bounds";
import { installGlobePopupOcclusion } from "./globe-popup-occlusion";
import { PlanetaryScaleControl } from "./planetary-scale-control";
import { isMapboxStyleUrl, loadMapboxStyle, redactMapboxStyleUrl } from "./mapbox-style";
import { getOfflineBasemapStyle, isOfflineBasemapSentinel } from "./protomaps-basemap";
import { ResetBearingControl } from "./reset-bearing-control";
import { MaptoolkitLogoControl } from "./maptoolkit-logo-control";
import { TerrainControl, DEFAULT_TERRAIN_EXAGGERATION } from "./terrain-control";
import { resolveInternalBasemapFallback } from "./internal-basemap-style";

const DEFAULT_PROJECTION: maplibregl.ProjectionSpecification = {
  type: "globe",
};
const DEFAULT_MAX_PITCH = 85;
/** Hard ceiling on `MapPreferences.maxZoom` -- past 17 there's no real
 * imagery resolution left for this deployment's satellite mosaics/basemaps
 * to show, so a project/settings value above this is clamped down rather
 * than honored, instead of zooming into a blank/over-blurred tile. */
const MAX_SUPPORTED_ZOOM = 17;
/** Edge margin, in CSS pixels, kept free when fitting the camera to an extent. */
const FIT_BOUNDS_PADDING = 40;
const BLANK_BACKGROUND_LAYER_ID = "geoint-blank-background";
const BLANK_BACKGROUND_COLOR = "#ffffff";
const NON_BASEMAP_STYLE_LAYER_IDS = [
  highlightFillLayerId(),
  highlightLineLayerId(),
  highlightCircleLayerId(),
];
const OPACITY_PAINT_PROPERTIES: Record<string, string[]> = {
  background: ["background-opacity"],
  // A point's outline fades with its fill so story playback can fully hide a
  // circle layer; without the stroke property a faded-out point still renders
  // as a hollow ring (#934).
  circle: ["circle-opacity", "circle-stroke-opacity"],
  fill: ["fill-opacity"],
  "fill-extrusion": ["fill-extrusion-opacity"],
  heatmap: ["heatmap-opacity"],
  hillshade: ["hillshade-exaggeration"],
  line: ["line-opacity"],
  raster: ["raster-opacity"],
  symbol: ["icon-opacity", "text-opacity"],
};
const TERRAIN_SOURCE_ID = "geoint-terrain-dem";
const TERRAIN_SOURCE: maplibregl.RasterDEMSourceSpecification = {
  type: "raster-dem",
  tiles: ["https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"],
  tileSize: 256,
  maxzoom: 15,
  encoding: "terrarium",
  attribution:
    'Elevation tiles by <a href="https://registry.opendata.aws/terrain-tiles/">AWS Open Data Terrain Tiles</a>',
};
/**
 * Window event dispatched when the terrain control is double-clicked, so the
 * React layer can open the vertical-exaggeration dialog. The controller lives
 * outside React, so it signals through a window event rather than a callback.
 *
 * These terrain events are dispatched on `window` (not scoped to a controller
 * instance), so they assume a single terrain-enabled map: only the primary pane
 * enables the terrain control today (secondary panes never override the default
 * `terrain: false`), and one dialog — bound to the primary controller — listens.
 * A future secondary-pane terrain control would need the event scoped to its
 * originating controller.
 */
export const TERRAIN_SETTINGS_EVENT = "geoint:terrain-settings-open";
/**
 * Window event dispatched when the on-map basemap-selector button (see
 * BasemapSelectorControl) is clicked, so the React layer opens the basemap
 * picker dialog. The controller lives outside React, so it signals through a
 * window event rather than a callback -- same pattern as
 * {@link TERRAIN_SETTINGS_EVENT}. Dispatched on `window` (not scoped to a
 * controller instance): only the primary pane shows this control (secondary/
 * split-view panes pass `controlVisibility: { "layer-control": false }`), and
 * one dialog listens.
 */
export const BASEMAP_SELECTOR_EVENT = "geoint:basemap-selector-open";
/**
 * Window event dispatched when the terrain control is removed (e.g. hidden from
 * the Controls menu), so the React layer closes the exaggeration dialog rather
 * than leaving it open with no terrain to affect.
 */
export const TERRAIN_SETTINGS_CLOSE_EVENT = "geoint:terrain-settings-close";
const EMPTY_HIGHLIGHT: FeatureCollection = {
  type: "FeatureCollection",
  features: [],
};

function nativeLayerSuffix(layerId: string): string | undefined {
  const suffix = layerId.split("-").pop();
  if (!suffix) return undefined;
  return suffix.charAt(0).toUpperCase() + suffix.slice(1);
}

function vectorTileLayerSuffix(layerId: string): string | undefined {
  if (layerId.endsWith("-vector") || layerId.endsWith("-fill")) {
    return "Polygons";
  }
  if (layerId.endsWith("-vector-extrusion") || layerId.endsWith("-extrusion")) {
    return "Extrusions";
  }
  if (layerId.endsWith("-line")) return "Lines";
  if (layerId.endsWith("-circle")) return "Points";
  return nativeLayerSuffix(layerId);
}

function createBlankMapStyle(): maplibregl.StyleSpecification {
  return {
    version: 8,
    sources: {},
    layers: [
      {
        id: BLANK_BACKGROUND_LAYER_ID,
        type: "background",
        paint: {
          "background-color": BLANK_BACKGROUND_COLOR,
        },
      },
    ],
  };
}

type CompositeBasemapConfig = { base: string; overlays: string[] };

function parseCompositeBasemap(styleUrl: string): CompositeBasemapConfig | null {
  if (!styleUrl.startsWith(COMPOSITE_BASEMAP_PREFIX)) return null;
  try {
    const params = new URLSearchParams(styleUrl.slice("geoint://composite?".length));
    const base = (params.get("base") || "osm-standard").trim();
    const overlays = (params.get("overlays") || "")
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    return { base, overlays };
  } catch {
    return null;
  }
}

/** The Sentinel-2 archives are built Z0-Z14; past that MapLibre stretches the last real tile (no blank map, no white base showing through). */
const SENTINEL_NATIVE_MAX_ZOOM = 14;

function createSentinelOverlayStyle(): maplibregl.StyleSpecification {
  return {
    version: 8,
    sources: {
      "sentinel-preview": {
        type: "raster",
        tiles: ["/fortress/satellite-basemap/styles/satellite-preview/{z}/{x}/{y}.png"],
        tileSize: 256,
        minzoom: 0,
        maxzoom: SENTINEL_NATIVE_MAX_ZOOM,
      },
    },
    layers: [{ id: "sentinel-preview-layer", type: "raster", source: "sentinel-preview", minzoom: 0, maxzoom: 24 }],
  };
}

function resolveKnownRasterStyle(idOrUrl: string): maplibregl.StyleSpecification | string | null {
  const v = idOrUrl.trim();
  if (v === "osm-standard" || v === OSM_STANDARD_BASEMAP_SENTINEL) {
    const tileUrl = getOsmLiveServerTileUrl("light");
    return tileUrl ? createOsmPngMapStyle("light", tileUrl) : createOsmStandardMapStyle();
  }
  if (v === "osm-dark" || v === OSM_DARK_BASEMAP_SENTINEL) {
    const tileUrl = getOsmLiveServerTileUrl("dark");
    return tileUrl ? createOsmPngMapStyle("dark", tileUrl) : "https://tiles.openfreemap.org/styles/dark";
  }
  if (v === "esri-satellite" || v === ESRI_SATELLITE_BASEMAP_SENTINEL) return createEsriSatelliteMapStyle();
  if (v === "esri-streets" || v === ESRI_STREETS_BASEMAP_SENTINEL) return createEsriStreetsMapStyle();
  if (v === "esri-topographic" || v === ESRI_TOPOGRAPHIC_BASEMAP_SENTINEL) return createEsriTopographicMapStyle();
  // Sentinel-2: return raster spec so it can be composed with other overlays.
  if (v === "sentinel-2-satellite" || v.includes("/fortress/satellite-basemap/style.json")) return createSentinelOverlayStyle();
  // Hybrid Sentinel+OSM labels is a full style endpoint; treat as external style.
  if (v === "sentinel-2-hybrid" || v.includes("/fortress/satellite-basemap/hybrid-style.json")) return v;
  if (/^https?:\/\//i.test(v) || v.startsWith("/")) return v;
  return null;
}

function rasterStyleToLayers(style: maplibregl.StyleSpecification, prefix: string): { sources: Record<string, any>; layers: any[] } {
  const sources: Record<string, any> = {};
  const layers: any[] = [];
  for (const [name, src] of Object.entries(style.sources ?? {})) {
    sources[`${prefix}-${name}`] = src;
  }
  for (const layer of style.layers ?? []) {
    if (layer.type === "background") continue;
    const next: any = { ...layer, id: `${prefix}-${layer.id}` };
    if (typeof next.source === "string") next.source = `${prefix}-${next.source}`;
    layers.push(next);
  }
  return { sources, layers };
}

function createCompositeMapStyle(base: string, overlays: string[]): maplibregl.StyleSpecification | string {
  // Sentinel overlay on OSM light: the Sentinel style endpoint already includes OSM light base.
  const hasSentinel = overlays.some((o) => /sentinel/i.test(o));
  const sentinelOverlay = overlays.find((o) => /sentinel/i.test(o));
  if (hasSentinel && (base === "osm-standard" || base === OSM_STANDARD_BASEMAP_SENTINEL)) {
    // If Sentinel is the only overlay (or main one), use its style endpoint directly.
    if (overlays.length === 1 && sentinelOverlay) {
      const resolved = resolveKnownRasterStyle(sentinelOverlay);
      if (typeof resolved === "string") return resolved;
    }
  }

  const baseStyle = resolveKnownRasterStyle(base);
  const baseSpec: maplibregl.StyleSpecification = typeof baseStyle === "object" && baseStyle
    ? baseStyle
    : createOsmStandardMapStyle();

  const sources: Record<string, any> = { ...(baseSpec.sources ?? {}) };
  const layers: any[] = [...(baseSpec.layers ?? [])];
  if (!layers.some((l) => l?.type === "background")) {
    layers.unshift({ id: "composite-bg", type: "background", paint: { "background-color": "#0b1220" } });
  }

  overlays.forEach((overlay, i) => {
    const resolved = resolveKnownRasterStyle(overlay);
    if (!resolved || typeof resolved === "string") {
      // External style URL overlay (e.g. Sentinel style.json) - cannot merge as raster layers here.
      // If it's the only overlay, caller should have returned it. Otherwise skip; best-effort.
      return;
    }
    const merged = rasterStyleToLayers(resolved, `ov${i}`);
    Object.assign(sources, merged.sources);
    layers.push(...merged.layers);
  });

  return { version: 8, sources, layers: layers as any };
}

function resolveMapStyle(styleUrl: string | undefined): string | maplibregl.StyleSpecification {
  styleUrl = styleUrl?.trim();
  if (styleUrl === BLANK_BASEMAP) return createBlankMapStyle();
  const composite = styleUrl ? parseCompositeBasemap(styleUrl) : null;
  if (composite) return createCompositeMapStyle(composite.base, composite.overlays);
  // Google Satellite was removed entirely (a real ToS risk -- see
  // RASTER_BASEMAPS's own comment in types.ts), not just hidden from the
  // picker. A project saved before this removal can still carry this exact
  // sentinel string; without this it would fall through to the bottom of
  // this function and get handed to MapLibre as a literal style URL, which
  // fails to fetch. Fall back to the default basemap instead, same as the
  // other "sentinel no longer resolves" cases below.
  if (styleUrl === "geoint://google-satellite") {
    console.warn(
      'The "Google Satellite" basemap has been removed from this deployment; falling back to the default basemap.',
    );
    return createEsriSatelliteMapStyle();
  }
  if (styleUrl === OSM_STANDARD_BASEMAP_SENTINEL || styleUrl === OSM_DARK_BASEMAP_SENTINEL) {
    // The self-hosted OSM Live Server is used as plain PNG raster tiles
    // (`/styles/basic-preview/{z}/{x}/{y}.png` light, `/styles/dark-preview/...` dark) rather than
    // loading its vector style.json. The legacy standard sentinel is the light theme.
    const theme = styleUrl === OSM_DARK_BASEMAP_SENTINEL ? "dark" : "light";
    const tileUrl = getOsmLiveServerTileUrl(theme);
    if (tileUrl) return createOsmPngMapStyle(theme, tileUrl);
    // Keep projects usable when no hosted server is configured. Light uses the
    // public OSM raster fallback; dark uses OpenFreeMap's public dark style.
    return theme === "dark" ? "https://tiles.openfreemap.org/styles/dark" : createOsmStandardMapStyle();
  }
  if (styleUrl === ESRI_SATELLITE_BASEMAP_SENTINEL) return createEsriSatelliteMapStyle();
  if (styleUrl === ESRI_STREETS_BASEMAP_SENTINEL) return createEsriStreetsMapStyle();
  if (styleUrl === ESRI_TOPOGRAPHIC_BASEMAP_SENTINEL) return createEsriTopographicMapStyle();
  const offline = getOfflineBasemapStyle(styleUrl);
  // Return a fresh copy (like the planetary path below builds a new object each
  // call): MapLibre normalises/mutates the style it's handed, and the registry
  // holds a single shared object — in split/compare view two Map instances
  // resolve the same sentinel, so handing both the same object would let them
  // corrupt each other's style state.
  if (offline) return structuredClone(offline);
  // An offline-basemap sentinel with no registered style (e.g. a project saved
  // with one, reopened in a fresh session where the in-memory archive is gone)
  // must not be fetched as a URL. Fall back to the default basemap.
  if (isOfflineBasemapSentinel(styleUrl)) {
    console.warn(
      `Offline basemap "${styleUrl}" is not available in this session; falling back to the default basemap.`,
    );
    return createEsriSatelliteMapStyle();
  }
  const planetary = getPlanetaryBasemapByStyleUrl(styleUrl);
  if (planetary) return createPlanetaryMapStyle(planetary);
  // A planetary sentinel that no longer resolves (e.g. a project saved with a
  // basemap id that has since been renamed) must not be handed to MapLibre as a
  // style URL — it would try to fetch the `geoint://` sentinel and blank the
  // map. Fall back to the default basemap instead.
  if (styleUrl?.startsWith(PLANETARY_BASEMAP_SENTINEL_PREFIX)) {
    console.warn(`Unknown planetary basemap "${styleUrl}"; falling back to the default basemap.`);
    return createEsriSatelliteMapStyle();
  }
  // Internal basemap ids are application sentinels, never network URLs. If a
  // stale or malformed one reaches this point, resolve it to the actual
  // default style object; returning DEFAULT_BASEMAP here would hand
  // `geoint://esri-satellite` straight to MapLibre's fetch implementation.
  const internalFallback = resolveInternalBasemapFallback(styleUrl, createEsriSatelliteMapStyle);
  if (internalFallback) {
    console.warn(`Unknown internal basemap "${styleUrl}"; falling back to satellite imagery.`);
    return internalFallback;
  }
  return styleUrl ?? createEsriSatelliteMapStyle();
}

/** A single-source raster style for one theme of the deployment's OSM server (PNG tiles). */
function createOsmPngMapStyle(theme: "light" | "dark", tileUrl: string): maplibregl.StyleSpecification {
  const id = theme === "dark" ? "osm-dark-png" : "osm-light-png";
  return {
    version: 8,
    sources: {
      [id]: {
        type: "raster",
        tiles: [tileUrl],
        tileSize: 256,
        maxzoom: 19,
        attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
      },
    },
    layers: [{ id, type: "raster", source: id }],
  };
}

/**
 * A single-source raster style for OpenStreetMap's own standard tile layer
 * (`tile.openstreetmap.org`), which sends `Access-Control-Allow-Origin` for
 * public use, so this is fetched directly -- no same-origin proxy needed.
 */
function createOsmStandardMapStyle(): maplibregl.StyleSpecification {
  return {
    version: 8,
    sources: {
      "osm-standard": {
        type: "raster",
        tiles: ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"],
        tileSize: 256,
        maxzoom: 19,
        attribution:
          '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
      },
    },
    layers: [
      {
        id: "osm-standard",
        type: "raster",
        source: "osm-standard",
      },
    ],
  };
}

/**
 * Build a single-source raster style for one of Esri's public ArcGIS Online
 * basemaps. These services are CORS-enabled for direct browser use.
 */
function createEsriRasterMapStyle(
  id: string,
  service: string,
  attribution: string,
): maplibregl.StyleSpecification {
  return {
    version: 8,
    sources: {
      [id]: {
        type: "raster",
        tiles: [`https://server.arcgisonline.com/ArcGIS/rest/services/${service}/MapServer/tile/{z}/{y}/{x}`],
        tileSize: 256,
        maxzoom: 19,
        attribution,
      },
    },
    layers: [{ id, type: "raster", source: id }],
  };
}

function createEsriSatelliteMapStyle(): maplibregl.StyleSpecification {
  return createEsriRasterMapStyle(
    "esri-satellite",
    "World_Imagery",
    "Esri, Maxar, Earthstar Geographics, and the GIS User Community",
  );
}

function createEsriStreetsMapStyle(): maplibregl.StyleSpecification {
  return createEsriRasterMapStyle(
    "esri-streets",
    "World_Street_Map",
    "Esri, HERE, Garmin, (c) OpenStreetMap contributors, and the GIS user community",
  );
}

function createEsriTopographicMapStyle(): maplibregl.StyleSpecification {
  return createEsriRasterMapStyle(
    "esri-topographic",
    "World_Topo_Map",
    "Esri, HERE, Garmin, Intermap, increment P Corp., GEBCO, USGS, FAO, NPS, NRCAN, GeoBase, IGN, Kadaster NL, Ordnance Survey, Esri Japan, METI, Esri China (Hong Kong), (c) OpenStreetMap contributors, and the GIS User Community",
  );
}

/**
 * A single-source raster style for a celestial body — the Moon/Mars mosaics or
 * the Earth satellite imagery the planet switcher uses. The tiles are images in
 * that body's Web-Mercator scheme (XYZ, or TMS when `basemap.scheme` says so),
 * so MapLibre renders them like any raster basemap. A dark background shows
 * through at zoom levels the source doesn't cover, matching how the planetary
 * tiles fade to black at the poles (and reading as space around the globe).
 */
function createPlanetaryMapStyle(basemap: PlanetaryBasemap): maplibregl.StyleSpecification {
  return {
    version: 8,
    sources: {
      "planetary-basemap": {
        type: "raster",
        tiles: [basemap.tileUrl],
        tileSize: 256,
        maxzoom: basemap.maxZoom,
        // OpenPlanetaryMap's S3 mosaics are TMS (flipped Y); the CARTO named
        // maps are XYZ. MapLibre defaults to "xyz" when scheme is omitted.
        ...(basemap.scheme ? { scheme: basemap.scheme } : {}),
        attribution: basemap.attribution,
      },
    },
    layers: [
      {
        id: BLANK_BACKGROUND_LAYER_ID,
        type: "background",
        paint: { "background-color": "#000000" },
      },
      {
        id: "planetary-basemap",
        type: "raster",
        source: "planetary-basemap",
      },
    ],
  };
}

interface GeoIntLayerLabelWindow extends Window {
  __GEOINT_LAYER_LABELS__?: Record<string, string>;
}

export type BuiltInMapControl =
  | "navigation"
  | "fullscreen"
  | "compass"
  | "geolocate"
  | "globe"
  | "terrain"
  | "scale"
  | "attribution"
  | "logo"
  | "maptoolkit-logo"
  | "layer-control";

export const DEFAULT_BUILT_IN_CONTROL_VISIBILITY: Record<BuiltInMapControl, boolean> = {
  navigation: true,
  fullscreen: true,
  compass: true,
  geolocate: false,
  globe: true,
  terrain: false,
  scale: true,
  attribution: true,
  logo: false,
  "maptoolkit-logo": false,
  "layer-control": true,
};

export const DEFAULT_BUILT_IN_CONTROL_POSITIONS: Record<
  BuiltInMapControl,
  maplibregl.ControlPosition
> = {
  navigation: "top-right",
  fullscreen: "top-right",
  compass: "top-right",
  geolocate: "top-right",
  globe: "top-right",
  terrain: "top-right",
  scale: "bottom-left",
  // bottom-left, not MapLibre's usual bottom-right default: that corner is
  // now owned by the AI Assistant launcher button (see
  // AssistantLauncherButton.tsx), an always-on-map fixed overlay outside
  // MapLibre's own control stack -- attribution still has to be shown
  // somewhere per most basemap providers' terms, so it moves rather than
  // being removed; the toggle to hide it altogether is still available in
  // the Controls menu same as before.
  attribution: "bottom-left",
  logo: "bottom-left",
  "maptoolkit-logo": "bottom-left",
  "layer-control": "top-right",
};

/**
 * A GeoInt framed by another site over plain http keeps no cookie, so its session rides in a header (see access/frame-session.ts).
 * MapLibre loads sources (GeoJSON, tiles) itself, outside window.fetch, so it gets the header here. Same-origin requests only.
 */
export function frameSessionRequest(url: string): maplibregl.RequestParameters | undefined {
  let token: string | null = null;
  try { token = window.sessionStorage.getItem("geoint.frame-session"); } catch { /* storage blocked */ }
  if (!token) return undefined;
  try { if (new URL(url, window.location.href).origin !== window.location.origin) return undefined; } catch { return undefined; }
  return { url, headers: { "X-GeoInt-Session": token } };
}

export class MapController {
  private map: maplibregl.Map | null = null;
  private navigationControl: maplibregl.NavigationControl | null = null;
  private fullscreenControl: maplibregl.FullscreenControl | null = null;
  private compassControl: ResetBearingControl | null = null;
  private compassLabel = "Reset pitch & bearing";
  private backgroundLabel = "Background";
  private geolocateControl: maplibregl.GeolocateControl | null = null;
  private globeControl: maplibregl.GlobeControl | null = null;
  private terrainControl: TerrainControl | null = null;
  private terrainExaggeration = DEFAULT_TERRAIN_EXAGGERATION;
  // Undefined until the React layer supplies a translated label; the control
  // falls back to its own default in the meantime (single source for the string).
  private terrainLabel: string | undefined;
  // Set when the Terrain control is switched on before the basemap style is
  // ready (no DEM source yet, so setEnabled would have nothing to point at).
  // handleStyleReady reconciles it once the source lands so the toggle isn't
  // silently dropped; cleared whenever terrain is turned off.
  private terrainEnablePending = false;
  private scaleControl: PlanetaryScaleControl | null = null;
  private attributionControl: maplibregl.AttributionControl | null = null;
  private logoControl: maplibregl.LogoControl | null = null;
  private maptoolkitLogoControl: MaptoolkitLogoControl | null = null;
  private basemapSelectorControl: BasemapSelectorControl | null = null;
  private basemapSelectorLabel = "Change basemap";
  // Bumped on every style application so an asynchronously resolved style (the
  // Mapbox path in applyStyleToMap) can tell whether it is still the current one.
  private styleGeneration = 0;
  // Aborts the in-flight Mapbox descriptor request, so a superseded basemap
  // change (or destroy) does not leave the fetch running.
  private pendingMapboxStyleAbort: AbortController | null = null;
  private basemapStyleUrl = DEFAULT_BASEMAP;
  private basemapVisible = true;
  private basemapOpacity = 1;
  private mapPreferences: MapPreferences = DEFAULT_PROJECT_PREFERENCES.map;
  private basemapOriginalPaintValues = new Map<string, Map<string, unknown>>();
  private syncedLayers: GeoIntLayer[] = [];
  private layerIds: string[] = [];
  private styleReady = false;
  private controlVisibility: Record<BuiltInMapControl, boolean> = {
    ...DEFAULT_BUILT_IN_CONTROL_VISIBILITY,
  };
  private controlPositions: Record<BuiltInMapControl, maplibregl.ControlPosition> = {
    ...DEFAULT_BUILT_IN_CONTROL_POSITIONS,
  };

  init(
    container: HTMLElement,
    options: {
      styleUrl?: string;
      mapView?: MapViewState;
      mapPreferences?: MapPreferences;
      /**
       * Override built-in control visibility before the controls are added.
       * Secondary (split/grid) map panes pass `{ "layer-control": false }` so
       * they don't mount a second layer control that would write the shared
       * layer/basemap state back to the global store.
       */
      controlVisibility?: Partial<Record<BuiltInMapControl, boolean>>;
    },
  ): maplibregl.Map {
    const view = options.mapView;
    if (options.controlVisibility) {
      this.controlVisibility = {
        ...this.controlVisibility,
        ...options.controlVisibility,
      };
    }
    const mapPreferences = options.mapPreferences ?? this.mapPreferences;
    const minZoom = clampNumber(mapPreferences.minZoom, 0, 24);
    const maxZoom = Math.max(minZoom, clampNumber(mapPreferences.maxZoom, 0, MAX_SUPPORTED_ZOOM));
    const maxPitch = clampNumber(mapPreferences.maxPitch, 0, DEFAULT_MAX_PITCH);
    this.mapPreferences = mapPreferences;
    this.basemapStyleUrl = options.styleUrl ?? DEFAULT_BASEMAP;
    // A Mapbox descriptor has to be fetched and rewritten before MapLibre will
    // take it (see applyStyleToMap), which the Map constructor cannot wait for.
    // Start blank and apply it below, as soon as the listeners are wired — the
    // path a project saved with a Mapbox basemap and a split-view pane both take.
    const deferMapboxStyle = isMapboxStyleUrl(this.basemapStyleUrl);
    this.map = new maplibregl.Map({
      container,
      style: deferMapboxStyle ? createBlankMapStyle() : resolveMapStyle(this.basemapStyleUrl),
      center: view?.center ?? [78, 22],
      zoom: view?.zoom ?? 4,
      bearing: view?.bearing ?? 0,
      pitch: view?.pitch ?? 0,
      minZoom,
      maxZoom,
      maxPitch,
      maxBounds: mapBoundsForPreferences(mapPreferences) ?? undefined,
      renderWorldCopies: mapPreferences.renderWorldCopies,
      attributionControl: false,
      maplibreLogo: false,
      // preserveDrawingBuffer must stay true: the Print Layout composer and any
      // future export feature reads the canvas via drawImage / toDataURL outside
      // of a render callback. Removing this causes blank captures on browsers
      // that discard the drawing buffer after compositing (most mobile GPUs).
      // Trade-off: adds one extra framebuffer copy per frame on tiled renderers.
      canvasContextAttributes: { preserveDrawingBuffer: true },
      transformRequest: frameSessionRequest,
    });
    guardQueryRenderedFeatures(this.map);
    installGlobePopupOcclusion(maplibregl);
    // The constructor options above already apply the static constraints.
    // The transform constraint is installed by the MapCanvas effect that
    // fires on mount, so calling applyMapPreferences here would only add a
    // redundant jumpTo that can interrupt the initial camera.
    const handleStyleReady = () => {
      this.styleReady = true;
      this.enforceProjection();
      this.addTerrainSource();
      // If the Terrain control was switched on before the style finished
      // loading, the DEM source didn't exist yet and auto-enable was deferred;
      // now that the source is in, turn terrain on so the toggle isn't dropped.
      if (this.terrainEnablePending) this.autoEnableTerrain();
      this.applyBasemapVisibility();
      this.applyBasemapOpacity();
      this.addLayerControl();
    };
    this.map.on("style.load", handleStyleReady);
    this.map.once("load", handleStyleReady);
    // Kick off the deferred Mapbox descriptor fetch now that `style.load` and
    // `styledata` are wired, so the real style is treated exactly like a later
    // basemap switch rather than racing the listeners above.
    if (deferMapboxStyle) this.applyStyleToMap(this.basemapStyleUrl);
    this.map.once("idle", () => this.enforceProjection());
    // Add the fullscreen toggle first so it anchors the top of the top-right
    // control cluster, matching the universal placement users expect (issue
    // #512). MapLibre stacks controls in insertion order within a corner.
    this.addFullscreenControl();
    // Added right after fullscreen so, with both at their default top-right
    // position, the compass stacks directly below the fullscreen toggle (the
    // placement requested in issue #508). MapLibre orders controls by insertion
    // within a corner.
    this.addCompassControl();
    this.addNavigationControl();
    this.addGeolocateControl();
    this.addGlobeControl();
    this.addTerrainControl();
    this.addScaleControl();
    this.addAttributionControl();
    this.addLogoControl();
    this.addMaptoolkitLogoControl();
    return this.map;
  }

  getMap(): maplibregl.Map | null {
    return this.map;
  }

  /**
   * Resolve a layer's rendered GeoJSON from its live MapLibre source.
   *
   * The store only keeps inline GeoJSON for layers added from in-memory data;
   * URL-backed layers (remote GeoJSON, or Parquet/Shapefile converted in the
   * browser) keep their features only in the MapLibre source. Reading the
   * source lets callers such as the story-map HTML export inline those features
   * even when the layer record carries no `geojson`, so the export renders the
   * same data as the live map (#936).
   *
   * @param layerId GeoInt store layer id.
   * @returns The source's FeatureCollection, or null when it has none.
   */
  async getLayerGeoJson(layerId: string): Promise<FeatureCollection | null> {
    if (!this.map) return null;
    const map = this.map;
    for (const nativeId of this.getNativeLayerIdsByLayerId(layerId)) {
      const styleLayer = map.getLayer(nativeId);
      const sourceId =
        styleLayer && "source" in styleLayer
          ? (styleLayer as { source?: unknown }).source
          : undefined;
      if (typeof sourceId !== "string") continue;
      const source = map.getSource(sourceId);
      if (source?.type !== "geojson") continue;
      try {
        const data = await (source as maplibregl.GeoJSONSource).getData();
        // `getData()` returns the source's original data spec: the inline
        // FeatureCollection for sources set via setData (in-browser-converted
        // layers), or the raw URL string for URL-backed sources. The `"features"`
        // guard skips the string case so the export omits such a layer rather
        // than embedding a bare URL.
        if (data && typeof data === "object" && "features" in data) {
          return data as FeatureCollection;
        }
      } catch {
        // A source still loading (or a URL that failed) has no usable data;
        // fall through so the export simply omits this layer's features.
      }
    }
    return null;
  }

  /**
   * Read the live MapLibre raster source spec backing a project layer.
   *
   * Service-backed raster layers registered by plugins (e.g. Planetary
   * Computer scenes) carry no tile or TileJSON URL in their store record — the
   * plugin builds the source directly on the map. Reading the live source back
   * lets the story-map HTML export inline those layers instead of silently
   * dropping them (#1272). Only http(s) URLs are returned; a source backed by
   * an app-internal protocol (blob:, pmtiles:, geoint:, …) cannot load in a
   * standalone page.
   *
   * @param layerId GeoInt store layer id.
   * @returns The serialized raster source spec, or null when the layer has no
   *   embeddable raster source.
   */
  getLayerRasterSource(layerId: string): Record<string, unknown> | null {
    if (!this.map) return null;
    const map = this.map;
    for (const nativeId of this.getNativeLayerIdsByLayerId(layerId)) {
      const styleLayer = map.getLayer(nativeId);
      const sourceId =
        styleLayer && "source" in styleLayer
          ? (styleLayer as { source?: unknown }).source
          : undefined;
      if (typeof sourceId !== "string") continue;
      const source = map.getSource(sourceId);
      if (source?.type !== "raster") continue;
      const spec = (source as maplibregl.RasterTileSource).serialize() as
        | Record<string, unknown>
        | undefined;
      if (!spec || typeof spec !== "object") continue;
      const httpUrl = (value: unknown): value is string =>
        typeof value === "string" && /^https?:\/\//i.test(value);
      // Prefer the TileJSON `url` over `tiles`, mirroring MapLibre's own
      // precedence when a raster source carries both. serialize() returns the
      // constructor options (load() extends the instance, not _options), but
      // if that ever changes, url-first also keeps the export pointing at the
      // stable TileJSON endpoint rather than a resolved tile template that
      // could embed a time-limited token.
      if (httpUrl(spec.url)) {
        const { tiles: _tiles, ...rest } = spec;
        return rest;
      }
      const tiles = Array.isArray(spec.tiles) ? spec.tiles.filter(httpUrl) : [];
      if (tiles.length > 0) {
        const { url: _url, ...rest } = spec;
        return { ...rest, tiles };
      }
    }
    return null;
  }

  /**
   * Fade a project layer in or out for story-map playback.
   *
   * Story chapters change layer opacity as the reader scrolls. This writes the
   * MapLibre paint properties directly instead of going through the store, so
   * playback never marks the project dirty or pushes undo history. Call
   * {@link restoreLayerStyles} when playback ends to reset opacities.
   *
   * @param layerId GeoInt store layer id to fade.
   * @param opacity Target opacity, clamped to the 0-1 range.
   * @param durationMs Optional transition duration in milliseconds. Pass 0 for
   *   an instant change (overriding MapLibre's default 300 ms paint
   *   transition); leave undefined to keep the default fade.
   */
  setStoryLayerOpacity(layerId: string, opacity: number, durationMs?: number): void {
    if (!this.map) return;
    const clamped = Math.min(1, Math.max(0, opacity));
    for (const nativeId of this.getNativeLayerIdsByLayerId(layerId)) {
      const styleLayer = this.map.getLayer(nativeId);
      if (!styleLayer) continue;
      const props = OPACITY_PAINT_PROPERTIES[styleLayer.type] ?? [];
      for (const prop of props) {
        if (typeof durationMs === "number" && durationMs >= 0) {
          this.map.setPaintProperty(nativeId, `${prop}-transition`, {
            duration: durationMs,
          });
        }
        this.map.setPaintProperty(nativeId, prop, clamped);
      }
    }
  }

  /**
   * Re-apply layer styles from the last synced layers, undoing any direct paint
   * changes made during story-map playback by {@link setStoryLayerOpacity}.
   */
  restoreLayerStyles(): void {
    // Invalidate any pending story rotation and halt an in-flight camera move so
    // a deferred rotateTo cannot fire after the presenter has exited.
    this.storyCameraToken++;
    if (this.pendingRotateHandler) {
      this.map?.off("moveend", this.pendingRotateHandler);
      this.pendingRotateHandler = null;
    }
    this.map?.stop();
    // Clear any opacity transitions left over from playback first, otherwise the
    // restored values animate back in (potentially over a multi-second fade).
    if (this.map) {
      for (const layer of this.syncedLayers) {
        for (const nativeId of this.getNativeLayerIdsByLayerId(layer.id)) {
          const styleLayer = this.map.getLayer(nativeId);
          if (!styleLayer) continue;
          for (const prop of OPACITY_PAINT_PROPERTIES[styleLayer.type] ?? []) {
            this.map.setPaintProperty(nativeId, `${prop}-transition`, {
              duration: 0,
            });
          }
        }
      }
    }
    this.syncLayers(this.syncedLayers);
  }

  /** Token guarding deferred story rotations against later chapter changes. */
  private storyCameraToken = 0;
  /**
   * The rotate-on-settle `moveend` listener currently awaiting its move, kept so
   * it can be detached deterministically (on the next chapter or on presenter
   * exit) instead of relying solely on self-removal, which never fires for an
   * instant move whose `moveend` precedes attachment.
   */
  private pendingRotateHandler:
    | ((event: maplibregl.MapLibreEvent & { storyCameraToken?: number }) => void)
    | null = null;

  /**
   * Move the camera to a story chapter view during presentation playback.
   *
   * Cancels any in-progress movement first so a prior chapter's rotation cannot
   * fight the new transition, then optionally starts a slow rotation once the
   * move settles. Keeping this in the controller lets the presenter drive the
   * camera without reaching into the raw MapLibre instance.
   *
   * @param location Target camera (center, zoom, pitch, bearing).
   * @param animation MapLibre camera method to use.
   * @param rotate When true, slowly rotate 180° after the move settles.
   */
  applyStoryChapterCamera(
    location: StoryChapterLocation,
    animation: StoryChapterAnimation = "flyTo",
    rotate = false,
  ): void {
    if (!this.map) return;
    const map = this.map;
    // Bump the token first so any pending rotation from a prior chapter is
    // invalidated. We do NOT call map.stop() here: flyTo/easeTo already
    // supersede an in-progress camera animation, and calling stop() immediately
    // before a new movement during rapid chapter changes can drop it entirely.
    const token = ++this.storyCameraToken;
    // Detach any rotate-on-settle listener still waiting on a superseded move so
    // handlers can never accumulate across rapid chapter changes or a presenter
    // exit. The matching listener for the new move is registered below.
    if (this.pendingRotateHandler) {
      map.off("moveend", this.pendingRotateHandler);
      this.pendingRotateHandler = null;
    }
    // Tag the movement so the rotate-on-settle handler can recognize *this*
    // move's `moveend`. When flyTo/easeTo supersedes a prior chapter's in-flight
    // rotation, MapLibre fires a deferred `moveend` for that halted rotation; an
    // untagged `once("moveend")` would catch it and start rotating immediately,
    // around the previous chapter's center, before the new camera has travelled.
    // MapLibre re-fires the original move's eventData on this deferred moveend
    // (Camera._afterEase), so the token survives cancellation. The
    // pendingRotateHandler cleanup above and in restoreLayerStyles is the
    // backstop should that ever change, so handlers cannot leak regardless.
    map[animation](
      {
        center: location.center,
        zoom: location.zoom,
        pitch: location.pitch,
        bearing: location.bearing,
      },
      { storyCameraToken: token },
    );
    if (rotate) {
      const onMoveEnd = (event: maplibregl.MapLibreEvent & { storyCameraToken?: number }) => {
        // Only detach once the token matches. Stay attached through any
        // preceding moveend (e.g. the deferred moveend of a halted prior
        // rotateTo, which carries no storyCameraToken) so we can still react to
        // this move's own matching moveend below.
        if (event.storyCameraToken !== token) return;
        map.off("moveend", onMoveEnd);
        if (this.pendingRotateHandler === onMoveEnd) {
          this.pendingRotateHandler = null;
        }
        if (this.storyCameraToken !== token || !this.map) return;
        this.map.rotateTo(this.map.getBearing() + 180, {
          duration: 30000,
          easing: (time) => time,
        });
      };
      this.pendingRotateHandler = onMoveEnd;
      map.on("moveend", onMoveEnd);
    }
  }

  /**
   * Fly the camera to a view, used for story authoring previews.
   *
   * @param location Target camera (center, zoom, pitch, bearing).
   */
  flyToView(location: StoryChapterLocation): void {
    this.map?.flyTo(
      {
        center: location.center,
        zoom: location.zoom,
        pitch: location.pitch,
        bearing: location.bearing,
      },
      // Tag as a story camera move (like applyStoryChapterCamera) so viewport
      // history skips this scripted preview rather than recording it.
      { storyCameraToken: this.storyCameraToken },
    );
  }

  private isStyleReady(): boolean {
    return Boolean(this.map && this.styleReady);
  }

  addControl(
    control: maplibregl.IControl,
    position: maplibregl.ControlPosition = "top-right",
  ): boolean {
    if (!this.map) return false;
    // Guard against adding the same control instance twice: MapLibre would call
    // onAdd again and stack a second copy of the control's DOM (e.g. a duplicate
    // GeoEditor toolbar) if a caller re-adds an already-mounted control.
    // `hasControl` is optional-chained so test doubles without it still work.
    if (this.map.hasControl?.(control)) return true;
    this.map.addControl(control, position);
    return true;
  }

  removeControl(control: maplibregl.IControl): void {
    if (!this.map) return;
    try {
      this.map.removeControl(control);
    } catch {
      // MapLibre throws when a control has already been removed.
    }
  }

  setBuiltInControlVisible(control: BuiltInMapControl, visible: boolean): boolean {
    this.controlVisibility[control] = visible;

    if (visible) {
      if (control === "navigation") return this.addNavigationControl();
      if (control === "fullscreen") return this.addFullscreenControl();
      if (control === "compass") return this.addCompassControl();
      if (control === "geolocate") return this.addGeolocateControl();
      if (control === "globe") return this.addGlobeControl();
      if (control === "terrain") {
        const added = this.addTerrainControl();
        // Turning the Terrain control on from the settings should show 3D relief immediately, so
        // users don't have to click the control button as a second step. The controls a map starts with
        // (applied before its first style has loaded) only put the button there: terrain is OFF until it is clicked.
        if (this.styleReady) this.autoEnableTerrain();
        return added;
      }
      if (control === "scale") return this.addScaleControl();
      if (control === "attribution") return this.addAttributionControl();
      if (control === "logo") return this.addLogoControl();
      if (control === "maptoolkit-logo") return this.addMaptoolkitLogoControl();
      return this.addLayerControl();
    }

    if (control === "navigation") this.removeNavigationControl();
    else if (control === "fullscreen") this.removeFullscreenControl();
    else if (control === "compass") this.removeCompassControl();
    else if (control === "geolocate") this.removeGeolocateControl();
    else if (control === "globe") this.removeGlobeControl();
    else if (control === "terrain") {
      this.removeTerrainControl();
      // Terrain is genuinely being hidden here (not repositioned, which goes
      // through removeBuiltInControl), so close the exaggeration dialog — it has
      // no control to act on now.
      window.dispatchEvent(new CustomEvent(TERRAIN_SETTINGS_CLOSE_EVENT));
    } else if (control === "scale") this.removeScaleControl();
    else if (control === "attribution") this.removeAttributionControl();
    else if (control === "logo") this.removeLogoControl();
    else if (control === "maptoolkit-logo") this.removeMaptoolkitLogoControl();
    else this.removeLayerControl();
    return true;
  }

  getBuiltInControlPosition(control: BuiltInMapControl): maplibregl.ControlPosition {
    return this.controlPositions[control];
  }

  setBuiltInControlPosition(
    control: BuiltInMapControl,
    position: maplibregl.ControlPosition,
  ): boolean {
    this.controlPositions[control] = position;
    if (!this.controlVisibility[control]) return true;

    this.removeBuiltInControl(control);
    return this.addBuiltInControl(control);
  }

  destroy(): void {
    this.removeNavigationControl();
    this.removeFullscreenControl();
    this.removeCompassControl();
    this.removeGeolocateControl();
    this.removeGlobeControl();
    this.removeTerrainControl();
    this.removeScaleControl();
    this.removeAttributionControl();
    this.removeLogoControl();
    this.removeMaptoolkitLogoControl();
    this.removeLayerControl();
    this.abortPendingMapboxStyle();
    this.map?.remove();
    this.map = null;
    this.styleReady = false;
    this.clearLayerDisplayNames();
  }

  setStyle(url: string): void {
    if (!this.map) return;
    this.basemapStyleUrl = url;
    this.applyStyleToMap(url);
    // Switching to/from a planetary basemap changes the active body (the store's
    // ellipsoid subscription runs first, so the singleton is already current),
    // so redraw the scale bar for the new radius without waiting for a pan.
    this.scaleControl?.refresh();
  }

  /**
   * Tears down the state that belongs to the outgoing style, immediately before
   * the incoming one is handed to MapLibre. `style.load` rebuilds all of it.
   *
   * Deliberately called per style application rather than at the top of
   * `setStyle`: the Mapbox path below only reaches `map.setStyle` after an
   * asynchronous fetch, and tearing down first would leave the controller
   * wedged if that fetch failed — `styleReady` stuck false with no `style.load`
   * coming to clear it, so layer syncing, basemap visibility/opacity and the
   * layer control would all stay disabled over a still-rendered old style.
   */
  private beginStyleSwap(): void {
    this.suspendTerrainForSwap();
    this.styleReady = false;
    this.basemapOriginalPaintValues.clear();
    this.removeLayerControl();
  }

  /**
   * Turns 3D terrain off for the moment a style is replaced, and asks for it back once the new style has loaded (`handleStyleReady` re-enables it).
   * While a style is being swapped, MapLibre's terrain depth pass can still draw a frame against the half-replaced style and throws
   * "Cannot read properties of undefined (reading 'shaderPreludeCode')"; with no terrain on, that pass does not run.
   */
  private suspendTerrainForSwap(): void {
    const map = this.map;
    if (!map || !this.isTerrainEnabled()) return;
    try {
      map.setTerrain(null);
      this.terrainEnablePending = true;
    } catch {
      // MapLibre can refuse while the style is settling; the swap goes ahead as before
    }
  }

  /**
   * Hands a basemap style URL to MapLibre.
   *
   * Everything except Mapbox resolves synchronously, so `setStyle` is handed the
   * URL (or the inline style a GeoInt sentinel expands to) directly. Mapbox
   * style descriptors are Mapbox-flavored and must be fetched and rewritten
   * before MapLibre will accept them (see ./mapbox-style), which makes that path
   * asynchronous: a generation counter drops the result of a swap the user has
   * already superseded, so a slow descriptor can never overwrite a newer
   * basemap. Validation is off for those, matching how the basemap control
   * applies them — the descriptor is transformed to spec, not authored here.
   */
  private applyStyleToMap(url: string): void {
    const map = this.map;
    if (!map) return;
    const generation = ++this.styleGeneration;
    // Drop any descriptor still in flight for the basemap this one replaces:
    // its result is already destined for the generation check below, so the
    // request is pure waste. Also covers a request that never settles, which
    // would otherwise keep its closure (and this controller) alive.
    this.abortPendingMapboxStyle();

    if (!isMapboxStyleUrl(url)) {
      this.beginStyleSwap();
      // A basemap swap replaces the whole style, so there is nothing to diff: a diff against a style that is still loading throws ("Unable to perform style diff") and leaves the map half-built.
      map.setStyle(resolveMapStyle(url), { diff: false });
      return;
    }

    const pending = new AbortController();
    this.pendingMapboxStyleAbort = pending;
    void loadMapboxStyle(url, pending.signal)
      .then((style) => {
        if (this.map !== map || this.styleGeneration !== generation) return;
        this.beginStyleSwap();
        map.setStyle(style, { validate: false });
      })
      .catch((error: unknown) => {
        if (this.map !== map || this.styleGeneration !== generation) return;
        // Nothing was torn down (beginStyleSwap runs only on success), so the
        // controller stays fully live over the style it already had — better
        // than blanking the map. The basemap control watches its own parallel
        // setStyle and rolls the basemap back through the store when a provider
        // style fails, which arrives here as a newer generation.
        // The URL carries the user's access_token, so log the descriptor id only.
        console.warn(
          `Failed to load the Mapbox basemap style "${redactMapboxStyleUrl(url)}".`,
          error,
        );
      })
      .finally(() => {
        if (this.pendingMapboxStyleAbort === pending) {
          this.pendingMapboxStyleAbort = null;
        }
      });
  }

  /**
   * Cancels an in-flight Mapbox descriptor request, if any.
   *
   * An abort rejects the fetch with an `AbortError`, but that rejection always
   * lands on a superseded generation (this is only called after bumping it, or
   * from `destroy`, which nulls the map), so the handlers above return before
   * reaching the warning — no aborted request is ever reported as a failure.
   */
  private abortPendingMapboxStyle(): void {
    this.pendingMapboxStyleAbort?.abort();
    this.pendingMapboxStyleAbort = null;
  }

  setBasemapVisible(visible: boolean): void {
    this.basemapVisible = visible;
    this.applyBasemapVisibility();
  }

  setBasemapOpacity(opacity: number): void {
    this.basemapOpacity = opacity;
    this.applyBasemapOpacity();
  }

  applyView(view: MapViewState): void {
    if (!this.map) return;
    this.map.jumpTo(constrainMapView(view, this.mapPreferences, this.map));
  }

  /**
   * Like {@link applyView} but animates the camera (MapLibre `easeTo`) instead
   * of jumping, for browser-style back/forward viewport navigation.
   */
  easeToView(view: MapViewState): void {
    if (!this.map) return;
    this.map.easeTo(constrainMapView(view, this.mapPreferences, this.map));
  }

  applyMapPreferences(preferences: MapPreferences): void {
    if (!this.map) return;
    this.mapPreferences = preferences;

    const requestedMinZoom = clampNumber(preferences.minZoom, 0, 24);
    const minZoom = effectiveMinZoomForPreferences(preferences, this.map, requestedMinZoom);
    const maxZoom = Math.max(minZoom, clampNumber(preferences.maxZoom, 0, MAX_SUPPORTED_ZOOM));
    const maxPitch = clampNumber(preferences.maxPitch, 0, DEFAULT_MAX_PITCH);

    // Lower minZoom to an intermediate value first so neither setter ever
    // violates the live min <= max relationship MapLibre validates: this
    // covers both new minZoom > current maxZoom and new maxZoom < current
    // minZoom. Then raise maxZoom and finally apply the real minZoom.
    this.map.setMinZoom(Math.min(minZoom, this.map.getMinZoom()));
    this.map.setMaxZoom(maxZoom);
    this.map.setMinZoom(minZoom);
    this.map.setMaxPitch(maxPitch);
    this.map.setRenderWorldCopies(preferences.renderWorldCopies);
    // Reflect a changed projection preference (e.g. loading a project saved in
    // mercator) onto the live map.
    this.enforceProjection();
    this.map.setMaxBounds(mapBoundsForPreferences(preferences));
    this.map.setTransformConstrain(
      createMapTransformConstraint(preferences, this.map, minZoom, maxZoom),
    );
    this.applyView(this.readView());
    // The ellipsoid or the scale unit can change here (Settings' dropdowns)
    // without the basemap changing, so push the unit and redraw the body-aware
    // scale bar now — the store's ellipsoid subscription has already updated the
    // active-radius singleton. setUnit only stores the unit, so the single
    // refresh() below redraws the bar once for whatever changed (unit, radius,
    // or both).
    this.scaleControl?.setUnit(preferences.scaleUnit);
    this.scaleControl?.refresh();
  }

  readView(): MapViewState {
    if (!this.map) {
      return {
        center: [78, 22],
        zoom: 4,
        bearing: 0,
        pitch: 0,
      };
    }
    const c = this.map.getCenter();
    const b = this.map.getBounds();
    return {
      center: [c.lng, c.lat],
      zoom: this.map.getZoom(),
      bearing: this.map.getBearing(),
      pitch: this.map.getPitch(),
      bbox: [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()],
    };
  }

  syncLayers(layers: GeoIntLayer[]): void {
    if (!this.isStyleReady() || !this.map) return;
    const map = this.map;

    const nextIds = layers.map((l) => l.id);
    for (const id of this.layerIds) {
      if (!nextIds.includes(id)) {
        removeLayerFromMap(
          map,
          id,
          this.syncedLayers.find((layer) => layer.id === id),
        );
      }
    }

    // Top-down (`layers` is bottom-to-top, so the last entry is the topmost).
    // Each layer is placed *beneath* the first style layer belonging to a layer
    // above it, so every anchor must already sit where this pass wants it.
    // Walking bottom-up would anchor a layer to a neighbour that has not been
    // moved yet, which mis-stacks the whole map for one pass whenever a layer's
    // native style layers appear out of band. An Add Vector Layer restore does
    // exactly that: its control adds the layers on top of the style once the
    // data has loaded, long after the first sync pass ran. A later sync would
    // converge, but a map-only embed (`?maponly`) has no panels to trigger one,
    // so the wrong stack is what the viewer keeps looking at. See
    // opengeos/GeoInt#1404.
    for (let index = layers.length - 1; index >= 0; index -= 1) {
      syncLayer(map, layers[index], this.getBeforeStyleLayerId(layers, index));
    }
    this.layerIds = nextIds;
    this.syncedLayers = layers;
    this.applyBasemapVisibility();
    this.applyBasemapOpacity();
    this.publishLayerDisplayNames(layers);
  }

  private styleLoadHandler: (() => void) | null = null;

  waitAndSyncLayers(layers: GeoIntLayer[]): void {
    if (!this.map) return;

    if (this.styleLoadHandler) {
      this.map.off("style.load", this.styleLoadHandler);
      this.map.off("load", this.styleLoadHandler);
    }

    const run = () => {
      if (this.styleLoadHandler !== run) return;
      this.syncLayers(layers);
    };
    this.styleLoadHandler = run;

    if (this.isStyleReady()) {
      run();
    } else {
      this.map.once("load", run);
    }
    this.map.on("style.load", run);
  }

  private applyBasemapVisibility(): void {
    if (!this.isStyleReady() || !this.map) return;
    const map = this.map;

    for (const layer of this.getBasemapStyleLayers()) {
      try {
        map.setLayoutProperty(layer.id, "visibility", this.basemapVisible ? "visible" : "none");
      } catch {
        // Some third-party custom style layers may not expose layout properties.
      }
    }
  }

  private applyBasemapOpacity(): void {
    if (!this.isStyleReady()) return;

    for (const layer of this.getBasemapStyleLayers()) {
      const properties = OPACITY_PAINT_PROPERTIES[layer.type] ?? [];
      for (const property of properties) {
        this.setBasemapPaintOpacity(layer.id, property);
      }
    }
  }

  getBasemapStyleLayerIds(): string[] {
    return this.getBasemapStyleLayers().map((layer) => layer.id);
  }

  private getBasemapStyleLayers(): maplibregl.LayerSpecification[] {
    if (!this.isStyleReady() || !this.map) return [];
    const map = this.map;

    const userStyleLayerIds = new Set(
      this.syncedLayers.flatMap((layer) => this.getCandidateStyleLayers(layer).map(({ id }) => id)),
    );
    const nonBasemapStyleLayerIds = new Set(NON_BASEMAP_STYLE_LAYER_IDS);

    return (map.getStyle().layers ?? []).filter(
      (layer) => !userStyleLayerIds.has(layer.id) && !nonBasemapStyleLayerIds.has(layer.id),
    );
  }

  private setBasemapPaintOpacity(layerId: string, property: string): void {
    if (!this.map) return;

    let originalPaintValues = this.basemapOriginalPaintValues.get(layerId);
    if (!originalPaintValues) {
      originalPaintValues = new Map<string, unknown>();
      this.basemapOriginalPaintValues.set(layerId, originalPaintValues);
    }
    if (!originalPaintValues.has(property)) {
      originalPaintValues.set(property, this.map.getPaintProperty(layerId, property));
    }

    const original = originalPaintValues.get(property);
    const opacity =
      this.basemapOpacity >= 1
        ? original
        : typeof original === "number"
          ? original * this.basemapOpacity
          : this.basemapOpacity;
    try {
      this.map.setPaintProperty(layerId, property, opacity);
    } catch {
      // Some third-party custom style layers may not expose paint properties.
    }
  }

  fitLayer(layer: GeoIntLayer): void {
    if (layer.type === "3d-tiles" && this.map) {
      const center = layer.metadata.center;
      if (
        Array.isArray(center) &&
        typeof center[0] === "number" &&
        typeof center[1] === "number" &&
        Number.isFinite(center[0]) &&
        Number.isFinite(center[1])
      ) {
        // Tilesets only expose their center, not a native zoom range. Use a
        // conservative floor so city-scale tilesets that render below zoom 18
        // are not flown past into an empty viewport.
        this.map.flyTo({
          center: [center[0], center[1]],
          duration: 800,
          pitch: Math.max(this.map.getPitch(), 60),
          zoom: Math.max(this.map.getZoom(), 14),
        });
        return;
      }
    }

    const bounds =
      getLayerBounds(layer) ??
      this.getLayerMetadataBounds(layer) ??
      this.getLayerSourceBounds(layer);
    if (!bounds || !this.map) return;
    const box: [[number, number], [number, number]] = [
      [bounds[0], bounds[1]],
      [bounds[2], bounds[3]],
    ];
    // `fitBounds` is built on `cameraForBounds`, so the camera the branches
    // below read back carries the same globe over-zoom on a hemisphere-wide
    // extent. Apply the ceiling to it too, or a world-scale layer is compared
    // (and flown to) at a zoom the map would never actually settle on.
    const fitCeiling = globeSafeMaxZoom(bounds, this.getViewportSize(), FIT_BOUNDS_PADDING);
    const cappedZoom = (zoom: number): number =>
      fitCeiling === null ? zoom : Math.min(zoom, fitCeiling);

    // Tile layers only carry data from their source `minzoom` up (e.g. an OGC
    // API vector tileset served only at z17). Fitting the whole extent would
    // land far below that zoom and render nothing, so when the fit is too far
    // out, fly to the extent center at the layer's minimum render zoom instead.
    const minRenderZoom = this.getLayerMinRenderZoom(layer);
    if (minRenderZoom !== null) {
      const camera = this.map.cameraForBounds(box, { padding: FIT_BOUNDS_PADDING });
      if (
        camera?.center &&
        typeof camera.zoom === "number" &&
        cappedZoom(camera.zoom) < minRenderZoom
      ) {
        this.map.flyTo({
          center: camera.center,
          zoom: minRenderZoom,
          duration: 800,
        });
        return;
      }
    }
    // A glTF scenegraph model (e.g. a KML `<Model>`) is a 3D object: viewed
    // straight down it is edge-on and effectively invisible (a vertical
    // geological cross-section shows as a hairline). Frame it at a tilt so it
    // reads as a 3D object on load, pulling back slightly so its vertical extent
    // fits. The user can flatten the pitch afterward.
    if (layer.metadata.customLayerType === "scenegraph") {
      const camera = this.map.cameraForBounds(box, { padding: FIT_BOUNDS_PADDING });
      if (camera?.center && typeof camera.zoom === "number") {
        this.map.flyTo({
          center: camera.center,
          zoom: Math.max(cappedZoom(camera.zoom) - 0.75, 0),
          pitch: 60,
          duration: 800,
        });
        return;
      }
    }
    this.fitBounds(bounds);
  }

  /** The layer's minimum render zoom (its tile source `minzoom`), if advertised
   * — the zoom below which a tile source shows no data. */
  private getLayerMinRenderZoom(layer: GeoIntLayer): number | null {
    for (const value of [layer.source.minzoom, layer.metadata.minzoom]) {
      if (typeof value === "number" && Number.isFinite(value) && value > 0) {
        return value;
      }
    }
    return null;
  }

  /**
   * The map viewport in CSS pixels, or null when the canvas has not been laid
   * out yet (a fresh or detached container reports zero) and any size-derived
   * calculation would be nonsense.
   */
  private getViewportSize(): { width: number; height: number } | null {
    const canvas = typeof this.map?.getCanvas === "function" ? this.map.getCanvas() : undefined;
    const width = canvas?.clientWidth ?? 0;
    const height = canvas?.clientHeight ?? 0;
    return width > 0 && height > 0 ? { width, height } : null;
  }

  fitBounds(bounds: [number, number, number, number]): void {
    if (!this.map) return;
    if (bounds.some((value) => !Number.isFinite(value))) return;
    // A degenerate point-sized box cannot be fit; fly to the point instead.
    if (bounds[0] === bounds[2] && bounds[1] === bounds[3]) {
      this.map.flyTo({
        center: [bounds[0], bounds[1]],
        zoom: Math.max(this.map.getZoom(), 14),
        duration: 800,
      });
      return;
    }
    // An extent wider than the hemisphere a globe can show has no camera that
    // contains it, and MapLibre's globe fit answers one of those by zooming *in*,
    // leaving the data behind the horizon. Cap those at the flat-map zoom so they
    // settle on a whole-globe view instead; narrower fits are untouched.
    const maxZoom = globeSafeMaxZoom(bounds, this.getViewportSize(), FIT_BOUNDS_PADDING);
    this.map.fitBounds(
      [
        [bounds[0], bounds[1]],
        [bounds[2], bounds[3]],
      ],
      {
        padding: FIT_BOUNDS_PADDING,
        duration: 800,
        ...(maxZoom === null ? {} : { maxZoom }),
      },
    );
  }

  /**
   * Drop a draggable pin at `lngLat` so the user can fine-tune the position of a
   * feature that was just placed without coordinates of its own (e.g. a
   * non-geotagged photo dropped at the map center). Every drag reports the new
   * position through `onMove`; clicking the pin's "Done" button (label supplied
   * by the caller so it stays translatable) removes the pin and runs `onDone`.
   *
   * The pin and its hint popup live outside the React tree, so the interaction
   * survives the dialog that started it being closed. Returns a disposer that
   * removes the pin early (e.g. if the caller needs to abort).
   *
   * @param lngLat - Where to drop the pin, as `[lng, lat]`.
   * @param options - Translated labels plus the move/done callbacks.
   * @returns A function that removes the pin and its popup.
   */
  startManualPlacement(
    lngLat: [number, number],
    options: {
      /** Instruction shown in the pin's popup while it is draggable. */
      hint: string;
      /** Label for the button that finishes placement. */
      doneLabel: string;
      /** Called with `[lng, lat]` on every drag of the pin. */
      onMove: (lngLat: [number, number]) => void;
      /** Called once when the user clicks the "Done" button. */
      onDone?: () => void;
    },
  ): () => void {
    const map = this.map;
    if (!map) return () => {};

    const marker = new maplibregl.Marker({ draggable: true, color: "#ef4444" })
      .setLngLat(lngLat)
      .addTo(map);

    const container = document.createElement("div");
    container.className = "geoint-placement-popup";
    const hintText = document.createElement("p");
    hintText.className = "geoint-placement-popup-hint";
    hintText.textContent = options.hint;
    const doneButton = document.createElement("button");
    doneButton.type = "button";
    doneButton.className = "geoint-placement-popup-done";
    doneButton.textContent = options.doneLabel;
    container.append(hintText, doneButton);

    const popup = new maplibregl.Popup({
      closeButton: false,
      closeOnClick: false,
      offset: 28,
      className: "geoint-placement-popup-root",
    })
      .setLngLat(lngLat)
      .setDOMContent(container)
      .addTo(map);

    let disposed = false;
    // The `drag` event fires once per pointer-move frame (60-120 Hz), and each
    // call rewrites the store and re-syncs the source. Coalesce to one update
    // per animation frame so a heavier `onMove` cannot stutter the drag.
    let rafPending = false;
    let dragRaf: number | null = null;
    const cancelPendingFrame = () => {
      if (dragRaf !== null) {
        cancelAnimationFrame(dragRaf);
        dragRaf = null;
      }
      rafPending = false;
    };
    const commit = () => {
      const next = marker.getLngLat();
      popup.setLngLat(next);
      options.onMove([next.lng, next.lat]);
    };
    const handleDrag = () => {
      if (rafPending) return;
      rafPending = true;
      dragRaf = requestAnimationFrame(() => {
        dragRaf = null;
        rafPending = false;
        if (disposed) return;
        commit();
      });
    };
    // The final `drag` may still be sitting in a pending frame when the user
    // releases and clicks Done; commit the release position synchronously so the
    // photo never lands one frame stale, dropping the queued frame so it does
    // not fire a second, identical update.
    const handleDragEnd = () => {
      if (disposed) return;
      cancelPendingFrame();
      commit();
    };
    const dispose = () => {
      if (disposed) return;
      disposed = true;
      cancelPendingFrame();
      marker.off("drag", handleDrag);
      marker.off("dragend", handleDragEnd);
      doneButton.removeEventListener("click", handleDone);
      popup.remove();
      marker.remove();
    };
    const handleDone = () => {
      dispose();
      options.onDone?.();
    };

    marker.on("drag", handleDrag);
    marker.on("dragend", handleDragEnd);
    doneButton.addEventListener("click", handleDone);
    return dispose;
  }

  /**
   * Imperatively animate the camera, for the programmatic scripting API.
   *
   * Unlike {@link applyView} (which the store sync uses) this passes straight to
   * MapLibre's `flyTo`, so a script can request an animated move with an explicit
   * duration. Only the provided fields are changed; omitted camera properties
   * keep their current value.
   *
   * @param camera Target camera. `center` is `[lng, lat]`.
   */
  flyTo(camera: {
    center?: [number, number];
    zoom?: number;
    bearing?: number;
    pitch?: number;
    duration?: number;
  }): void {
    if (!this.map) return;
    this.map.flyTo({
      ...(camera.center ? { center: camera.center } : {}),
      ...(typeof camera.zoom === "number" ? { zoom: camera.zoom } : {}),
      ...(typeof camera.bearing === "number" ? { bearing: camera.bearing } : {}),
      ...(typeof camera.pitch === "number" ? { pitch: camera.pitch } : {}),
      duration: typeof camera.duration === "number" ? camera.duration : 800,
    });
  }

  /** Animate the map in by one zoom level, mirroring the navigation control. */
  zoomIn(): void {
    this.map?.zoomIn();
  }

  /** Animate the map out by one zoom level, mirroring the navigation control. */
  zoomOut(): void {
    this.map?.zoomOut();
  }

  /**
   * Animate the map back to north-up (bearing 0), leaving the center, zoom, and
   * pitch untouched. Mirrors MapLibre's compass-control click.
   */
  resetNorth(): void {
    this.map?.resetNorth();
  }

  /**
   * Animate the map back to north-up and flat (bearing 0 and pitch 0), leaving
   * the center and zoom untouched.
   */
  resetNorthPitch(): void {
    this.map?.resetNorthPitch();
  }

  /**
   * Animate the map back to flat (pitch 0), leaving the center, zoom, and
   * bearing untouched. The pitch counterpart to {@link resetNorth}, so the
   * heading and tilt can be reset independently.
   */
  resetPitch(): void {
    // Match MapLibre's native resetNorth/resetNorthPitch 1s animation so the
    // sibling orientation resets feel consistent (easeTo defaults to 300ms).
    this.map?.easeTo({ pitch: 0, duration: 1000 });
  }

  /**
   * Query rendered features at a geographic point, for the scripting API's
   * "identify" command. Mirrors the in-app Identify tool: it queries the same
   * candidate style layers MapLibre renders for each layer
   * ({@link getCandidateStyleLayers}) and falls back to property matching when a
   * feature carries no stable id, so a Python caller gets the same hit a click
   * would.
   *
   * @param lngLat Geographic point as `[lng, lat]`.
   * @param layerId Optional store layer id to restrict the query to; omit to
   *   query every layer at the point.
   * @returns One entry per matched feature, topmost first.
   */
  identifyFeatures(
    lngLat: [number, number],
    layerId?: string,
  ): Array<{
    layerId: string;
    featureId: string | null;
    properties: Record<string, unknown>;
    geometry: Geometry | null;
  }> {
    if (!this.map) return [];
    const point = this.map.project(lngLat);
    const targets = layerId
      ? this.syncedLayers.filter((layer) => layer.id === layerId)
      : this.syncedLayers;
    const results: Array<{
      layerId: string;
      featureId: string | null;
      properties: Record<string, unknown>;
      geometry: Geometry | null;
    }> = [];
    for (const layer of targets) {
      const styleIds = this.getNativeLayerIds(layer);
      if (styleIds.length === 0) continue;
      const features = this.map.queryRenderedFeatures(point, {
        layers: styleIds,
      });
      for (const feature of features) {
        results.push({
          layerId: layer.id,
          featureId: featureIdForLayer(layer, feature),
          properties: (feature.properties ?? {}) as Record<string, unknown>,
          geometry: feature.geometry ?? null,
        });
      }
    }
    return results;
  }

  highlightFeature(
    layer: GeoIntLayer | undefined,
    featureId: string | string[] | null,
    options: { fit?: boolean } = {},
  ): void {
    if (!this.isStyleReady()) return;

    const ids = (Array.isArray(featureId) ? featureId : featureId ? [featureId] : []).filter(
      (id) => id != null,
    );

    if (!layer?.geojson || ids.length === 0) {
      this.syncHighlight(EMPTY_HIGHLIGHT);
      return;
    }

    // Index by id once (O(n)) then look each id up in O(1); a Shift-range of
    // thousands of rows on a large layer would otherwise be O(selected × total)
    // per highlight update, on the main thread, on every selection change.
    const featureById = new Map<string, Feature>(
      layer.geojson.features.map((feature, index) => [String(feature.id ?? index), feature]),
    );
    const features = ids
      .map((id) => featureById.get(id))
      .filter((feature): feature is Feature => feature?.geometry != null);
    if (features.length === 0) {
      this.syncHighlight(EMPTY_HIGHLIGHT);
      return;
    }

    const featureCollection: FeatureCollection = {
      type: "FeatureCollection",
      features: features as Feature<Geometry>[],
    };
    this.syncHighlight(featureCollection);

    if (options.fit) {
      this.fitFeature(featureCollection);
    }
  }

  clearFeatureHighlight(): void {
    this.syncHighlight(EMPTY_HIGHLIGHT);
  }

  /** Current map projection, normalized to the two values we persist. */
  readProjection(): MapProjection {
    return this.map?.getProjection()?.type === "mercator" ? "mercator" : "globe";
  }

  /**
   * Apply the projection from the active map preferences. Defaults to globe so
   * projects saved before projection was persisted keep their previous look.
   * Retries on the next idle if the style is not ready to accept it yet.
   */
  private enforceProjection(): void {
    if (!this.map) return;
    const desired = this.mapPreferences.projection ?? DEFAULT_PROJECTION.type;
    try {
      if (this.map.getProjection()?.type === desired) return;
      this.map.setProjection({ type: desired });
    } catch {
      this.map.once("idle", () => this.enforceProjection());
    }
  }

  private fitFeature(featureCollection: FeatureCollection): void {
    if (!this.map || featureCollection.features.length === 0) return;
    const box = bbox(featureCollection) as [number, number, number, number];
    // fitBounds validates the box and handles point-sized boxes.
    this.fitBounds(box);
  }

  private syncHighlight(featureCollection: FeatureCollection): void {
    if (!this.isStyleReady() || !this.map) return;
    const map = this.map;

    const source = map.getSource(highlightSourceId());
    if (source) {
      (source as maplibregl.GeoJSONSource).setData(featureCollection);
    } else {
      map.addSource(highlightSourceId(), {
        type: "geojson",
        data: featureCollection,
      });
    }

    this.ensureHighlightLayer({
      id: highlightFillLayerId(),
      type: "fill",
      source: highlightSourceId(),
      filter: ["match", ["geometry-type"], ["Polygon", "MultiPolygon"], true, false],
      paint: {
        "fill-color": "#facc15",
        "fill-opacity": 0.32,
        "fill-outline-color": "#111827",
      },
    });

    this.ensureHighlightLayer({
      id: highlightLineLayerId(),
      type: "line",
      source: highlightSourceId(),
      filter: [
        "match",
        ["geometry-type"],
        ["LineString", "MultiLineString", "Polygon", "MultiPolygon"],
        true,
        false,
      ],
      paint: {
        "line-color": "#facc15",
        "line-width": 5,
        "line-opacity": 0.9,
      },
    });

    this.ensureHighlightLayer({
      id: highlightCircleLayerId(),
      type: "circle",
      source: highlightSourceId(),
      filter: ["match", ["geometry-type"], ["Point", "MultiPoint"], true, false],
      paint: {
        "circle-color": "#facc15",
        "circle-radius": 9,
        "circle-opacity": 0.95,
        "circle-stroke-color": "#111827",
        "circle-stroke-width": 3,
      },
    });
  }

  private ensureHighlightLayer(spec: maplibregl.AddLayerObject): void {
    if (!this.map) return;
    if (!this.map.getLayer(spec.id)) {
      this.map.addLayer(spec);
      return;
    }
    try {
      this.map.moveLayer(spec.id);
    } catch {
      // Style reloads can remove layers while selection is syncing.
    }
  }

  private addTerrainSource(): boolean {
    if (!this.map || !this.isStyleReady()) {
      return false;
    }
    if (this.map.getSource(TERRAIN_SOURCE_ID)) return true;
    this.map.addSource(TERRAIN_SOURCE_ID, TERRAIN_SOURCE);
    return true;
  }

  /**
   * Mounts the on-map basemap-selector button (see BasemapSelectorControl),
   * the "layer-control" built-in control slot's current occupant. Doesn't
   * depend on `syncedLayers`/style at all -- it's a static button that
   * dispatches BASEMAP_SELECTOR_EVENT for the React layer to open the
   * basemap picker dialog -- so unlike the vendor LayerControl this replaced,
   * it never needs rebuilding when layers or the style change.
   */
  private addLayerControl(): boolean {
    if (!this.map || this.basemapSelectorControl || !this.controlVisibility["layer-control"]) {
      return false;
    }
    this.basemapSelectorControl = new BasemapSelectorControl({
      label: this.basemapSelectorLabel,
      onOpen: () => window.dispatchEvent(new CustomEvent(BASEMAP_SELECTOR_EVENT)),
    });
    this.map.addControl(this.basemapSelectorControl, this.controlPositions["layer-control"]);
    return true;
  }

  private removeLayerControl(): void {
    if (!this.map || !this.basemapSelectorControl) return;
    this.removeControl(this.basemapSelectorControl);
    this.basemapSelectorControl = null;
  }

  /**
   * Update the basemap-selector button's tooltip/aria label, e.g. after a UI
   * language change. Cached so a control re-added after a full map
   * reinitialisation picks up the latest translation without an extra call --
   * same pattern as {@link setCompassLabel}.
   */
  setBasemapSelectorLabel(label: string): void {
    this.basemapSelectorLabel = label;
    this.basemapSelectorControl?.setLabel(label);
  }

  private getNativeLayerIdsByLayerId(layerId: string): string[] {
    const layer = this.syncedLayers.find((item) => item.id === layerId);
    return layer ? this.getNativeLayerIds(layer) : [];
  }

  private getNativeLayerIds(layer: GeoIntLayer): string[] {
    return this.getCandidateStyleLayers(layer)
      .map(({ id }) => id)
      .filter((id) => this.map?.getLayer(id));
  }

  private getLayerMetadataBounds(layer: GeoIntLayer): [number, number, number, number] | null {
    return (
      this.normalizeLayerBounds(layer.source.bounds) ??
      this.normalizeLayerBounds(layer.metadata.bounds)
    );
  }

  private getLayerSourceBounds(layer: GeoIntLayer): [number, number, number, number] | null {
    for (const id of this.getLayerSourceIds(layer)) {
      const source = this.map?.getSource(id) as
        | { bounds?: [number, number, number, number] }
        | undefined;
      const bounds = this.normalizeLayerBounds(source?.bounds);
      if (bounds) return bounds;
    }
    return null;
  }

  private getLayerSourceIds(layer: GeoIntLayer): string[] {
    const ids = new Set<string>([sourceId(layer.id)]);
    const sourceIds = layer.metadata.sourceIds;
    if (Array.isArray(sourceIds)) {
      for (const id of sourceIds) {
        if (typeof id === "string") ids.add(id);
      }
    }
    if (typeof layer.metadata.sourceId === "string") {
      ids.add(layer.metadata.sourceId);
    }
    return Array.from(ids);
  }

  private normalizeLayerBounds(bounds: unknown): [number, number, number, number] | null {
    if (
      Array.isArray(bounds) &&
      bounds.length === 4 &&
      bounds.every((value) => Number.isFinite(value))
    ) {
      return bounds as [number, number, number, number];
    }
    return null;
  }

  private getNamedStyleLayers(layer: GeoIntLayer): Array<{
    id: string;
    name: string;
    layer: GeoIntLayer;
  }> {
    if (!this.map) return [];

    const existingStyleLayers = this.getCandidateStyleLayers(layer).filter(({ id }) =>
      this.map?.getLayer(id),
    );
    return existingStyleLayers.map(({ id, suffix }) => ({
      id,
      name: existingStyleLayers.length > 1 && suffix ? `${layer.name} ${suffix}` : layer.name,
      layer,
    }));
  }

  private getBeforeStyleLayerId(layers: GeoIntLayer[], layerIndex: number): string | undefined {
    if (!this.map) return undefined;

    for (const layer of layers.slice(layerIndex + 1)) {
      const beforeLayer = this.getCandidateStyleLayers(layer).find(({ id }) =>
        this.map?.getLayer(id),
      );
      if (beforeLayer) return beforeLayer.id;
    }

    if (layerIndex >= 0) {
      const externalBefore = this.getExternalBeforeStyleLayerId(layers[layerIndex]);
      if (externalBefore) return externalBefore;
    }

    // Neither a later store layer nor an explicit beforeId placed this one --
    // it would otherwise land on top of the whole style, above the grid
    // (graticule) and location-pin overlays, which must always stay readable
    // above any imagery. Anchoring it just below the first of those that's
    // actually present keeps that ordering without those plugins having to
    // re-assert it on every sync.
    return this.getFirstTopOverlayLayerId();
  }

  /** The topmost of the "always on top" overlay layers currently in the
   * style (grid lines/labels, location pins/labels, the India boundary
   * outline) -- new layers are anchored just beneath whichever of these is
   * present, so imagery never covers them. Layer ids are hardcoded literals
   * (not imported from their owning plugins in `@geoint/plugins`, which this
   * package doesn't depend on) -- keep this list in sync if any of those
   * layer ids are ever renamed. */
  private getFirstTopOverlayLayerId(): string | undefined {
    if (!this.map) return undefined;
    const topLayerIds = [
      "india-boundary-line",
      "geoint-mosaic-timeline-locations-points",
      "geoint-mosaic-timeline-locations-labels",
      "geoint-graticule-lines-layer",
      "geoint-graticule-labels-layer",
    ];
    for (const id of topLayerIds) {
      if (this.map.getLayer(id)) return id;
    }
    return undefined;
  }

  private getExternalBeforeStyleLayerId(layer: GeoIntLayer | undefined): string | undefined {
    if (!this.map || !layer?.beforeId) return undefined;
    if (this.getCandidateStyleLayers(layer).some(({ id }) => id === layer.beforeId)) {
      return undefined;
    }
    return this.map.getLayer(layer.beforeId) ? layer.beforeId : undefined;
  }

  private getCandidateStyleLayers(layer: GeoIntLayer): Array<{
    id: string;
    suffix?: string;
  }> {
    const nativeLayerIds = layer.metadata.nativeLayerIds;
    if (Array.isArray(nativeLayerIds) && nativeLayerIds.length > 0) {
      return nativeLayerIds
        .filter((id): id is string => typeof id === "string")
        .map((id) => ({ id, suffix: nativeLayerSuffix(id) }));
    }

    if (layer.type === "geojson") {
      return [
        { id: fillExtrusionLayerId(layer.id), suffix: "Extrusions" },
        { id: fillLayerId(layer.id), suffix: "Polygons" },
        { id: lineLayerId(layer.id), suffix: "Lines" },
        { id: circleLayerId(layer.id), suffix: "Points" },
      ];
    }

    if (
      layer.type === "raster" ||
      layer.type === "wms" ||
      layer.type === "wmts" ||
      layer.type === "xyz"
    ) {
      return [{ id: `layer-${layer.id}-raster` }];
    }

    if (layer.type === "video") {
      return [{ id: `layer-${layer.id}-video` }];
    }

    if (layer.type === "image") {
      return [{ id: `layer-${layer.id}-image` }];
    }

    if (layer.type === "vector-tiles") {
      return vectorTileStyleLayerIds(layer).map((id) => ({
        id,
        suffix: vectorTileLayerSuffix(id),
      }));
    }

    if (layer.type === "mbtiles") {
      return mbtilesStyleLayerIds(layer).map((id) => ({
        id,
        suffix: nativeLayerSuffix(id),
      }));
    }

    return [];
  }

  private publishLayerDisplayNames(layers: GeoIntLayer[]): void {
    if (typeof window === "undefined") return;

    const labelWindow = window as GeoIntLayerLabelWindow;
    labelWindow.__GEOINT_LAYER_LABELS__ = Object.fromEntries([
      ...layers
        .flatMap((layer) => this.getNamedStyleLayers(layer))
        .map(({ id, name }): [string, string] => [id, name]),
      // Deck.gl-rendered COG rasters are custom layers absent from the map
      // style, so getNamedStyleLayers (which filters to existing style layers)
      // skips them. Publish their store id -> name directly so the Layer Swipe
      // panel, which lists them by store id via its COG layerProvider, shows a
      // friendly name instead of the raw id. Scoped to "cog-url" (the
      // CogLayerControl rasters the provider lists) to match that scope. See
      // opengeos/GeoInt#1240.
      ...layers
        .filter(
          (layer) =>
            layer.type === "cog" &&
            layer.metadata.sourceKind === "cog-url" &&
            layer.metadata.externalNativeLayer === true,
        )
        .map((layer): [string, string] => [layer.id, layer.name]),
      // The Layer Swipe panel groups all basemap layers under "__basemap__";
      // publish the translated base-layer label last so this synthetic key
      // always wins over a layer that happens to share the id, matching the
      // sidebar. It is published even with no overlay layers, since the panel
      // always lists the basemap entry.
      ["__basemap__", this.backgroundLabel],
    ]);
    window.dispatchEvent(new CustomEvent("geoint-layer-labels-change"));
  }

  /**
   * Clear all published layer display names. Used on teardown so the bridge
   * does not retain stale labels; kept separate from publishLayerDisplayNames,
   * which always re-publishes the basemap entry.
   */
  private clearLayerDisplayNames(): void {
    if (typeof window === "undefined") return;
    (window as GeoIntLayerLabelWindow).__GEOINT_LAYER_LABELS__ = {};
    window.dispatchEvent(new CustomEvent("geoint-layer-labels-change"));
  }

  private addNavigationControl(): boolean {
    if (!this.map || this.navigationControl || !this.controlVisibility.navigation) {
      return false;
    }
    this.navigationControl = new maplibregl.NavigationControl();
    this.map.addControl(this.navigationControl, this.controlPositions.navigation);
    return true;
  }

  private removeNavigationControl(): void {
    if (!this.navigationControl) return;
    this.removeControl(this.navigationControl);
    this.navigationControl = null;
  }

  private addFullscreenControl(): boolean {
    if (!this.map || this.fullscreenControl || !this.controlVisibility.fullscreen) {
      return false;
    }
    // Fullscreen the map container so only the map canvas (and its floating
    // controls) fills the screen. MapLibre defaults to `map.getContainer()`,
    // which is what we want here. The surrounding workspace chrome (toolbar and
    // side panels) is hidden by the app while fullscreen is active: Chromium
    // promotes the fullscreen element to the top layer so the chrome is hidden
    // automatically, but WebKit (the Tauri desktop webview) leaves it painted
    // around the map, so the app hides it via CSS. See opengeos/GeoInt#611.
    this.fullscreenControl = new maplibregl.FullscreenControl();
    this.map.addControl(this.fullscreenControl, this.controlPositions.fullscreen);
    return true;
  }

  private removeFullscreenControl(): void {
    if (!this.fullscreenControl) return;
    this.removeControl(this.fullscreenControl);
    this.fullscreenControl = null;
  }

  private addCompassControl(): boolean {
    if (!this.map || this.compassControl || !this.controlVisibility.compass) {
      return false;
    }
    this.compassControl = new ResetBearingControl({
      label: this.compassLabel,
    });
    this.map.addControl(this.compassControl, this.controlPositions.compass);
    return true;
  }

  private removeCompassControl(): void {
    if (!this.compassControl) return;
    this.removeControl(this.compassControl);
    this.compassControl = null;
  }

  /**
   * Update the compass control's tooltip/aria label, e.g. after a UI language
   * change. The label is cached so a control re-added after a full map
   * reinitialisation picks up the latest translation without an extra call.
   */
  setCompassLabel(label: string): void {
    this.compassLabel = label;
    this.compassControl?.setLabel(label);
  }

  /**
   * Update the label used for the grouped base layer (e.g. after a UI language
   * change). It is published through the layer-display-name bridge so the
   * Layer Swipe panel, which lives outside React, shows the same translated
   * base-layer label as the main layer manager.
   */
  setBackgroundLabel(label: string): void {
    this.backgroundLabel = label;
    this.publishLayerDisplayNames(this.syncedLayers);
  }

  private addGeolocateControl(): boolean {
    if (!this.map || this.geolocateControl || !this.controlVisibility.geolocate) {
      return false;
    }
    const control = new maplibregl.GeolocateControl({
      positionOptions: {
        enableHighAccuracy: true,
      },
      trackUserLocation: true,
    });
    // MapLibre permanently disables the GeolocateControl button on a
    // PERMISSION_DENIED error (code 1). Browsers report code 1 both for a real
    // denial and when the user simply dismisses the permission prompt without
    // choosing, which leaves the button stuck in a blocked state with no way to
    // retry (issue #839). Re-create the control whenever the permission was not
    // actually denied so the button returns to a neutral, clickable state.
    control.on("error", this.handleGeolocateError);
    this.geolocateControl = control;
    this.map.addControl(control, this.controlPositions.geolocate);
    return true;
  }

  private handleGeolocateError = (event: { code?: number }): void => {
    // Only react to PERMISSION_DENIED; other errors (timeout, position
    // unavailable) leave the button usable, so MapLibre's own handling is fine.
    if (!this.map || !this.geolocateControl || event?.code !== 1) return;

    // Snapshot the control that errored. The reset always runs in a later
    // microtask (the Permissions API query's `.then`, or `queueMicrotask`), so
    // we never tear down the control mid error-dispatch. It also means the
    // control could be torn down or replaced in between (e.g. the user toggles
    // it off then on), so recreate() bails unless this exact instance is still
    // mounted and never disturbs a healthy replacement.
    const controlAtError = this.geolocateControl;

    const recreate = (): void => {
      if (!this.map || !this.controlVisibility.geolocate) return;
      if (this.geolocateControl !== controlAtError) return;
      // Re-create the control to clear MapLibre's permanently-disabled button.
      this.removeGeolocateControl();
      this.addGeolocateControl();
    };

    const permissions = typeof navigator !== "undefined" ? navigator.permissions : undefined;
    if (!permissions?.query) {
      // No Permissions API: assume a dismissal so the user is never stuck.
      queueMicrotask(recreate);
      return;
    }
    try {
      permissions
        .query({ name: "geolocation" as PermissionName })
        .then((status) => {
          // Only a pending "prompt" means the dialog was dismissed, so reset to
          // allow a retry. "denied" keeps MapLibre's disabled state, and
          // "granted" (a contradictory code-1) is left alone rather than reset.
          if (status.state === "prompt") recreate();
        })
        .catch(() => recreate());
    } catch {
      // Some Permissions API implementations throw synchronously (partial
      // support, CSP, private browsing). Fall back to a deferred reset so the
      // user is never stuck.
      queueMicrotask(recreate);
    }
  };

  private removeGeolocateControl(): void {
    if (!this.geolocateControl) return;
    this.geolocateControl.off("error", this.handleGeolocateError);
    this.removeControl(this.geolocateControl);
    this.geolocateControl = null;
  }

  private addGlobeControl(): boolean {
    if (!this.map || this.globeControl || !this.controlVisibility.globe) {
      return false;
    }
    this.globeControl = new maplibregl.GlobeControl();
    this.map.addControl(this.globeControl, this.controlPositions.globe);
    return true;
  }

  private removeGlobeControl(): void {
    if (!this.globeControl) return;
    this.removeControl(this.globeControl);
    this.globeControl = null;
  }

  private addTerrainControl(): boolean {
    if (!this.map || this.terrainControl || !this.controlVisibility.terrain) {
      return false;
    }
    this.addTerrainSource();
    this.terrainControl = new TerrainControl({
      source: TERRAIN_SOURCE_ID,
      exaggeration: this.terrainExaggeration,
      label: this.terrainLabel,
      // Double-clicking the button asks the React layer to open the
      // vertical-exaggeration dialog (see TERRAIN_SETTINGS_EVENT).
      onOpenSettings: () => {
        window.dispatchEvent(new CustomEvent(TERRAIN_SETTINGS_EVENT));
      },
    });
    this.map.addControl(this.terrainControl, this.controlPositions.terrain);
    return true;
  }

  /**
   * Turn 3D terrain on for the current control, deferring until the DEM source
   * exists when the style is still loading. Called when the Terrain control is
   * switched on so relief appears without a second click; the pending flag is
   * reconciled by handleStyleReady once the source lands.
   */
  private autoEnableTerrain(): void {
    if (!this.terrainControl) return;
    if (this.map?.getSource(TERRAIN_SOURCE_ID)) {
      this.terrainControl.setEnabled(true);
      this.terrainEnablePending = false;
    } else {
      this.terrainEnablePending = true;
    }
  }

  /** Whether GeoInt's built-in 3D terrain is currently active. */
  isTerrainEnabled(): boolean {
    return this.map?.getTerrain()?.source === TERRAIN_SOURCE_ID;
  }

  /**
   * Enable or disable GeoInt's built-in 3D terrain independently of whether
   * its map button is visible. Plugins such as Flight Simulator use this to
   * guarantee relief while active without changing the user's control layout.
   */
  setTerrainEnabled(enabled: boolean): boolean {
    if (!this.map) return false;
    if (enabled) {
      if (!this.addTerrainSource()) return false;
      if (this.terrainControl) {
        this.terrainControl.setEnabled(true);
      } else if (!this.isTerrainEnabled()) {
        this.map.setCenterClampedToGround(false);
        this.map.setTerrain({
          source: TERRAIN_SOURCE_ID,
          exaggeration: this.terrainExaggeration,
        });
      }
      return this.isTerrainEnabled();
    }
    if (this.isTerrainEnabled()) {
      if (this.terrainControl) {
        this.terrainControl.setEnabled(false);
      } else {
        this.map.setTerrain(null);
        this.map.setCenterClampedToGround(true);
      }
    }
    return !this.isTerrainEnabled();
  }

  private removeTerrainControl(): void {
    // Any deferred auto-enable is void once terrain is being turned off, so a
    // late style load can't re-enable a control the user just hid.
    this.terrainEnablePending = false;
    if (this.map?.getTerrain()?.source === TERRAIN_SOURCE_ID) {
      this.map.setTerrain(null);
      // Mirror TerrainControl.setEnabled(false): restore MapLibre's default
      // center-clamping, which the control turned off to stop terrain from
      // recomputing (and snapping) the zoom while zooming over steep relief.
      this.map.setCenterClampedToGround(true);
    }
    if (!this.terrainControl) return;
    this.removeControl(this.terrainControl);
    this.terrainControl = null;
  }

  /** The current terrain vertical exaggeration. */
  getTerrainExaggeration(): number {
    return this.terrainExaggeration;
  }

  /**
   * Set the terrain vertical exaggeration. Cached so it survives the control
   * being re-added (Controls menu toggle, style reload) and applied live when
   * terrain is already enabled.
   */
  setTerrainExaggeration(exaggeration: number): void {
    // Clamp before caching so the cached value (which seeds the next control
    // built on a Controls-menu toggle / style reload) can't drift from what the
    // live control actually applies, and so the public API is safe regardless of
    // whether the caller pre-validated. Mirrors TerrainControl.setExaggeration.
    const safe = Number.isFinite(exaggeration)
      ? Math.max(0, exaggeration)
      : this.terrainExaggeration;
    this.terrainExaggeration = safe;
    this.terrainControl?.setExaggeration(safe);
  }

  /**
   * Update the terrain control's tooltip/aria label, e.g. after a UI language
   * change. Cached so a re-added control picks up the latest translation.
   */
  setTerrainLabel(label: string): void {
    this.terrainLabel = label;
    this.terrainControl?.setLabel(label);
  }

  private addScaleControl(): boolean {
    if (!this.map || this.scaleControl || !this.controlVisibility.scale) {
      return false;
    }
    // A body-aware scale bar (MapLibre's built-in ScaleControl assumes Earth's
    // radius, so it is wrong on Moon/Mars/Mercury/etc.). The unit system follows
    // the project's map preference (metric / imperial / nautical).
    this.scaleControl = new PlanetaryScaleControl({
      maxWidth: 120,
      unit: this.mapPreferences.scaleUnit,
    });
    this.map.addControl(this.scaleControl, this.controlPositions.scale);
    return true;
  }

  private removeScaleControl(): void {
    if (!this.scaleControl) return;
    this.removeControl(this.scaleControl);
    this.scaleControl = null;
  }

  private addAttributionControl(): boolean {
    if (!this.map || this.attributionControl || !this.controlVisibility.attribution) {
      return false;
    }
    this.attributionControl = new CollapsedAttributionControl();
    this.map.addControl(this.attributionControl, this.controlPositions.attribution);
    return true;
  }

  private removeAttributionControl(): void {
    if (!this.attributionControl) return;
    this.removeControl(this.attributionControl);
    this.attributionControl = null;
  }

  private addLogoControl(): boolean {
    // Never actually render the built-in MapLibre wordmark: MapLibre
    // (BSD-3-Clause) requires no attribution logo, and the UI no longer offers
    // a way to turn this on (see ControlsMenu.tsx's LogosSubmenu). This no-op
    // guards a project file saved with a stale `controlsVisible.logo: true`
    // (from before that toggle was removed) from resurrecting it with no UI
    // path left to turn it back off.
    return false;
  }

  private removeLogoControl(): void {
    if (!this.logoControl) return;
    this.removeControl(this.logoControl);
    this.logoControl = null;
  }

  private addMaptoolkitLogoControl(): boolean {
    if (!this.map || this.maptoolkitLogoControl || !this.controlVisibility["maptoolkit-logo"]) {
      return false;
    }
    this.maptoolkitLogoControl = new MaptoolkitLogoControl();
    this.map.addControl(this.maptoolkitLogoControl, this.controlPositions["maptoolkit-logo"]);
    return true;
  }

  private removeMaptoolkitLogoControl(): void {
    if (!this.maptoolkitLogoControl) return;
    this.removeControl(this.maptoolkitLogoControl);
    this.maptoolkitLogoControl = null;
  }

  private addBuiltInControl(control: BuiltInMapControl): boolean {
    if (control === "navigation") return this.addNavigationControl();
    if (control === "fullscreen") return this.addFullscreenControl();
    if (control === "compass") return this.addCompassControl();
    if (control === "geolocate") return this.addGeolocateControl();
    if (control === "globe") return this.addGlobeControl();
    if (control === "terrain") return this.addTerrainControl();
    if (control === "scale") return this.addScaleControl();
    if (control === "attribution") return this.addAttributionControl();
    if (control === "logo") return this.addLogoControl();
    if (control === "maptoolkit-logo") return this.addMaptoolkitLogoControl();
    return this.addLayerControl();
  }

  private removeBuiltInControl(control: BuiltInMapControl): void {
    if (control === "navigation") this.removeNavigationControl();
    else if (control === "fullscreen") this.removeFullscreenControl();
    else if (control === "compass") this.removeCompassControl();
    else if (control === "geolocate") this.removeGeolocateControl();
    else if (control === "globe") this.removeGlobeControl();
    else if (control === "terrain") this.removeTerrainControl();
    else if (control === "scale") this.removeScaleControl();
    else if (control === "attribution") this.removeAttributionControl();
    else if (control === "logo") this.removeLogoControl();
    else if (control === "maptoolkit-logo") this.removeMaptoolkitLogoControl();
    else this.removeLayerControl();
  }
}

function clampNumber(value: number, min: number, max: number): number {
  if (!Number.isFinite(value)) return min;
  return Math.min(max, Math.max(min, value));
}

function createMapTransformConstraint(
  preferences: MapPreferences,
  map: maplibregl.Map,
  minZoom: number,
  maxZoom: number,
): Parameters<maplibregl.Map["setTransformConstrain"]>[0] {
  return (lngLat, zoom) => {
    const constrainedZoom = clampNumber(zoom, minZoom, maxZoom);
    const bounds = preferences.restrictBounds && normalizeMapBounds(preferences.bounds);
    if (!bounds) {
      return {
        center: new maplibregl.LngLat(
          preferences.renderWorldCopies ? lngLat.lng : clampNumber(lngLat.lng, -180, 180),
          clampNumber(lngLat.lat, -85, 85),
        ),
        zoom: constrainedZoom,
      };
    }

    return {
      center: constrainCenterToVisibleBounds(
        [lngLat.lng, lngLat.lat],
        bounds,
        map,
        constrainedZoom,
      ),
      zoom: constrainedZoom,
    };
  };
}

function constrainMapView(
  view: MapViewState,
  preferences: MapPreferences,
  map: maplibregl.Map | null,
): maplibregl.JumpToOptions {
  const requestedMinZoom = clampNumber(preferences.minZoom, 0, 24);
  // Use the same effective floor the transform constraint enforces so the
  // jumpTo does not land at a zoom the constraint would immediately correct,
  // which would show as a snap when bounds are restricted.
  const minZoom = map
    ? effectiveMinZoomForPreferences(preferences, map, requestedMinZoom)
    : requestedMinZoom;
  const maxZoom = Math.max(minZoom, clampNumber(preferences.maxZoom, 0, MAX_SUPPORTED_ZOOM));

  return {
    center: [
      preferences.renderWorldCopies ? view.center[0] : clampNumber(view.center[0], -180, 180),
      clampNumber(view.center[1], -85, 85),
    ],
    zoom: clampNumber(view.zoom, minZoom, maxZoom),
    bearing: view.bearing,
    pitch: clampNumber(view.pitch, 0, clampNumber(preferences.maxPitch, 0, DEFAULT_MAX_PITCH)),
  };
}

/**
 * Resolve a stable feature id for an identify hit. Prefers the feature's own id;
 * for a GeoJSON layer without one, matches the rendered feature back to a source
 * feature by property equality and returns its id (or array index). Mirrors the
 * in-app Identify behaviour so the scripting API reports consistent ids.
 */
function featureIdForLayer(
  layer: GeoIntLayer,
  feature: maplibregl.MapGeoJSONFeature,
): string | null {
  if (feature.id != null) return String(feature.id);
  if (!layer.geojson) return null;
  const properties = feature.properties ?? {};
  const propertyKeys = Object.keys(properties);
  // With no properties there is nothing to match on, so any "match" would be a
  // fake id (the array index) that breaks if features are reordered — bail out.
  if (propertyKeys.length === 0) return null;
  // Match by full property-set equality (same keys and values), and only accept
  // an UNAMBIGUOUS hit; a non-unique match returns null (no stable id), like the
  // feature.id guard above. MapLibre re-parses object/array property values into
  // fresh references each query, so compare those by JSON rather than identity.
  const valuesEqual = (a: unknown, b: unknown): boolean => {
    if (a === b) return true;
    if (a && b && typeof a === "object" && typeof b === "object") {
      return JSON.stringify(a) === JSON.stringify(b);
    }
    return false;
  };
  const matches = layer.geojson.features
    .map((candidate, index) => ({ candidate, index }))
    .filter(({ candidate }) => {
      const candidateProperties = candidate.properties ?? {};
      if (Object.keys(candidateProperties).length !== propertyKeys.length) {
        return false;
      }
      return propertyKeys.every((key) => valuesEqual(candidateProperties[key], properties[key]));
    });
  if (matches.length !== 1) return null;
  const { candidate, index } = matches[0];
  return String(candidate.id ?? index);
}

function effectiveMinZoomForPreferences(
  preferences: MapPreferences,
  map: maplibregl.Map,
  requestedMinZoom: number,
): number {
  const bounds = preferences.restrictBounds && normalizeMapBounds(preferences.bounds);
  if (!bounds) return requestedMinZoom;

  const mercatorBounds = mercatorBoundsForLngLatBounds(bounds);
  const widthRatio = Math.abs(mercatorBounds.east - mercatorBounds.west);
  const heightRatio = Math.abs(mercatorBounds.south - mercatorBounds.north);
  if (widthRatio <= 0 || heightRatio <= 0) return requestedMinZoom;

  const canvas = map.getCanvas();
  const minZoomForWidth = Math.log2(canvas.clientWidth / (512 * widthRatio));
  const minZoomForHeight = Math.log2(canvas.clientHeight / (512 * heightRatio));

  return clampNumber(Math.max(requestedMinZoom, minZoomForWidth, minZoomForHeight), 0, 24);
}

function constrainCenterToVisibleBounds(
  center: [number, number],
  bounds: MapPreferences["bounds"],
  map: maplibregl.Map,
  zoom: number,
): maplibregl.LngLat {
  const mercatorBounds = mercatorBoundsForLngLatBounds(bounds);
  const worldSize = 512 * 2 ** zoom;
  const halfWidth = map.getCanvas().clientWidth / (2 * worldSize);
  const halfHeight = map.getCanvas().clientHeight / (2 * worldSize);
  const centerMercator = {
    x: mercatorXFromLng(center[0]),
    y: mercatorYFromLat(center[1]),
  };
  const minX = mercatorBounds.west + halfWidth;
  const maxX = mercatorBounds.east - halfWidth;
  const minY = mercatorBounds.north + halfHeight;
  const maxY = mercatorBounds.south - halfHeight;

  return new maplibregl.LngLat(
    lngFromMercatorX(
      minX <= maxX
        ? clampNumber(centerMercator.x, minX, maxX)
        : (mercatorBounds.west + mercatorBounds.east) / 2,
    ),
    latFromMercatorY(
      minY <= maxY
        ? clampNumber(centerMercator.y, minY, maxY)
        : (mercatorBounds.north + mercatorBounds.south) / 2,
    ),
  );
}

function mercatorBoundsForLngLatBounds(bounds: MapPreferences["bounds"]): {
  west: number;
  south: number;
  east: number;
  north: number;
} {
  return {
    west: mercatorXFromLng(bounds[0]),
    south: mercatorYFromLat(bounds[1]),
    east: mercatorXFromLng(bounds[2]),
    north: mercatorYFromLat(bounds[3]),
  };
}

function mercatorXFromLng(lng: number): number {
  return (lng + 180) / 360;
}

function lngFromMercatorX(x: number): number {
  return x * 360 - 180;
}

function mercatorYFromLat(lat: number): number {
  const radians = (clampNumber(lat, -85, 85) * Math.PI) / 180;
  return (1 - Math.log(Math.tan(radians) + 1 / Math.cos(radians)) / Math.PI) / 2;
}

function latFromMercatorY(y: number): number {
  return (Math.atan(Math.sinh(Math.PI * (1 - 2 * y))) * 180) / Math.PI;
}

function normalizeMapBounds(bounds: MapPreferences["bounds"]): MapPreferences["bounds"] | null {
  const [west, south, east, north] = bounds;
  if (![west, south, east, north].every(Number.isFinite)) return null;
  const normalized: MapPreferences["bounds"] = [
    clampNumber(west, -180, 180),
    clampNumber(south, -85, 85),
    clampNumber(east, -180, 180),
    clampNumber(north, -85, 85),
  ];
  if (normalized[0] >= normalized[2] || normalized[1] >= normalized[3]) {
    return null;
  }

  return normalized;
}

function mapBoundsForPreferences(preferences: MapPreferences): maplibregl.LngLatBoundsLike | null {
  const bounds = preferences.restrictBounds && normalizeMapBounds(preferences.bounds);
  if (!bounds) return null;

  return [
    [bounds[0], bounds[1]],
    [bounds[2], bounds[3]],
  ];
}

export function createMapController(): MapController {
  return new MapController();
}
