import { DEFAULT_LAYER_STYLE, useAppStore, type GeoIntLayer } from "@geoint/core";
import maplibregl, {
  type GeoJSONSource,
  type Map as MapLibreMap,
  type MapLayerMouseEvent,
  type Popup,
} from "maplibre-gl";
import {
  resolveUrl,
  TimeSliderControl,
  type SourceSpec,
  type TimeSliderConfig,
  type TimeSliderOptions,
} from "maplibre-gl-time-slider";
import { loadMosaic } from "maplibre-gl-raster";
import type { GeoIntAppAPI, GeoIntMapControlPosition, GeoIntPlugin } from "../types";
import { acquireMosaicLayer, releaseMosaicLayer, type MosaicId } from "./mosaic-layer-cache";
import {
  buildTimeFilter,
  pickGranularity,
  type TimeBinding,
  type TimeGranularity,
} from "./time-slider-binding";
import {
  getTemporalLayerAdapter,
  isSelectorTimeBinding,
  nearestTimeIndex,
  resolveSelectorDisplayUnits,
  subscribeTemporalLayers,
  TIME_GRANULARITIES,
  toEpochMsAxis,
  type SelectorTimeBinding,
  type TemporalLayerAdapter,
} from "./temporal-layers";
import { usesMosaicManifest } from "./time-slider-source-url";

export const MOSAIC_TIMELINE_PLUGIN_ID = "geoint-mosaic-timeline";
const PANEL_ID = MOSAIC_TIMELINE_PLUGIN_ID;
/** Panel id for the Mosaic Timeline, so related map actions can
 * open it via `openRightPanel`. */
export const MOSAIC_TIMELINE_PANEL_ID = PANEL_ID;

/** A request to point the mounted panel at a specific site. */
type LocationTimelineRequest = {
  locationName: string;
  fly?: boolean;
};

/** The currently mounted panel's handler, wired up by `buildPanel`. Also used
 * by this same file's own on-map location pins (see the "Location Pins"
 * section below) to drive the panel from a pin click, without the pin layer
 * needing a reference into the panel's own internals. */
let locationTimelineHandler: ((request: LocationTimelineRequest) => void) | null = null;

/** A request that arrived before the panel had mounted a handler (the normal
 * case for a pin click opening the panel from closed: `openRightPanel`
 * only schedules the panel's mount, it doesn't run it synchronously, so a
 * `showLocationTimeline` call made right after would otherwise find no
 * handler yet and silently drop the request). `buildPanel` replays this the
 * moment it registers its handler, so the request is never lost regardless
 * of whether the panel was already open. */
let pendingLocationRequest: LocationTimelineRequest | null = null;

/** Ask the Mosaic Timeline panel to select the site and show its year
 * timeline. The caller is responsible for opening the panel first via
 * `appRef.openRightPanel(MOSAIC_TIMELINE_PANEL_ID)` — but does not need to
 * wait for it to finish mounting first: if the panel isn't mounted yet, the
 * request is queued and replayed as soon as it is. */
export function showLocationTimeline(locationName: string, options: { fly?: boolean } = {}): void {
  const request: LocationTimelineRequest = { locationName, fly: options.fly };
  if (locationTimelineHandler) {
    locationTimelineHandler(request);
  } else {
    pendingLocationRequest = request;
  }
}

const MASK_SOURCE = "geoint-mosaic-timeline-mask";
const MASK_FILL = "geoint-mosaic-timeline-mask-fill";
const MASK_SHADOW_SOURCE = "geoint-mosaic-timeline-shadow";
const MASK_SHADOW_BLUR = "geoint-mosaic-timeline-shadow-blur";
const MASK_SHADOW_EDGE = "geoint-mosaic-timeline-shadow-edge";

const EMPTY_GEOJSON = { type: "FeatureCollection" as const, features: [] };

const CROSSFADE_MS = 400;
const CROSSFADE_STEPS = 12;
const SCRUB_DEBOUNCE_MS = 150;

// The mosaic DB has acquisition dates back to 2016 for some locations, but
// the timeline deliberately only ever shows this year onward (matching the
// deployment's supported 2020-2026 display range) -- older mosaics
// are still in the DB/still reachable via /mosaics/dates directly, just
// filtered out of this panel's date scrubber.
const MOSAIC_TIMELINE_MIN_YEAR = 2020;

// -----------------------------------------------------------------------------
// Modern UI Helpers
// -----------------------------------------------------------------------------

function createIcon(name: string, className = "w-4 h-4"): SVGSVGElement {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("xmlns", "http://www.w3.org/2000/svg");
  svg.setAttribute("width", "16");
  svg.setAttribute("height", "16");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "2");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.classList.add(...className.split(" "));

  let path = "";
  switch (name) {
    case "play": path = '<polygon points="5 3 19 12 5 21 5 3"></polygon>'; break;
    case "pause": path = '<rect x="6" y="4" width="4" height="16"></rect><rect x="14" y="4" width="4" height="16"></rect>'; break;
    case "chevron-left": path = '<polyline points="15 18 9 12 15 6"></polyline>'; break;
    case "chevron-right": path = '<polyline points="9 18 15 12 9 6"></polyline>'; break;
    case "search": path = '<circle cx="11" cy="11" r="8"></circle><line x1="21" y1="21" x2="16.65" y2="16.65"></line>'; break;
    case "cloud": path = '<path d="M17.5 19c0-1.7-1.3-3-3-3h-11c-1.7 0-3-1.3-3-3s1.3-3 3-3c.3 0 .6 0 .9.1C4.8 6.5 7.4 4 10.5 4c3.3 0 6 2.7 6 6h1c2.5 0 4.5 2 4.5 4.5S20 19 17.5 19z"></path>'; break;
    case "star": path = '<polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"></polygon>'; break;
    case "eye": path = '<path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"></path><circle cx="12" cy="12" r="3"></circle>'; break;
    case "eye-off": path = '<path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24"></path><line x1="1" y1="1" x2="23" y2="23"></line>'; break;
    case "alert-circle": path = '<circle cx="12" cy="12" r="10"></circle><line x1="12" y1="8" x2="12" y2="12"></line><line x1="12" y1="16" x2="12.01" y2="16"></line>'; break;
    case "info": path = '<circle cx="12" cy="12" r="10"></circle><line x1="12" y1="16" x2="12" y2="12"></line><line x1="12" y1="8" x2="12.01" y2="8"></line>'; break;
  }
  svg.innerHTML = path;
  return svg;
}

function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  text?: string,
  className?: string,
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

const cls = {
  panel: "flex flex-col gap-4 h-full p-4 text-xs text-foreground overflow-y-auto",
  section: "flex flex-col gap-3 p-4 border border-border rounded-lg bg-card shadow-sm",
  label: "text-[11px] font-medium text-muted-foreground",
  input: "w-full min-w-0 box-border px-3 py-2 rounded-md border border-border bg-background text-foreground text-xs placeholder:text-muted-foreground focus:outline-none focus:ring-1 focus:ring-ring transition-colors",
  status: "text-xs text-muted-foreground leading-relaxed px-1 flex items-center gap-1.5 mt-1",
  list: "flex flex-col gap-0.5 max-h-64 overflow-y-auto border border-border rounded-md bg-background p-1",
  listRow: "flex items-center justify-between gap-2 px-3 py-2 cursor-pointer rounded-md hover:bg-accent hover:text-accent-foreground transition-colors text-xs",
  listRowActive: "bg-accent text-accent-foreground font-medium",
  count: "text-[11px] text-muted-foreground",
  row: "flex items-center gap-2",
  buttonPrimary: "inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-md bg-primary text-primary-foreground text-xs font-medium hover:bg-primary/90 transition-colors disabled:opacity-50 disabled:pointer-events-none disabled:cursor-not-allowed",
  buttonOutline: "inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-md border border-border bg-transparent text-foreground text-xs font-medium hover:bg-accent hover:text-accent-foreground transition-colors disabled:opacity-50 disabled:pointer-events-none disabled:cursor-not-allowed",
  buttonIcon: "inline-flex items-center justify-center p-2 rounded-md border border-border bg-transparent text-foreground hover:bg-accent hover:text-accent-foreground transition-colors disabled:opacity-50 disabled:pointer-events-none disabled:cursor-not-allowed",
  dateLabel: "text-xs font-semibold min-w-[100px] text-center text-foreground tabular-nums",
  checkRow: "flex items-center gap-2 text-xs text-foreground cursor-pointer select-none hover:text-foreground/80 transition-colors",
  trackRow: "flex items-center gap-3 my-2",
  yearLabel: "text-[11px] text-muted-foreground font-medium tabular-nums w-10",
  trackWrap: "relative h-6 flex-1 cursor-pointer group",
  trackLine: "absolute left-0 right-0 top-1/2 h-1 bg-border rounded-full transform -translate-y-1/2 pointer-events-none",
  select: "rounded-md border border-border bg-background text-foreground px-2 py-1.5 text-xs focus:outline-none focus:ring-1 focus:ring-ring transition-colors",
} as const;

// -----------------------------------------------------------------------------
// Types & Labels
// -----------------------------------------------------------------------------

interface MosaicLocation {
  location_id: number;
  location_name: string;
  center_lat: number;
  center_lon: number;
  radius_m: number;
  mosaic_count: number;
}

interface MosaicDateEntry {
  mosaic_id: MosaicId;
  mosaic_no: number;
  acquisition_date: string;
}

interface MosaicStatus {
  available: boolean;
  message: string;
}

interface MosaicBbox {
  west: number;
  south: number;
  east: number;
  north: number;
}

interface MosaicTimelineLabels {
  title: string;
  locationLabel: string;
  searchPlaceholder: string;
  noMatchingLocations: string;
  loadingLocations: string;
  selectLocationFirst: string;
  loadingDates: string;
  noDatesForLocation: string;
  chooseLocation: string;
  datesFailed: string;
  unavailable: string;
  cogUnsupported: string;
  addFailed: string;
  play: string;
  pause: string;
  previous: string;
  next: string;
  showLatest: string;
  fpsLabel: string;
  playbackSpeed: string;
  adding: (label: string) => string;
  added: (label: string) => string;
}

const labels: MosaicTimelineLabels = {
  title: "Mosaic Timeline",
  locationLabel: "Dataset",
  searchPlaceholder: "Search locations...",
  noMatchingLocations: "No matching locations",
  loadingLocations: "Loading locations...",
  selectLocationFirst: "Choose a location",
  loadingDates: "Loading dates...",
  noDatesForLocation: "No mosaics for this location",
  chooseLocation: "Choose a location to begin.",
  datesFailed: "Could not load dates for this location",
  unavailable: "Satellite mosaic database is not configured on this server.",
  cogUnsupported: "This GeoInt host cannot visualize remote GeoTIFF assets",
  addFailed: "Could not load the mosaic",
  play: "Play",
  pause: "Pause",
  previous: "Previous",
  next: "Next",
  showLatest: "Show latest",
  fpsLabel: "FPS",
  playbackSpeed: "Playback speed",
  adding: (label) => `Loading ${label}...`,
  added: (label) => `Showing ${label}`,
};

// -----------------------------------------------------------------------------
// API Helpers
// -----------------------------------------------------------------------------

function resolveSidecarBaseUrl(): string {
  if (typeof window === "undefined" || !window.location) return "http://127.0.0.1:8765";
  const { protocol, hostname, port, origin } = window.location;
  const isTauri = protocol === "tauri:" || hostname === "tauri.localhost";
  const isViteDev = port === "5173";
  if (!isTauri && !isViteDev && (protocol === "http:" || protocol === "https:")) {
    return `${origin}/sidecar`;
  }
  return "http://127.0.0.1:8765";
}

async function fetchMosaicJson<T>(path: string): Promise<T> {
  const res = await fetch(`${resolveSidecarBaseUrl()}${path}`);
  if (!res.ok) {
    const body = (await res.json().catch(() => null)) as { detail?: unknown } | null;
    throw new Error(typeof body?.detail === "string" ? body.detail : `HTTP ${res.status}`);
  }
  return (await res.json()) as T;
}

function mosaicImageUrl(mosaicId: MosaicId): string {
  return `${resolveSidecarBaseUrl()}/mosaics/image/${mosaicId}`;
}

// A frame is shown as map TILES when the server can make them (the date's original tiles, or tiles cut once from the stitched mosaic): the map then loads only what
// is in view, nothing is decoded in the page and a frame appears at once however large the mosaic is. When a mosaic cannot be shown as tiles, the frame is one
// georeferenced MapLibre image source, exactly as before.
interface MosaicTileInfo {
  source: "tiles" | "cut" | "none";
  url?: string;
  minzoom?: number;
  maxzoom?: number;
  bounds?: [number, number, number, number];
}

function fetchMosaicTileInfo(mosaicId: MosaicId): Promise<MosaicTileInfo> {
  return fetchMosaicJson<MosaicTileInfo>(`/mosaics/tiles/${mosaicId}/info`);
}

/** The layer for one timeline frame: tiles when possible, else the whole picture. Resolves to the new layer's id. */
async function addMosaicFrameLayer(displayLabel: string, mosaicId: MosaicId, bbox: MosaicBbox): Promise<string> {
  const bounds: [number, number, number, number] = [bbox.west, bbox.south, bbox.east, bbox.north];
  try {
    const info = await fetchMosaicTileInfo(mosaicId);
    if (info.source !== "none" && info.url) {
      return useAppStore.getState().addTileLayer(displayLabel, {
        tiles: [`${resolveSidecarBaseUrl()}${info.url}`],
        type: "raster",
        tileSize: 256,
        minzoom: info.minzoom,
        maxzoom: info.maxzoom,
        bounds: info.bounds ?? bounds,
        metadata: { mosaicTiles: true, mosaicId, bounds },
      });
    }
  } catch {
    // Tiles are an optimisation: fall through to the whole picture.
  }
  return useAppStore.getState().addImageOverlayLayer(
    displayLabel,
    {
      url: mosaicImageUrl(mosaicId),
      coordinates: [
        [bbox.west, bbox.north],
        [bbox.east, bbox.north],
        [bbox.east, bbox.south],
        [bbox.west, bbox.south],
      ],
    },
    { bounds },
  );
}

// Frame-ahead prefetch: for a mosaic that can be tiles, asking for its tile info is all the browser does (the server prepares the zoomed-out tiles in the
// background); only a mosaic that cannot be tiles has its whole picture fetched into the HTTP cache.
const MOSAIC_PREFETCH_LOOKAHEAD = 2;
const prefetchedMosaicIds = new Set<MosaicId>();

function prefetchMosaicImage(mosaicId: MosaicId): void {
  if (prefetchedMosaicIds.has(mosaicId)) return;
  prefetchedMosaicIds.add(mosaicId);
  fetchMosaicTileInfo(mosaicId)
    .then((info) => (info.source !== "none" ? undefined : fetch(mosaicImageUrl(mosaicId), { cache: "force-cache" }).then(() => undefined)))
    .catch(() => {
      // Best-effort only -- a failed prefetch just means the real load (via
      // addMosaicLayer) fetches it fresh itself, same as before this existed.
      prefetchedMosaicIds.delete(mosaicId);
    });
}

/** Warms the browser HTTP cache for the next `MOSAIC_PREFETCH_LOOKAHEAD`
 * dates after `index` in `dates`, so playback/scrubbing forward rarely waits
 * on a cold network fetch for the frame it's about to show. */
function prefetchUpcomingMosaics(dates: readonly MosaicDateEntry[], index: number): void {
  for (let ahead = 1; ahead <= MOSAIC_PREFETCH_LOOKAHEAD; ahead += 1) {
    const entry = dates[index + ahead];
    if (entry) prefetchMosaicImage(entry.mosaic_id);
  }
}

/** `2026-09-25` -> `25-09-2026` (dates are shown dd-mm-yyyy everywhere; stored values stay ISO). */
function dmy(iso: string): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso);
  return m ? `${m[3]}-${m[2]}-${m[1]}` : iso;
}

function normalizeLocationName(name: string): string {
  return name.toLowerCase().replace(/[^a-z0-9]/g, "");
}

/** Frame the map on a site's image so the whole layer is a perfect fit with a
 * little breathing room — more margin at the top and bottom, tighter on the
 * sides. Every timeline path uses this same fit, so all mosaic layers zoom to the
 * same extent. */
export function fitMosaicImage(
  map: MapLibreMap | null | undefined,
  extent: [number, number, number, number],
): void {
  if (!map) return;
  const [west, south, east, north] = extent;
  map.fitBounds(
    [
      [west, south],
      [east, north],
    ],
    { padding: { top: 72, bottom: 72, left: 48, right: 48 }, maxZoom: 17, duration: 900 },
  );
}

// Fixed zoom for every "click a place and go" camera move -- the initial
// fly-to-location AND the later bbox-based recenter both pin to this same
// value now (see the bbox recenter's own comment for why it stopped leaving
// zoom untouched). Exported so every entry point -- this panel's own
// location rows and map pins -- lands on
// the exact same zoom instead of each hardcoding its own value. Only used for
// the one-time initial fly-to (selecting a location, or the bbox-centroid
// correction below) -- playback/scrubbing between dates never moves the
// camera at all, so this has no effect on that.
export const MOSAIC_CAMERA_ZOOM = 13;

/**
 * Fly to a location, landing exactly centered on the map at
 * {@link MOSAIC_CAMERA_ZOOM}. Shared by this panel's own location rows and
 * map-pin actions so both land the same way.
 *
 * Waits two animation frames before actually moving the camera. The Mosaic
 * Timeline panel occupies real width as a flex sibling of the map (not an
 * overlay), so opening/closing it resizes the map's own container; MapCanvas
 * picks that up via a `ResizeObserver` and calls `map.resize()` on its own
 * next animation frame (see `frontend/geoint/packages/map/src/MapCanvas.tsx`). A
 * `flyTo` issued in the same tick a panel opens/closes computes its
 * centering math against the canvas's stale, pre-resize width -- the
 * destination is centered in the map as it was a moment ago, then visibly
 * drifts off-center once the resize lands a frame later. Two frames covers
 * both the layout reflow and the observer's own rAF callback; calling
 * `map.resize()` once more here directly is a cheap no-op if it already
 * happened and a real fix if it hadn't yet.
 */
export function flyToLocationCentered(
  map: MapLibreMap | null | undefined,
  lon: number,
  lat: number,
  options: { immediate?: boolean } = {},
): void {
  if (!map) return;
  // `immediate` skips the frame-wait/resize entirely: it's only needed when
  // this fly might be racing a right panel that is opening/resizing in the
  // very same gesture (a map-pin action, which may need to open
  // the Mosaic Timeline panel from closed). The panel's own location rows
  // can only ever be clicked while that panel is already open at its
  // current, settled size, so waiting two frames and force-resizing there
  // bought nothing but a needless flight delay on literally every row click
  // -- by far the most common case -- for a race that can't happen in it.
  if (options.immediate) {
    map.flyTo({ center: [lon, lat], zoom: MOSAIC_CAMERA_ZOOM, duration: 900 });
    return;
  }
  requestAnimationFrame(() => {
    requestAnimationFrame(() => {
      map.resize();
      map.flyTo({ center: [lon, lat], zoom: MOSAIC_CAMERA_ZOOM, duration: 900 });
    });
  });
}

function maskGeoJson(bbox: MosaicBbox) {
  const { west, south, east, north } = bbox;
  return {
    type: "Feature" as const,
    properties: {},
    geometry: {
      type: "Polygon" as const,
      coordinates: [
        [[-180, -90], [180, -90], [180, 90], [-180, 90], [-180, -90]],
        [[west, south], [west, north], [east, north], [east, south], [west, south]],
      ],
    },
  };
}

function bboxLineGeoJson(bbox: MosaicBbox) {
  const { west, south, east, north } = bbox;
  return {
    type: "Feature" as const,
    properties: {},
    geometry: {
      type: "Polygon" as const,
      coordinates: [[[west, south], [east, south], [east, north], [west, north], [west, south]]],
    },
  };
}

function ensureMask(map: MapLibreMap | null | undefined): void {
  if (!map) return;
  if (!map.getSource(MASK_SOURCE)) {
    map.addSource(MASK_SOURCE, { type: "geojson", data: EMPTY_GEOJSON });
    map.addLayer({ id: MASK_FILL, type: "fill", source: MASK_SOURCE, paint: { "fill-color": "#000000", "fill-opacity": 0.28 } });
  }
  if (!map.getSource(MASK_SHADOW_SOURCE)) {
    map.addSource(MASK_SHADOW_SOURCE, { type: "geojson", data: EMPTY_GEOJSON });
    // A red bounding box right at the loaded image's true edge -- a soft red
    // glow behind a crisp red line, so the border reads clearly against both
    // light and dark imagery instead of blending into it.
    map.addLayer({ id: MASK_SHADOW_BLUR, type: "line", source: MASK_SHADOW_SOURCE, paint: { "line-color": "#ff0000", "line-width": 14, "line-blur": 10, "line-opacity": 0.35 } });
    map.addLayer({ id: MASK_SHADOW_EDGE, type: "line", source: MASK_SHADOW_SOURCE, paint: { "line-color": "#ff0000", "line-width": 2.5, "line-opacity": 0.95 } });
  }
}

/**
 * Draws the same dimming-fill-plus-red-outline bbox overlay the Mosaic
 * Timeline shows for its current frame, over `bbox` on `map` -- exported so
 * other features that load mosaic/change-detection imagery (the AI
 * Assistant's before/after "View imagery", see AssistantPanel.tsx) can frame
 * their own loaded extent the same visible way, without duplicating this
 * source/layer setup. Pass `bbox: null` to clear it without removing the
 * layers/sources outright (see {@link clearMosaicBoundsOverlay} for that).
 */
export function showMosaicBoundsOverlay(map: MapLibreMap | null | undefined, bbox: MosaicBbox | null): void {
  if (!map) return;
  ensureMask(map);
  (map.getSource(MASK_SOURCE) as GeoJSONSource | undefined)?.setData(bbox ? maskGeoJson(bbox) : EMPTY_GEOJSON);
  (map.getSource(MASK_SHADOW_SOURCE) as GeoJSONSource | undefined)?.setData(bbox ? bboxLineGeoJson(bbox) : EMPTY_GEOJSON);
}
// Internal alias -- every existing call site in this file keeps using the
// short name.
const updateMask = showMosaicBoundsOverlay;

/** Removes the bbox overlay's layers/sources outright (vs.
 * {@link showMosaicBoundsOverlay}'s `bbox: null`, which just clears the data
 * and leaves empty layers/sources in place) -- exported for the same reason
 * as `showMosaicBoundsOverlay` above. */
export function clearMosaicBoundsOverlay(map: MapLibreMap | null | undefined): void {
  removeMask(map);
}

function removeMask(map: MapLibreMap | null | undefined): void {
  if (!map) return;
  if (map.getLayer(MASK_FILL)) map.removeLayer(MASK_FILL);
  if (map.getSource(MASK_SOURCE)) map.removeSource(MASK_SOURCE);
  if (map.getLayer(MASK_SHADOW_BLUR)) map.removeLayer(MASK_SHADOW_BLUR);
  if (map.getLayer(MASK_SHADOW_EDGE)) map.removeLayer(MASK_SHADOW_EDGE);
  if (map.getSource(MASK_SHADOW_SOURCE)) map.removeSource(MASK_SHADOW_SOURCE);
}

/** Shared by both plugins in this file (this one, and the generic Time
 * Slider merged in below) so the dock always matches the in-app light/dark
 * toggle rather than the system `prefers-color-scheme`. */
function resolveDocumentTheme(): "light" | "dark" {
  if (typeof document === "undefined") return "light";
  return document.documentElement.classList.contains("dark") ? "dark" : "light";
}

// -----------------------------------------------------------------------------
// State & Layer Management
// -----------------------------------------------------------------------------

interface MosaicSelection {
  locationId: number;
  mosaicId: MosaicId;
}

let appRef: GeoIntAppAPI | null = null;
let panelContainer: HTMLElement | null = null;
let disposePanel: (() => void) | null = null;
let unregisterPanel: (() => void) | null = null;

interface ActiveMosaicEntry {
  layerId: string;
  mosaicId: MosaicId;
}
let activeEntries: ActiveMosaicEntry[] = [];
let currentSelection: MosaicSelection | null = null;
let timelineVisible = true;
let unwatchDirectLayerRemoval: (() => void) | null = null;
const failedMosaicIds = new Set<MosaicId>();

/** The crossfade `setInterval` a `pushActiveLayer` call is currently running,
 * if any -- so switching to a different location mid-crossfade can cancel it
 * outright via `clearActiveLayers` instead of leaving it ticking against
 * layers that call has already force-removed. Harmless on its own (every
 * tick is wrapped in try/catch and `releaseMosaicLayer` is a no-op once a
 * mosaic's refcount is already at 0), but a leftover timer has no reason to
 * keep running past the location it belonged to. */
let activeCrossfadeTimer: ReturnType<typeof setInterval> | null = null;

/**
 * Make `layerId` the single active mosaic layer, crossfading it in over
 * whatever frame(s) were showing before instead of deleting the old one
 * first and fading the new one in from nothing — the old frame fades out
 * while the new one fades in, at the same time, so one dissolves into the
 * other. The old layer(s) are only actually removed once the crossfade
 * finishes, so there is never a moment with neither frame visible, and never
 * a moment with both left behind afterward — exactly one mosaic layer
 * remains, on the map and in the Layers panel, once this settles.
 *
 * `freshlyCreated` (true for a layer `acquireMosaicLayer` just loaded, false
 * for one it handed back already-loaded from its cache) controls only
 * whether the *new* layer itself needs to animate in from opacity 0 — an
 * already-loaded layer already carries whatever opacity it last had.
 */
function pushActiveLayer(layerId: string, mosaicId: MosaicId, freshlyCreated: boolean, visible: boolean): void {
  const oldEntries = activeEntries.filter((entry) => entry.mosaicId !== mosaicId);
  activeEntries = [{ layerId, mosaicId }];
  useAppStore.getState().setLayerVisibility(layerId, visible);

  const setOpacity = (id: string, value: number): void => {
    try { useAppStore.getState().updateLayer(id, { opacity: value }); } catch { /* ignore */ }
  };
  if (freshlyCreated) setOpacity(layerId, 0);

  const releaseOld = (): void => {
    for (const entry of oldEntries) {
      try { releaseMosaicLayer(entry.mosaicId); } catch { /* ignore */ }
    }
  };

  // Nothing to visually blend: either the timeline is hidden (no point
  // animating), or the new layer is already at full opacity with nothing
  // behind it to fade from (its very first frame after selecting a location).
  if (!visible || (oldEntries.length === 0 && !freshlyCreated)) {
    releaseOld();
    return;
  }

  if (activeCrossfadeTimer !== null) clearInterval(activeCrossfadeTimer);
  let step = 0;
  const timer = setInterval(() => {
    step += 1;
    const t = Math.min(1, step / CROSSFADE_STEPS);
    if (freshlyCreated) setOpacity(layerId, t);
    for (const entry of oldEntries) setOpacity(entry.layerId, 1 - t);
    if (t >= 1) {
      clearInterval(timer);
      if (activeCrossfadeTimer === timer) activeCrossfadeTimer = null;
      releaseOld();
    }
  }, CROSSFADE_MS / CROSSFADE_STEPS);
  activeCrossfadeTimer = timer;
}

function clearActiveLayers(): void {
  if (activeCrossfadeTimer !== null) {
    clearInterval(activeCrossfadeTimer);
    activeCrossfadeTimer = null;
  }
  for (const entry of activeEntries) {
    try { releaseMosaicLayer(entry.mosaicId); } catch { /* ignore */ }
  }
  activeEntries = [];
}

/**
 * Watches for the currently-displayed mosaic layer disappearing from the
 * store by a route other than this plugin's own (i.e. the user deleted it
 * directly from the Layers panel, not by switching location/date here) --
 * every path *this* plugin uses to swap/clear the layer already tears the
 * mask down with it (clearActiveLayers/clearLocationLayers/deactivate), but
 * a direct Layers-panel delete bypasses all of those, so the dimming/bbox
 * mask was left behind on the map with no layer left to belong to. Bound in
 * `activate`, unbound in `deactivate` (see mosaicTimelinePlugin below).
 */
function watchForDirectLayerRemoval(app: GeoIntAppAPI): () => void {
  return useAppStore.subscribe((state) => {
    if (activeEntries.length === 0) return;
    const stillPresent = activeEntries.some((entry) => state.layers.some((l) => l.id === entry.layerId));
    if (stillPresent) return;
    clearActiveLayers();
    currentSelection = null;
    removeMask(app.getMap?.());
  });
}

/** Remove every on-map layer for one location — the panel's own mosaic COG,
 * plus any location-pin image overlay (`"Place (year)"`) — so selecting a
 * location or clicking a pin can never stack a second layer for the same
 * place. Matched by the `"Place — date"` / `"Place (year)"` naming convention. */
function clearLocationLayers(locationName: string): void {
  clearActiveLayers();
  for (const layer of useAppStore.getState().layers) {
    if (!layer.name) continue;
    const samePlace = layer.name === locationName || layer.name.startsWith(`${locationName} `);
    if (samePlace) {
      try { useAppStore.getState().removeLayer(layer.id); } catch { /* ignore */ }
    }
  }
}

// -----------------------------------------------------------------------------
// Timeline Control Component
// -----------------------------------------------------------------------------

interface TimelineApi {
  setDates(dates: MosaicDateEntry[], options?: { isolate?: boolean; autoLoad?: boolean }): void;
  setEnabled(enabled: boolean): void;
  /** Pause and drop the current date list without collapsing the dock --
   * for switching to a DIFFERENT location that may well have its own dates
   * a moment later. See `clear()` for when there truly are none. */
  reset(): void;
  /** Pause, drop the date list, AND collapse the dock -- for when a location
   * is confirmed to have no mosaic dates at all. */
  clear(): void;
  stop(): void;
  refresh(): void;
  getDates(): MosaicDateEntry[];
  goToId(id: MosaicId): void;
}

/** The on-map scrubber dock, so `deactivate()` can tear it down even if the
 * panel's own render-cleanup did not already (belt and suspenders). */
let mosaicSliderDock: TimeSliderControl | null = null;

/**
 * Builds the mosaic scrubber on top of the real maplibre-gl-time-slider dock
 * — the same bottom-docked bar, play/pause/prev/next buttons, and scrub axis
 * as the standalone Time Slider plugin — but with **no data sources ever
 * registered on it**. Frames are loaded as image overlays by this file, while
 * the control supplies its polished, themed UI for free (it reads the same
 * `.maplibregl-time-slider-dock`/`.ts-*`
 * CSS already loaded for that plugin). Every date change instead drives
 * `onFrame`, which this file's own `addMosaicLayer`/`pushActiveLayer`
 * crossfade logic handles exactly as before — this control is scrubber UI
 * only, not a renderer.
 */
function buildTimelineControl(
  app: GeoIntAppAPI,
  options: { onFrame: (index: number, isolate: boolean) => void },
): TimelineApi {
  let dates: MosaicDateEntry[] = [];
  let dateList: Date[] = [];
  let scrubTimer: ReturnType<typeof setTimeout> | null = null;

  const indexForDate = (date: Date): number => {
    const t = date.getTime();
    return dateList.findIndex((d) => d.getTime() === t);
  };

  const ensureDock = (): { control: TimeSliderControl; justCreated: boolean } => {
    if (mosaicSliderDock) return { control: mosaicSliderDock, justCreated: false };
    const control = new TimeSliderControl({
      dates: dateList.length ? dateList : [new Date()],
      granularity: "day",
      granularities: ["day", "month", "year"],
      dateFormat: "DD-MM-YYYY",
      // ~0.5 fps (2s/step), matching the old scrubber's own default pace.
      speed: 2000,
      collapsible: true,
      collapsed: false,
      theme: resolveDocumentTheme(),
      sources: [],
    });
    control.on("change", (event) => {
      const index = indexForDate(event.state.currentDate);
      if (index < 0) return;
      // Debounced like the old pointer-drag scrub: a fast scrub/playback tick
      // only loads the frame it settles on, not every date passed over.
      if (scrubTimer !== null) clearTimeout(scrubTimer);
      scrubTimer = setTimeout(() => {
        scrubTimer = null;
        options.onFrame(index, false);
      }, SCRUB_DEBOUNCE_MS);
    });
    app.addMapControl(control, "bottom-left");
    mosaicSliderDock = control;
    // Without this the dock's theme was set once at creation
    // (`theme: resolveDocumentTheme()` above) and then frozen -- toggling the
    // in-app light/dark mode afterward never reached it, which is exactly
    // "dark mode on, timeline panel stays white" (see stopThemeSync in
    // deactivate below, and startThemeSync's own comment on the bug this
    // used to have for the *other* dock this file also builds).
    startThemeSync(control);
    return { control, justCreated: true };
  };

  /** Cancels any pending debounced load from the "change" listener, so a
   * direct call below can never be duplicated by a stale scrub timer. */
  const cancelPendingScrub = (): void => {
    if (scrubTimer !== null) {
      clearTimeout(scrubTimer);
      scrubTimer = null;
    }
  };

  /**
   * Navigate to `index` and load it unconditionally. `TimeSliderControl.goTo`
   * is a no-op "if unchanged" (its own doc comment) — relying on it alone to
   * trigger a load meant a location switch silently loaded nothing whenever
   * the control's already-current date happened to coincide with the new
   * target (a real intermittent bug: "sometimes it just won't load"). Calling
   * `onFrame` directly here guarantees every explicit navigation loads,
   * whether or not the control's own "change" event happens to fire too.
   */
  const goToIndex = (control: TimeSliderControl, index: number): void => {
    cancelPendingScrub();
    control.goTo(dateList[index]);
    options.onFrame(index, false);
  };

  /**
   * Expands the dock and re-asserts it a moment later. `TimeSliderControl`'s
   * `expand()` toggles a CSS class AND resizes the map (it reserves layout
   * space for the dock rather than overlaying it -- see the package's own
   * `_applyCollapsed`/`_installLayout`). On the very first location of a
   * session, the dock's DOM was only just inserted into the page a moment
   * earlier by `ensureDock`'s `addMapControl`, and that layout-reserving
   * wrapper needs a layout pass to settle before toggling collapse state
   * reliably applies -- calling `expand()` in the very same tick could
   * silently not visually take effect, which is exactly "the timeline
   * doesn't open on the first attempt but does on a retry" (the retry's
   * `expand()` runs long after that layout has settled). A second,
   * rAF-deferred `expand()` call costs nothing when the first one already
   * worked (it's a plain idempotent state set), and fixes it when it didn't.
   */
  const expandDock = (control: TimeSliderControl): void => {
    control.expand();
    requestAnimationFrame(() => requestAnimationFrame(() => control.expand()));
  };

  return {
    setDates(next, setOptions: { isolate?: boolean; autoLoad?: boolean } = {}) {
      dates = next;
      dateList = next.map((entry) => new Date(entry.acquisition_date));
      if (dateList.length === 0) {
        mosaicSliderDock?.collapse();
        return;
      }
      const { control, justCreated } = ensureDock();
      const apply = (): void => {
        control.setDates(dateList);
        expandDock(control);
        if (setOptions.autoLoad ?? true) goToIndex(control, dateList.length - 1);
      };
      if (justCreated) {
        // Give the dock's just-installed, layout-reserving wrapper a couple
        // of frames to settle before its very first setDates/expand/goTo --
        // see expandDock's comment for why a same-tick call here is the
        // "first attempt doesn't open" race.
        requestAnimationFrame(() => requestAnimationFrame(apply));
      } else {
        apply();
      }
    },
    setEnabled(enabled) {
      if (!enabled) mosaicSliderDock?.pause();
    },
    reset() {
      cancelPendingScrub();
      dates = [];
      dateList = [];
      mosaicSliderDock?.pause();
    },
    clear() {
      cancelPendingScrub();
      dates = [];
      dateList = [];
      mosaicSliderDock?.pause();
      mosaicSliderDock?.collapse();
    },
    stop() {
      mosaicSliderDock?.pause();
    },
    // Per-date "failed to load" dots aren't reproduced on the dock's own
    // continuous axis (it has no per-tick styling hook); the status line
    // above the location list still reports a load failure in words.
    refresh() {},
    getDates() { return dates; },
    goToId(id) {
      const index = dates.findIndex((entry) => entry.mosaic_id === id);
      if (index < 0) return;
      const { control, justCreated } = ensureDock();
      if (justCreated) {
        requestAnimationFrame(() => requestAnimationFrame(() => goToIndex(control, index)));
      } else {
        goToIndex(control, index);
      }
    },
  };
}

// -----------------------------------------------------------------------------
// Main Panel Builder
// -----------------------------------------------------------------------------

function buildPanel(container: HTMLElement): () => void {
  container.innerHTML = "";
  const root = el("div", undefined, cls.panel);

  const status = el("div", labels.chooseLocation, cls.status);

  const locationSection = el("div", undefined, cls.section);
  const locationHeader = el("div", undefined, cls.row + " justify-between items-center mb-1");
  const locationCaption = el("span", labels.locationLabel, cls.label + " font-semibold uppercase tracking-wider");
  locationHeader.append(locationCaption);

  const searchWrapper = el("div", undefined, "relative");
  const searchIcon = createIcon("search", "absolute left-2.5 top-1/2 -translate-y-1/2 w-4 h-4 text-muted-foreground pointer-events-none");
  const searchInput = el("input", undefined, `${cls.input} pl-13`);
  searchInput.type = "text";
  searchInput.placeholder = labels.searchPlaceholder;
  searchWrapper.append(searchIcon, searchInput);

  const locationList = el("div", undefined, cls.list);
  locationSection.append(locationHeader, searchWrapper, locationList);

  // The scrubber itself is the on-map dock (see buildTimelineControl) — this
  // panel only ever holds the location picker.
  const mosaicControl = buildTimelineControl(appRef!, { onFrame: (index) => loadMosaicAt(index) });
  resetTimelineUi = () => {
    try { mosaicControl.clear(); } catch { /* the control is already gone */ }
  };

  root.append(status, locationSection);
  container.append(root);

  let allLocations: MosaicLocation[] = [];
  let activeLocationId: number | null = null;
  let didFitLocationBounds = false;
  let locationToken = 0;
  let loadToken = 0;

  // Resolved once `allLocations` is populated, so an external "show this
  // location's timeline" request can await it instead of racing the load.
  const locationsReadyState: { resolve: (() => void) | null } = { resolve: null };
  const locationsReady = new Promise<void>((resolve) => { locationsReadyState.resolve = resolve; });

  const setStatus = (message: string, error = false): void => {
    status.innerHTML = "";
    if (error) {
      status.className = "text-xs text-destructive leading-relaxed px-1 flex items-start gap-1.5 mt-1";
      status.append(createIcon("alert-circle", "w-4 h-4 text-destructive flex-shrink-0 mt-0.5"));
    } else {
      status.className = "text-xs text-muted-foreground leading-relaxed px-1 flex items-center gap-1.5 mt-1";
      status.append(createIcon("info", "w-4 h-4 text-muted-foreground flex-shrink-0"));
    }
    status.append(document.createTextNode(message));
  };

  const loadMosaicAt = (index: number): void => {
    const dates = mosaicControl.getDates();
    const entry = dates[index];
    const locationId = activeLocationId;
    if (!entry || locationId === null) return;
    void addMosaicLayer(locationId, entry.mosaic_id, entry.acquisition_date);
    prefetchUpcomingMosaics(dates, index);
  };

  const renderLocationRows = (filter: string): void => {
    const query = filter.trim().toLowerCase();
    const matches = query ? allLocations.filter((loc) => loc.location_name.toLowerCase().includes(query)) : allLocations;
    locationList.innerHTML = "";
    if (!matches.length) {
      const empty = el("div", labels.noMatchingLocations, "p-6 text-center text-xs text-muted-foreground flex flex-col items-center gap-2");
      empty.appendChild(createIcon("search", "w-5 h-5 opacity-50"));
      locationList.append(empty);
      return;
    }
    for (const loc of matches) {
      const row = el("div", undefined, cls.listRow + (loc.location_id === activeLocationId ? " " + cls.listRowActive : ""));
      const name = el("span", loc.location_name, "truncate");
      const countWrapper = el("div", undefined, "flex items-center gap-1");
      countWrapper.append(el("span", String(loc.mosaic_count), cls.count + " bg-muted px-1.5 py-0.5 rounded-full"));
      row.append(name, countWrapper);
      row.addEventListener("click", () => void selectLocation(loc));
      locationList.append(row);
    }
  };
  searchInput.addEventListener("input", () => renderLocationRows(searchInput.value));

  const flyToLocation = (loc: MosaicLocation): void => {
    // immediate: true -- a location row can only be clicked while this
    // panel is already open and rendered at its settled size, so there is
    // no panel-open/resize race to wait out here (see
    // flyToLocationCentered's own comment on `immediate`).
    flyToLocationCentered(appRef?.getMap?.(), loc.center_lon, loc.center_lat, { immediate: true });
  };

  const selectLocation = async (loc: MosaicLocation, options: { fly?: boolean } = {}): Promise<void> => {
    mosaicControl.stop();
    clearLocationLayers(loc.location_name);
    currentSelection = null; didFitLocationBounds = false;
    activeLocationId = loc.location_id;
    renderLocationRows(searchInput.value);
    if (options.fly !== false) flyToLocation(loc);

    const token = ++locationToken;
    // reset(), not clear(): this is a location switch, not a "no dates"
    // outcome -- the new location's own dates likely arrive a moment later
    // below. Calling clear() here collapsed the dock immediately and then
    // setDates() re-expanded it again as soon as the (often very fast,
    // sometimes cached) dates fetch resolved -- a collapse immediately
    // followed by an expand can overlap the dock's own collapse/expand CSS
    // transition and leave it visually stuck mid-animation, which is what
    // "switching to another place breaks the timeline" actually was.
    // reset() only pauses playback and drops the stale date list; the dock
    // itself stays exactly as it was until setDates() below explicitly
    // re-populates it (or the true "no dates for this location" branch
    // explicitly calls clear() to collapse it).
    mosaicControl.reset();
    setStatus(labels.loadingDates);

    let mosaicDates: MosaicDateEntry[] = [];
    try {
      const datesResult = await fetchMosaicJson<{ mosaics: MosaicDateEntry[] }>(`/mosaics/dates?location_id=${loc.location_id}`);
      if (locationToken === token) {
        // The mosaic DB goes back to 2016 for some locations, but the
        // timeline only ever shows MOSAIC_TIMELINE_MIN_YEAR (2020) onward --
        // ISO date strings sort/compare lexicographically, so a plain
        // string comparison against the year boundary is exact.
        mosaicDates = datesResult.mosaics.filter(
          (m) =>
            m.acquisition_date >= `${MOSAIC_TIMELINE_MIN_YEAR}-01-01` &&
            !failedMosaicIds.has(m.mosaic_id),
        );
      }
    } catch (error) {
      if (locationToken === token) setStatus(error instanceof Error ? error.message : labels.datesFailed, true);
    }

    if (locationToken !== token) return;

    if (mosaicDates.length) {
      mosaicControl.setDates(mosaicDates, { autoLoad: true });
    } else {
      mosaicControl.clear();
    }

    if (!mosaicDates.length) {
      setStatus(labels.noDatesForLocation);
    } else {
      setStatus(labels.added(loc.location_name));
    }
  };

  const addMosaicLayer = async (locationId: number, mosaicId: MosaicId, dateText: string): Promise<void> => {
    if (!appRef) { setStatus(labels.cogUnsupported, true); return; }
    const token = ++loadToken;
    const location = allLocations.find((loc) => loc.location_id === locationId);
    const locationName = location?.location_name ?? "Mosaic";
    const displayLabel = `${locationName} — ${dmy(dateText)}`;
    setStatus(labels.adding(displayLabel));

    try {
      let loadedBbox: MosaicBbox | null = null;
      const { layerId: newLayerId, created } = await acquireMosaicLayer(mosaicId, async () => {
        const bbox = await fetchMosaicJson<MosaicBbox>(`/mosaics/bbox/${mosaicId}`);
        loadedBbox = bbox;
        return addMosaicFrameLayer(displayLabel, mosaicId, bbox);
      });
      if (loadToken !== token) { releaseMosaicLayer(mosaicId); return; }

      pushActiveLayer(newLayerId, mosaicId, created, timelineVisible);
      currentSelection = { locationId, mosaicId };

      if (!created) {
        try {
          const layers = useAppStore.getState().layers;
          useAppStore.getState().moveLayer(newLayerId, Math.max(0, layers.length - 1));
        } catch { /* ignore */ }
      }

      setStatus(labels.added(displayLabel));
      if (failedMosaicIds.delete(mosaicId)) mosaicControl.refresh();

      void (loadedBbox
        ? Promise.resolve(loadedBbox)
        : fetchMosaicJson<MosaicBbox>(`/mosaics/bbox/${mosaicId}`)).then((bbox) => {
        if (currentSelection?.mosaicId !== mosaicId) return;
        const map = appRef?.getMap?.();
        updateMask(map, bbox);
        const current = useAppStore.getState().layers.find((l) => l.id === newLayerId);
        if (current) {
          useAppStore.getState().updateLayer(newLayerId, { metadata: { ...current.metadata, bounds: [bbox.west, bbox.south, bbox.east, bbox.north] } });
        }
        if (!didFitLocationBounds) {
          didFitLocationBounds = true;
          // Only recenter onto the mosaic's own bbox centroid when the
          // location's registered point doesn't actually fall inside that
          // bbox -- i.e. the pin's coordinates and the image's real footprint
          // disagree, so flyToLocationCentered's fly-to-registered-center
          // left the image off-screen or badly off-center. For an elongated
          // or irregular mosaic (a long road corridor like "Murgo Road" is
          // the reported case) whose registered point DOES sit inside its
          // own bbox, averaging (west+east)/2 / (south+north)/2 is the
          // bbox's geometric centroid, not necessarily anywhere near the
          // named place itself -- for a long thin extent that average can
          // land far down the corridor, nowhere near where the location is
          // actually understood to be, undoing the fly-to's already-correct,
          // already-centered framing on the declared point. Skipping the
          // recenter in that case leaves the camera exactly where it was
          // already centered.
          const withinBounds =
            !!location &&
            location.center_lon >= bbox.west &&
            location.center_lon <= bbox.east &&
            location.center_lat >= bbox.south &&
            location.center_lat <= bbox.north;
          if (!withinBounds) {
            const centerLon = (bbox.west + bbox.east) / 2;
            const centerLat = (bbox.south + bbox.north) / 2;
            map?.easeTo({ center: [centerLon, centerLat], zoom: MOSAIC_CAMERA_ZOOM, duration: 700 });
          }
        }
      }).catch(() => { /* ignore */ });
    } catch (error) {
      if (loadToken === token) currentSelection = null;
      setStatus(error instanceof Error ? error.message : labels.addFailed, true);
      failedMosaicIds.add(mosaicId);
      // A stale catalog response can outlive a server-side cleanup in an
      // already-open browser tab. Remove that frame from the scrubber so the
      // timeline does not keep retrying a known 404 on every redraw.
      const remaining = mosaicControl
        .getDates()
        .filter((entry) => entry.mosaic_id !== mosaicId);
      if (remaining.length) mosaicControl.setDates(remaining, { autoLoad: false });
      else mosaicControl.clear();
    }
  };

  void (async () => {
    setStatus(labels.loadingLocations);
    try {
      const statusResult = await fetchMosaicJson<MosaicStatus>("/mosaics/status");
      if (!statusResult.available) {
        setStatus(labels.unavailable, true);
        searchInput.disabled = true;
        return;
      }
      const result = await fetchMosaicJson<{ locations: MosaicLocation[] }>("/mosaics/locations");
      allLocations = [...result.locations].sort((a, b) => a.location_name.localeCompare(b.location_name));
      locationsReadyState.resolve?.();

      renderLocationRows("");
      const restore = currentSelection;
      const restoreLocation = restore ? allLocations.find((loc) => loc.location_id === restore.locationId) : undefined;
      if (restore && restoreLocation) {
        await selectLocation(restoreLocation);
        mosaicControl.goToId(restore.mosaicId);
      } else {
        setStatus(labels.chooseLocation);
      }
    } catch (error) {
      setStatus(error instanceof Error ? error.message : labels.unavailable, true);
    }
  })();

  const onLocationTimelineRequest = async (request: LocationTimelineRequest): Promise<void> => {
    await locationsReady;
    const queryNorm = normalizeLocationName(request.locationName);
    let target = allLocations.find((loc) => normalizeLocationName(loc.location_name) === queryNorm);
    // Exact match failed -- the requesting plugin's location name and this
    // panel's own `/mosaics/locations` list are two independent datasets, so
    // a naming difference (extra qualifier, abbreviation, ...) between them
    // is a real possibility, not just bad input. A substring match either
    // way still means "almost certainly the same place", and without this
    // fallback the request would silently do nothing at all.
    if (!target && queryNorm && allLocations.length > 0) {
      target = allLocations.find((loc) => {
        const locNorm = normalizeLocationName(loc.location_name);
        return locNorm.includes(queryNorm) || queryNorm.includes(locNorm);
      });
    }
    // Still nothing -- rather than leave the click looking like it did
    // nothing, fall back to the first location so the timeline opens on
    // *something*. Only reached when the name genuinely doesn't resemble any
    // known location.
    if (!target && allLocations.length > 0) {
      target = allLocations[0];
    }
    if (target) await selectLocation(target, { fly: request.fly });
  };
  locationTimelineHandler = onLocationTimelineRequest;

  // Replay a request that arrived before this handler existed (e.g. a
  // location pin click opening the panel from closed — see
  // `pendingLocationRequest`'s own comment) so it's never silently lost.
  if (pendingLocationRequest) {
    const replay = pendingLocationRequest;
    pendingLocationRequest = null;
    void onLocationTimelineRequest(replay);
  }

  return () => {
    mosaicControl.stop();
    resetTimelineUi = null;
    if (locationTimelineHandler === onLocationTimelineRequest) locationTimelineHandler = null;
  };
}

/** Set by the open panel: empties the on-map scrubber (dates, play head) and collapses its dock. */
let resetTimelineUi: (() => void) | null = null;

/**
 * Drop everything the Mosaic Timeline has on the map: its imagery layers (released through the shared cache), its mask and the scrubber at
 * the bottom of the map. Used by pages that must start from an empty map (the Trend page).
 */
export function clearMosaicTimeline(): void {
  clearActiveLayers();
  currentSelection = null;
  try { removeMask(appRef?.getMap?.()); } catch { /* no map yet */ }
  resetTimelineUi?.();
}

function mountPanel(container: HTMLElement): void {
  disposePanel?.();
  panelContainer = container;
  disposePanel = buildPanel(container);
}

// -----------------------------------------------------------------------------
// Location Pins — every location from the canonical GeoInt master database
// satellite.duckdb's own `locations` table, via `/mosaics/locations`, the
// exact same endpoint the panel's own row list uses), pinned on the map so a
// place can be picked directly instead of only via the panel's list. Same
// pin image, popup layout, and "touch to look, Open on Map to go" click model
// while keeping the data source in this database; "Open on Map"
// does (open this same panel via `showLocationTimeline`, which flies there
// and loads the latest mosaic automatically) are different.
// -----------------------------------------------------------------------------

/** True while the plugin is active: the pin layers are built asynchronously and must not appear after the plugin was switched off. */
let pinsWanted = false;
const PIN_SOURCE = "geoint-mosaic-timeline-locations";
const PIN_LAYER = "geoint-mosaic-timeline-locations-points";
const PIN_LABEL_LAYER = "geoint-mosaic-timeline-locations-labels";
const PIN_IMAGE_ID = "geoint-mosaic-timeline-pin";
const PIN_AMBER = "#fbbf24";

/** Set an element's whole inline style from a cssText string -- popups render
 * outside this panel's own Tailwind-classed DOM, so styling them the same
 * literal-CSS way (rather than `cls`'s
 * Tailwind classes) is the simplest way to keep the exact same look. */
function setStyle(node: HTMLElement, cssText: string): void {
  node.style.cssText = cssText;
}

function pinsGeoJson(locations: MosaicLocation[]) {
  return {
    type: "FeatureCollection" as const,
    features: locations.map((loc) => ({
      type: "Feature" as const,
      properties: { location_name: loc.location_name, center_lat: loc.center_lat, center_lon: loc.center_lon },
      geometry: { type: "Point" as const, coordinates: [loc.center_lon, loc.center_lat] },
    })),
  };
}

/** Load the bundled location-pin icon and
 * downscale it once onto a 2x canvas, so MapLibre bakes it into a sprite
 * image and the symbol layer renders it at `PIN_CSS_SIZE` CSS px
 * (icon-size 0.5) -- crisp on retina. Returns null if the image can't be
 * loaded, in which case callers fall back to plain circle pins. */
const PIN_CSS_SIZE = 26;

async function buildPinImage(): Promise<ImageData | null> {
  try {
    const img = new Image();
    img.src = new URL("./location-pin.png", import.meta.url).href;
    await img.decode();
    const canvas = document.createElement("canvas");
    canvas.width = PIN_CSS_SIZE * 2;
    canvas.height = PIN_CSS_SIZE * 2.5;
    const ctx = canvas.getContext("2d");
    if (!ctx) return null;
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
    return ctx.getImageData(0, 0, canvas.width, canvas.height);
  } catch {
    return null;
  }
}

/** Create the pin/label source+layers once; safe to call repeatedly (no-op
 * if already present, e.g. re-checked on every `style.load`). Loads the
 * bundled pin PNG first, then adds the symbol layer (or plain circles if the
 * PNG is unavailable). */
async function ensurePinLayers(map: MapLibreMap | null | undefined): Promise<void> {
  if (!map) return;
  if (map.getSource(PIN_SOURCE)) return;

  const pinImage = await buildPinImage();
  // The plugin may have been switched off while the pin image loaded (a workspace that hides it): add nothing then.
  if (!pinsWanted) return;
  if (map.getSource(PIN_SOURCE)) return;
  if (pinImage && !map.hasImage(PIN_IMAGE_ID)) {
    try {
      map.addImage(PIN_IMAGE_ID, pinImage);
    } catch {
      /* fall back to the red circle below */
    }
  }
  const useSymbolPins = map.hasImage(PIN_IMAGE_ID);

  if (map.getSource(PIN_SOURCE)) return;
  map.addSource(PIN_SOURCE, { type: "geojson", data: EMPTY_GEOJSON });
  if (!map.getLayer(PIN_LAYER)) {
    if (useSymbolPins) {
      map.addLayer({
        id: PIN_LAYER,
        type: "symbol",
        source: PIN_SOURCE,
        layout: {
          "icon-image": PIN_IMAGE_ID,
          "icon-size": 0.5,
          "icon-anchor": "bottom",
          "icon-allow-overlap": true,
          "icon-ignore-placement": true,
        },
      });
    } else {
      map.addLayer({
        id: PIN_LAYER,
        type: "circle",
        source: PIN_SOURCE,
        paint: {
          "circle-color": PIN_AMBER,
          "circle-radius": 6,
          "circle-stroke-color": "#7c2d12",
          "circle-stroke-width": 1.5,
        },
      });
    }
  }
  // The name label, always visible above its pin (not just on click) — the
  // initial screen should show every place as pinned with its name.
  // Anchored bottom and offset up so it clears the pin head.
  if (!map.getLayer(PIN_LABEL_LAYER)) {
    map.addLayer({
      id: PIN_LABEL_LAYER,
      type: "symbol",
      source: PIN_SOURCE,
      layout: {
        "text-field": ["get", "location_name"],
        "text-size": 11,
        "text-offset": [0, -1.7],
        "text-anchor": "bottom",
        "text-optional": true,
        "text-allow-overlap": false,
      },
      paint: {
        "text-color": PIN_AMBER,
        "text-halo-color": "#1c1917",
        "text-halo-width": 1.4,
      },
    });
  }
}

function removePinLayers(map: MapLibreMap | null | undefined): void {
  if (!map) return;
  for (const layer of [PIN_LAYER, PIN_LABEL_LAYER]) {
    if (map.getLayer(layer)) map.removeLayer(layer);
  }
  if (map.getSource(PIN_SOURCE)) map.removeSource(PIN_SOURCE);
  if (map.hasImage(PIN_IMAGE_ID)) map.removeImage(PIN_IMAGE_ID);
}

const PIN_STAT_CELL_STYLE =
  "background:rgba(148,163,184,.14);border:1px solid rgba(148,163,184,.18);border-radius:6px;padding:5px 7px;min-width:0;";
const PIN_STAT_LABEL_STYLE =
  "font-size:9px;color:#cbd5e1;text-transform:uppercase;letter-spacing:.05em;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;";
const PIN_STAT_VALUE_STYLE = "font-size:12px;font-weight:700;margin-top:1px;color:#f8fafc;";

function pinStatCell(key: string, value: string): HTMLElement {
  const cell = el("div");
  setStyle(cell, PIN_STAT_CELL_STYLE);
  const keyCell = el("div", key);
  setStyle(keyCell, PIN_STAT_LABEL_STYLE);
  const valueCell = el("div", value);
  setStyle(valueCell, PIN_STAT_VALUE_STYLE);
  cell.append(keyCell, valueCell);
  return cell;
}

/** GeoPulse-style popup card for a location pin -- exactly the old Golden
 * Samples popup layout (name, a lat/long stat row, a single "Open on Map"
 * action), with "Open on Map" opening this panel for the selected site. */
function buildPinPopupContent(loc: { location_name: string; center_lat: number; center_lon: number }): HTMLElement {
  const container = el("div");
  setStyle(
    container,
    "width:288px;max-width:288px;font-size:12px;box-sizing:border-box;" +
      "background:#0b1220;border:1px solid #334155;" +
      "border-radius:10px;padding:10px;color:#f8fafc;" +
      "box-shadow:0 10px 20px -6px rgb(0 0 0 / 0.4);",
  );

  const name = el("div", loc.location_name);
  setStyle(name, "font-weight:700;font-size:13px;line-height:1.35;margin-bottom:3px;color:#ffffff;overflow-wrap:anywhere;");
  container.append(name);

  const stats = el("div");
  setStyle(stats, "display:grid;grid-template-columns:1fr 1fr;gap:6px;margin-top:8px;");
  stats.append(pinStatCell("Lat", loc.center_lat.toFixed(4)));
  stats.append(pinStatCell("Long", loc.center_lon.toFixed(4)));
  container.append(stats);

  const footer = el("div");
  setStyle(footer, "display:flex;gap:6px;margin-top:10px;");
  const openBtn = el("button", "Open on Map") as HTMLButtonElement;
  setStyle(
    openBtn,
    "flex:1;font-size:11px;font-weight:700;padding:6px 8px;border-radius:6px;cursor:pointer;" +
      "background:" + PIN_AMBER + ";border:1px solid " + PIN_AMBER + ";color:#1c1917;",
  );
  openBtn.type = "button";
  openBtn.onclick = (e) => {
    e.stopPropagation();
    activePinPopup?.remove();
    activePinPopup = null;
    appRef?.openRightPanel?.(PANEL_ID);
    showLocationTimeline(loc.location_name, { fly: true });
  };
  footer.append(openBtn);
  container.append(footer);

  return container;
}

let allPinLocations: MosaicLocation[] = [];
let activePinPopup: Popup | null = null;
/** Stable handler references, so a re-wire after a basemap switch (which
 * wipes a MapLibre map's layers/listeners -- `map.setStyle()` is a fresh
 * style, not a patch) can `.off()` the old ones before `.on()`-ing fresh
 * ones instead of stacking duplicates. */
let handlePinClick: ((event: MapLayerMouseEvent) => void) | null = null;
let handlePinDblClick: ((event: MapLayerMouseEvent) => void) | null = null;
let handlePinMouseEnter: (() => void) | null = null;
let handlePinMouseLeave: (() => void) | null = null;

/** Touch a pin to just look (a popup with its stats and an "Open on Map"
 * button); double-click (or the button) is "go" -- flies there and opens
 * this panel on it. */
function wirePinClickHandlers(map: MapLibreMap): void {
  if (handlePinClick) map.off("click", PIN_LAYER, handlePinClick);
  if (handlePinDblClick) map.off("dblclick", PIN_LAYER, handlePinDblClick);
  if (handlePinMouseEnter) map.off("mouseenter", PIN_LAYER, handlePinMouseEnter);
  if (handlePinMouseLeave) map.off("mouseleave", PIN_LAYER, handlePinMouseLeave);

  handlePinClick = (event) => {
    const props = event.features?.[0]?.properties;
    if (!props || typeof props.location_name !== "string") return;
    activePinPopup?.remove();
    activePinPopup = new maplibregl.Popup({
      closeButton: true,
      maxWidth: "296px",
      className: "geoint-location-popup",
    })
      .setLngLat([props.center_lon, props.center_lat])
      .setDOMContent(
        buildPinPopupContent({
          location_name: props.location_name,
          center_lat: props.center_lat,
          center_lon: props.center_lon,
        }),
      )
      .addTo(map);
  };
  handlePinDblClick = (event) => {
    const name = event.features?.[0]?.properties?.location_name;
    if (typeof name !== "string") return;
    event.preventDefault(); // don't also zoom the map via the default dblclick-zoom
    activePinPopup?.remove();
    activePinPopup = null;
    appRef?.openRightPanel?.(PANEL_ID);
    showLocationTimeline(name, { fly: true });
  };
  handlePinMouseEnter = () => { map.getCanvas().style.cursor = "pointer"; };
  handlePinMouseLeave = () => { map.getCanvas().style.cursor = ""; };

  map.on("click", PIN_LAYER, handlePinClick);
  map.on("dblclick", PIN_LAYER, handlePinDblClick);
  map.on("mouseenter", PIN_LAYER, handlePinMouseEnter);
  map.on("mouseleave", PIN_LAYER, handlePinMouseLeave);
}

/** Re-adds the pin/label source+layers and re-binds their click/hover
 * handlers after a `style.load` (a basemap switch), restoring the cached
 * location list from memory rather than re-fetching it. */
async function refreshPinLayers(map: MapLibreMap): Promise<void> {
  await ensurePinLayers(map);
  wirePinClickHandlers(map);
  const source = map.getSource(PIN_SOURCE) as GeoJSONSource | undefined;
  source?.setData(pinsGeoJson(allPinLocations));
}

let handlePinStyleLoad: (() => void) | null = null;

/** Fetches every location and pins it on the map -- independent of whether
 * the panel itself is open, so the location pins remain available while the
 * user browses the map. */
function loadLocationPins(app: GeoIntAppAPI): void {
  pinsWanted = true;
  const map = app.getMap?.();
  if (map) {
    void ensurePinLayers(map).then(() => wirePinClickHandlers(map));
    handlePinStyleLoad = () => { void refreshPinLayers(map); };
    map.on("style.load", handlePinStyleLoad);
  }
  void (async () => {
    try {
      const result = await fetchMosaicJson<{ locations: MosaicLocation[] }>("/mosaics/locations");
      allPinLocations = result.locations;
      const source = app.getMap?.()?.getSource(PIN_SOURCE) as GeoJSONSource | undefined;
      source?.setData(pinsGeoJson(allPinLocations));
    } catch (error) {
      console.warn("[GeoInt] Could not load location pins.", error);
    }
  })();
}

function unloadLocationPins(app: GeoIntAppAPI): void {
  pinsWanted = false;
  const map = app.getMap?.();
  activePinPopup?.remove();
  activePinPopup = null;
  if (map && handlePinStyleLoad) map.off("style.load", handlePinStyleLoad);
  handlePinStyleLoad = null;
  allPinLocations = [];
  removePinLayers(map);
}

/**
 * Whether `name` matches one of the pinned locations (fuzzy — same
 * normalize-and-compare rule `onLocationTimelineRequest` uses), so another
 * plugin (the search box, `maplibre-components.ts`) can tell a "my
 * locations" search result apart from a generic geocoder hit without a
 * dependency on `geoint-web`'s own search-caching module — this file already
 * has the location list loaded for the pins.
 */
export function findPinnedLocationByName(name: string): MosaicLocation | undefined {
  const norm = normalizeLocationName(name);
  if (!norm) return undefined;
  return (
    allPinLocations.find((loc) => normalizeLocationName(loc.location_name) === norm) ??
    allPinLocations.find((loc) => {
      const locNorm = normalizeLocationName(loc.location_name);
      return locNorm.includes(norm) || norm.includes(locNorm);
    })
  );
}

let autoOpenOnActivate = true;

/** Controls whether the next `mosaicTimelinePlugin.activate()` opens the Mosaic Timeline right/left panel (disabled when returning to a saved Layers/review view). */
export function setMosaicAutoOpenOnActivate(open: boolean): void {
  autoOpenOnActivate = open;
}

export const mosaicTimelinePlugin: GeoIntPlugin = {
  id: MOSAIC_TIMELINE_PLUGIN_ID,
  name: "Mosaic Timeline",
  version: "0.1.0",
  activate(app) {
    appRef = app;
    unregisterPanel = app.registerRightPanel?.({
      id: PANEL_ID,
      title: () => labels.title,
      dock: "replace-layers",
      defaultWidth: 340,
      render(container) {
        mountPanel(container);
        return () => {
          disposePanel?.();
          disposePanel = null;
          if (panelContainer === container) panelContainer = null;
        };
      },
    }) ?? null;
    const shouldOpen = autoOpenOnActivate;
    autoOpenOnActivate = true;
    if (shouldOpen) app.openRightPanel?.(PANEL_ID);
    loadLocationPins(app);
    unwatchDirectLayerRemoval = watchForDirectLayerRemoval(app);
  },
  deactivate(app) {
    app.closeRightPanel?.(PANEL_ID);
    unregisterPanel?.();
    unregisterPanel = null;
    unloadLocationPins(app);
    unwatchDirectLayerRemoval?.();
    unwatchDirectLayerRemoval = null;
    removeMask(app.getMap?.());
    clearActiveLayers();
    if (mosaicSliderDock) {
      app.removeMapControl(mosaicSliderDock);
      mosaicSliderDock = null;
      stopThemeSync();
    }
    appRef = null;
  },
  getProjectState: () => (currentSelection ? { ...currentSelection } : undefined),
  applyProjectState: (_app: GeoIntAppAPI, state: unknown) => {
    if (state && typeof state === "object" && "locationId" in state && "mosaicId" in state && typeof (state as MosaicSelection).locationId === "number" && (typeof (state as MosaicSelection).mosaicId === "number" || typeof (state as MosaicSelection).mosaicId === "string")) {
      currentSelection = { ...(state as MosaicSelection) };
      if (panelContainer) mountPanel(panelContainer);
      return true;
    }
    currentSelection = null;
    return false;
  },
};

// -----------------------------------------------------------------------------
// Generic Time Slider (merged in from the former maplibre-time-slider.ts) --
// a second, independent plugin (its own id/activate/deactivate) sharing this
// file because both are built on the same maplibre-gl-time-slider dock.
// Unlike Mosaic Timeline's own control above (one purpose-built COG source,
// no manual add-source UI), this one drives arbitrary user-added sources
// (COG/XYZ/WMS/GeoJSON/mosaic) via its "Add data" form, plus three unrelated
// app features that depend on it: Zarr/temporal-vector layer time-binding
// (LayerPanel's "Bind to Time Slider"), KML <TimeSpan> overlay animation,
// and the Pixel Time Series / Pixel Identify tools (time-slider-pixel-*.ts,
// time-slider-symbology.ts). Kept as a fully separate control instance --
// unifying the two into one shared control would conflate two different
// activation models (explicit location browsing vs. auto-open on a temporal
// layer) that were never designed to coexist on one instance.
// -----------------------------------------------------------------------------

/**
 * Marker placed on every GeoInt store layer that mirrors a time-slider
 * source, used to reconcile and prune the plugin's layers without touching any
 * others (mirrors the Esri Wayback `sourceKind` convention).
 *
 * Exported as {@link TIME_SLIDER_SOURCE_KIND} so the Style panel can recognize
 * these layers and offer the symbology their dock source supports.
 */
const STORE_LAYER_SOURCE_KIND = "time-slider";

export { STORE_LAYER_SOURCE_KIND as TIME_SLIDER_SOURCE_KIND };

/**
 * Default configuration applied on first activation. No data sources are seeded:
 * the dock opens expanded (`collapsed: false`) with an empty timeline so the
 * user can add their own layers via the dock's "Add data" form.
 *
 * The starting range is this deployment's own data period — 2020-01-01
 * onward — rather than the dock's bundled Landsat example span (1984-2013,
 * unrelated to this project's imagery), which flooded the console with
 * out-of-range 404 tile errors once a real source was added against it.
 * `endDate` is deliberately omitted rather than set to today's date as a
 * fixed literal: per TimeSliderOptions.endDate, an omitted end defaults to
 * the current date but stays "open", so it re-resolves to the
 * *then*-current date on every load instead of freezing at whatever day
 * this ran.
 */
function buildDefaultOptions(): TimeSliderOptions {
  return {
    startDate: "2020-01-01",
    dateFormat: "DD-MM-YYYY",
    granularity: "year",
    granularities: ["year", "month", "day"],
    speed: 800,
    collapsible: true,
    collapsed: false,
    // Match the in-app light/dark toggle rather than the system
    // `prefers-color-scheme`, which the dock's default `auto` theme follows and
    // which may differ from the in-app theme. startThemeSync keeps it in sync.
    theme: resolveDocumentTheme(),
    sources: [],
  };
}

// Observes the document element's `class` so the dock theme tracks the in-app
// light/dark toggle. A single module-level observer suffices: only one dock
// (Mosaic Timeline's own, or the generic Time Slider's) is ever active at a
// time -- but each call below replaces any previous observer outright rather
// than a one-time "already started, do nothing" guard, so switching which
// dock is active correctly retargets it instead of leaving it silently
// pointed at a control that's already gone.
let themeObserver: MutationObserver | null = null;

/**
 * Forces the control's theme to the current in-app theme and keeps it in sync
 * with the light/dark toggle by observing the document element's `class`.
 *
 * @param control - The active time-slider control.
 */
function startThemeSync(control: TimeSliderControl): void {
  control.setTheme(resolveDocumentTheme());
  themeObserver?.disconnect();
  themeObserver = null;
  if (typeof MutationObserver === "undefined" || typeof document === "undefined") return;
  // The observer fires on any `class` mutation of <html>, so cache the last
  // applied theme and only call setTheme when the dark/light value flips.
  // Targets `control` itself (the closure param), NOT a module-level
  // control variable -- this used to hardcode `genericSliderControl`, which
  // silently no-op'd every subsequent light/dark toggle whenever it was
  // Mosaic Timeline's own dock (a different control) actually on screen: the
  // dock's theme got set once at creation and then never updated again.
  let lastTheme = resolveDocumentTheme();
  themeObserver = new MutationObserver(() => {
    const next = resolveDocumentTheme();
    if (next === lastTheme) return;
    lastTheme = next;
    control.setTheme(next);
  });
  themeObserver.observe(document.documentElement, {
    attributeFilter: ["class"],
  });
}

/**
 * Stops the document-theme observer started by {@link startThemeSync}.
 */
function stopThemeSync(): void {
  themeObserver?.disconnect();
  themeObserver = null;
}

let timeSliderPosition: GeoIntMapControlPosition = "bottom-left";
let genericSliderControl: TimeSliderControl | null = null;
// Last known config, kept so deactivating/reactivating (or restoring a saved
// project) rebuilds the timeline and its layers exactly.
let savedConfig: TimeSliderConfig | null = null;
// Detaches the active control's store-sync listeners; set by attachStoreSync,
// cleared when invoked. Bound to a specific control so handlers cannot leak.
let detachStoreSync: (() => void) | null = null;

/** Stable id of this plugin, exported so the UI can activate/query it. */
export const TIME_SLIDER_PLUGIN_ID = "maplibre-gl-time-slider";

/**
 * Returns the live {@link TimeSliderControl} instance while the plugin is
 * active, or null. Exposes the otherwise module-private singleton so features
 * such as the pixel time-series chart can read the configured raster sources and
 * the timeline range without going through the lossy serialized project state.
 *
 * @returns The active control, or null when the dock is not open.
 */
export function getActiveTimeSliderControl(): TimeSliderControl | null {
  return genericSliderControl;
}

export const maplibreTimeSliderPlugin: GeoIntPlugin = {
  id: "maplibre-gl-time-slider",
  name: "Time Slider",
  version: "1.0.3",
  // The dock's `collapsed` flag round-trips through getProjectState /
  // configToOptions, so the restored config decides whether it opens. Without
  // this the host's restore-time collapse sweep hid the dock entirely (its
  // collapsed style is `display: none`) even for a project saved expanded.
  restoresPanelCollapseState: true,
  activate: (app: GeoIntAppAPI) => {
    if (genericSliderControl) return;
    const control = savedConfig
      ? controlFromConfig(savedConfig)
      : new TimeSliderControl(buildDefaultOptions());
    genericSliderControl = control;
    attachStoreSync(control);

    const added = app.addMapControl(control, timeSliderPosition);
    if (!added) {
      detachStoreSync?.();
      genericSliderControl = null;
      return false;
    }
    // Layers (especially the async COG) only exist a tick after the control is
    // added, so reconcile the store once they have been created. Capture the
    // control locally so a later reassignment cannot redirect this callback.
    setTimeout(() => syncStoreLayers(control), 0);
  },
  deactivate: (app: GeoIntAppAPI) => {
    if (!genericSliderControl) return;
    savedConfig = genericSliderControl.getConfig();
    detachStoreSync?.();
    app.removeMapControl(genericSliderControl);
    genericSliderControl = null;
    removeAllTimeSliderStoreLayers();
  },
  getMapControlPosition: () => timeSliderPosition,
  setMapControlPosition: (app: GeoIntAppAPI, position: GeoIntMapControlPosition) => {
    timeSliderPosition = position;
    if (!genericSliderControl) return;
    // The library's onRemove destroys all adapters/layers and clears event
    // handlers, so capture the full config first and rebuild a fresh control
    // at the new position to preserve user-added layers.
    const config = genericSliderControl.getConfig();
    detachStoreSync?.();
    app.removeMapControl(genericSliderControl);
    const control = controlFromConfig(config);
    genericSliderControl = control;
    attachStoreSync(control);
    const added = app.addMapControl(control, timeSliderPosition);
    if (!added) {
      detachStoreSync?.();
      genericSliderControl = null;
      // Preserve the captured config so a later activate() restores the user's
      // layers, and drop the now-orphaned store layers (the previous control's
      // map layers were already removed above).
      savedConfig = config;
      removeAllTimeSliderStoreLayers();
      return false;
    }
    setTimeout(() => syncStoreLayers(control), 0);
  },
  getProjectState: () => {
    const config = genericSliderControl?.getConfig() ?? savedConfig;
    // getConfig() includes optional keys (e.g. dateFormat/beforeId) with
    // `undefined` values. The host drops plugin settings that are not strictly
    // JSON-compatible, and `undefined` fails that check, so round-trip through
    // JSON to strip those keys before persisting.
    return config ? (JSON.parse(JSON.stringify(config)) as TimeSliderConfig) : undefined;
  },
  applyProjectState: (app: GeoIntAppAPI, state: unknown) => {
    const nextConfig = normalizeConfig(state);
    if (!nextConfig) {
      // A reset/new project (or an invalid value) clears the cached config so
      // the next activation rebuilds the default empty timeline. If a control is
      // still live (e.g. an invalid settings entry arrives while the plugin
      // stays active across a project switch), tear it down and rebuild so the
      // previous project's timeline cannot linger on screen.
      savedConfig = null;
      if (genericSliderControl) {
        detachStoreSync?.();
        app.removeMapControl(genericSliderControl);
        genericSliderControl = null;
        removeAllTimeSliderStoreLayers();
        return maplibreTimeSliderPlugin.activate(app) !== false;
      }
      return false;
    }

    savedConfig = nextConfig;
    if (!genericSliderControl) return true;

    // setConfig replaces the sources in place without firing
    // sourceadd/sourceremove, so reconcile the store via the setTimeout below
    // once the new layers exist. Capture the control so a later reassignment
    // cannot redirect this callback.
    const control = genericSliderControl;
    control.setConfig(nextConfig);
    setTimeout(() => syncStoreLayers(control), 0);
    return true;
  },
};

/**
 * Builds constructor options from a serialized config so a fresh control
 * restores the full timeline state and all of its sources.
 *
 * Exported so the restore contract can be asserted directly: every path that
 * rebuilds the control (activate from a saved project, and moving the dock)
 * goes through here, and a field missing from it is silently dropped rather
 * than failing a type check, since `TimeSliderOptions` keys are all optional.
 *
 * @param config - A config produced by `TimeSliderControl.getConfig()`.
 * @returns Options for a new `TimeSliderControl`.
 */
export function controlFromConfig(config: TimeSliderConfig): TimeSliderControl {
  const control = new TimeSliderControl(configToOptions(config));
  // `TimeSliderOptions` cannot express every `TimeSliderConfig` field: datesUrl
  // — the URL an ordinal date list was loaded from, which the dock echoes back
  // in its Dates box — has no option equivalent. setConfig does carry it and is
  // safe on a control that has not been added to a map yet: without a map it
  // creates no adapters and stashes the sources for onAdd instead, and every
  // view/container touch it makes is null-guarded. Replay it only when there is
  // something to recover, so the ordinary restore stays a single pass.
  if (config.datesUrl) control.setConfig(config);
  return control;
}

export function configToOptions(config: TimeSliderConfig): TimeSliderOptions {
  return {
    startDate: config.startDate,
    endDate: config.endDate,
    // An ordinal timeline steps through this explicit list instead of the
    // start/end/interval range. Dropping it silently turned a restored project's
    // irregular date list back into a continuous range, so the slider stepped
    // over dates that have no data.
    dates: config.dates,
    interval: config.interval,
    granularity: config.granularity,
    granularities: config.granularities,
    initialDate: config.currentDate,
    speed: config.speed,
    loop: config.loop,
    autoPlay: config.autoPlay,
    theme: config.theme,
    dateFormat: "DD-MM-YYYY",
    collapsed: config.collapsed,
    beforeId: config.beforeId,
    // Copy each source so the rebuilt control cannot mutate the cached config.
    sources: config.sources.map((source) => ({ ...source })),
    collapsible: true,
  };
}

/**
 * Returns true when a source URL-bearing field is safe to hand to the library:
 * absent/empty, a non-string (e.g. inline GeoJSON data objects), or a plain
 * http(s) URL. Other schemes (javascript:/data:/file:) are rejected.
 *
 * @param value - A candidate `url`/`tiles`/`data`/`baseUrl` value.
 * @returns Whether the value is safe.
 */
function isSafeSourceUrl(value: unknown): boolean {
  if (typeof value !== "string" || value === "") return true;
  return /^https?:\/\//i.test(value);
}

/**
 * Minimal validation of a restored project value before treating it as a
 * `TimeSliderConfig` (it arrives untyped from the saved project file).
 *
 * @param state - The raw value from the saved project.
 * @returns The config when it looks valid, otherwise null.
 */
function normalizeConfig(state: unknown): TimeSliderConfig | null {
  if (!state || typeof state !== "object") return null;
  const candidate = state as Partial<TimeSliderConfig>;
  if (
    typeof candidate.startDate !== "string" ||
    // endDate is optional: an "open" range (defaulted to the current date) is
    // saved without it so reopening re-resolves the end to today. Reject only a
    // present, non-null value that is not a string (treat both an absent key and
    // an explicit null as the open-end sentinel).
    (candidate.endDate != null && typeof candidate.endDate !== "string") ||
    typeof candidate.granularity !== "string" ||
    (candidate.currentDate !== undefined && typeof candidate.currentDate !== "string") ||
    // An ordinal timeline's explicit date list. Optional (a continuous timeline
    // omits it), but when present it must be a list of date strings — it is fed
    // straight to the library as the steps the slider walks.
    (candidate.dates !== undefined &&
      (!Array.isArray(candidate.dates) ||
        (candidate.dates as unknown[]).some((date) => typeof date !== "string"))) ||
    // Display-only, but it is rendered into the dock's Dates box, so hold it to
    // the same http(s)-only rule as the source URLs.
    (candidate.datesUrl !== undefined &&
      (typeof candidate.datesUrl !== "string" || !isSafeSourceUrl(candidate.datesUrl))) ||
    !Array.isArray(candidate.sources) ||
    (candidate.sources as unknown[]).some((source) => {
      if (!source || typeof source !== "object") return true;
      const spec = source as {
        id?: unknown;
        url?: unknown;
        tiles?: unknown;
        data?: unknown;
        baseUrl?: unknown;
      };
      // Reject malformed ids and any URL-bearing field that is not a plain
      // http(s) URL. A crafted project file could otherwise smuggle a
      // javascript:/data:/file: URI that MapLibre would fetch, which matters
      // under the Tauri desktop target.
      return (
        typeof spec.id !== "string" ||
        !isSafeSourceUrl(spec.url) ||
        !isSafeSourceUrl(spec.tiles) ||
        !isSafeSourceUrl(spec.data) ||
        !isSafeSourceUrl(spec.baseUrl)
      );
    })
  ) {
    return null;
  }
  // Normalize an open end to `undefined` (never `null`) so the open-end sentinel
  // the library expects (`endDate?: string`) is honored even if a hand-edited
  // project carried `"endDate": null`, rather than leaking null past the cast.
  return { ...candidate, endDate: candidate.endDate ?? undefined } as TimeSliderConfig;
}

// Only sourceadd/sourceremove change the store's layer set. statechange also
// fires on every playback tick (goTo emits it), so subscribing it to a store
// reconcile would run at animation speed for no benefit; opacity and
// visibility are intentionally left to the Layers panel.
function attachStoreSync(control: TimeSliderControl): void {
  const onSourceAdd = () => syncStoreLayers(control);
  const onSourceRemove = () => syncStoreLayers(control);
  control.on("sourceadd", onSourceAdd);
  control.on("sourceremove", onSourceRemove);
  // Force the dock theme to follow the in-app light/dark toggle for as long as
  // this control is attached.
  startThemeSync(control);
  const detachBindingSync = attachBindingSync(control);
  const detachDisplaySync = attachDisplaySync(control);
  // Bind the detacher to this specific control and its own handler closures so
  // a second attach can never orphan the previous control's listeners.
  detachStoreSync = () => {
    control.off("sourceadd", onSourceAdd);
    control.off("sourceremove", onSourceRemove);
    detachBindingSync();
    detachDisplaySync();
    stopThemeSync();
    detachStoreSync = null;
  };
}

// ----- Opacity and visibility ------------------------------------------------
// The Layers panel and Style panel drive a mirrored layer the way they drive any
// other: they write `opacity`/`visible` to the store, and MapController pushes
// those onto the layer's `nativeLayerIds`. That only reaches a source the
// library renders as a real MapLibre layer — an XYZ/WMS source, or a COG on the
// `titiler` engine. A mosaic (and therefore a COG on the `gpu`/`wasm` engine,
// which the library renders through the same adapter) draws on a deck.gl overlay
// or through the WASM tiler's own source, so those writes land on a layer id
// that does not exist and the controls appear dead. Forwarding the store's
// values to the control instead reaches every source type, because each adapter
// implements `setOpacity`/`setVisible` against whatever it actually rendered.

/** Last opacity/visibility forwarded per source id, so an unrelated store write
 * (a rename, another layer's edit) does not re-push identical values. */
const lastDisplay = new Map<string, { opacity: number; visible: boolean }>();

/**
 * Forwards the store's opacity and visibility for mirrored dock layers to the
 * control, which routes them to the adapter that owns the rendering.
 *
 * @param control - The active control.
 * @returns A detacher that stops the subscription.
 */
function attachDisplaySync(control: TimeSliderControl): () => void {
  const apply = (): void => {
    const ids = new Set<string>();
    for (const layer of useAppStore.getState().layers) {
      if (layer.metadata.sourceKind !== STORE_LAYER_SOURCE_KIND) continue;
      ids.add(layer.id);
      const opacity = typeof layer.opacity === "number" ? layer.opacity : 1;
      const visible = layer.visible !== false;
      const previous = lastDisplay.get(layer.id);
      if (previous && previous.opacity === opacity && previous.visible === visible) continue;
      lastDisplay.set(layer.id, { opacity, visible });
      // Skip the first pass for a layer whose values already match the spec it
      // was mirrored from, so restoring a project does not re-push what the
      // control just rendered.
      if (!previous) continue;
      control.setSourceProperty(layer.id, { opacity, visible } as Partial<SourceSpec>);
    }
    for (const id of [...lastDisplay.keys()]) {
      if (!ids.has(id)) lastDisplay.delete(id);
    }
  };
  apply();
  return useAppStore.subscribe(apply);
}

// ----- Bound GeoInt layers ------------------------------------------------
// The Time Slider can drive vector layers added through GeoInt's own Add Data
// menu: a "Bind to Time Slider" action stores a `timeBinding` on the layer's
// metadata, and while the dock is active the timeline's current date is turned
// into a MapLibre filter written to the layer's transient `timeFilter`. The
// layer's styling and opacity stay under the Layers panel's control; only the
// visible feature set narrows. See `time-slider-binding.ts`.

// Last range pushed to the control, so an unrelated store change does not
// re-snap the marker by calling setRange again with identical bounds.
let lastBoundRangeKey: string | null = null;
// The control's range from just before the first binding overrode it, restored
// when the last binding is removed so any pre-existing temporal sources keep
// their own range across a bind/unbind cycle.
let preBindingRange: {
  start: string;
  // undefined when the captured range had an "open" end (auto, defaulting to
  // today); restored as-is so setRange re-opens it instead of pinning the saved
  // value (setRange treats a null/undefined end as open).
  end: string | undefined;
  granularity: TimeBinding["granularity"];
  granularities: TimeGranularity[];
} | null = null;
// Guards our own timeFilter writes from re-entering the store subscription.
let applyingBoundFilters = false;
// JSON of the last time filter pushed to each bound layer, so a playback tick
// that lands in the same window does not re-serialize the stored filter and
// re-write the store. Cleared when a layer is unbound or the dock detaches.
const appliedFilterKeys = new Map<string, string>();

// Guards the store writes made by overlay-frame visibility toggling (mirrors
// `applyingBoundFilters`) so they do not re-trigger the store subscription.
let applyingOverlayVisibility = false;

interface BoundLayer {
  id: string;
  binding: TimeBinding;
}

/**
 * A layer whose time is an internal dimension (a Zarr data cube's `time` axis,
 * or a plugin's own custom layer), driven through the temporal-adapter registry
 * instead of a MapLibre filter or a source swap. See `temporal-layers.ts`.
 */
interface SelectorLayer {
  id: string;
  binding: SelectorTimeBinding;
  adapter: TemporalLayerAdapter;
}

/** A KML `<TimeSpan>`/`<TimeStamp>` overlay frame's epoch-ms window. */
interface TimeOverlayFrame {
  id: string;
  begin: number;
  end: number | null;
}

/** Collect the image-overlay frames tagged with a `<TimeSpan>`/`<TimeStamp>`. */
function getTimeOverlayFrames(): TimeOverlayFrame[] {
  const frames: TimeOverlayFrame[] = [];
  for (const layer of useAppStore.getState().layers) {
    const span = layer.metadata?.timeSpan as
      | { begin: number | null; end: number | null }
      | undefined;
    if (span && typeof span.begin === "number") {
      frames.push({
        id: layer.id,
        begin: span.begin,
        end: typeof span.end === "number" ? span.end : null,
      });
    }
  }
  return frames;
}

/**
 * Show only the overlay frame whose `[begin, end)` window contains the control's
 * current date; hide the rest. Writes are guarded and diffed so scrubbing does
 * not churn the store. A frame with an open end (the last in a sequence) stays
 * visible for any date at or after its start.
 */
function applyTimeOverlayVisibility(control: TimeSliderControl, frames: TimeOverlayFrame[]): void {
  if (frames.length === 0) return;
  const now = new Date(control.getConfig().currentDate).getTime();
  const store = useAppStore.getState();
  applyingOverlayVisibility = true;
  try {
    for (const frame of frames) {
      const visible = now >= frame.begin && (frame.end === null || now < frame.end);
      const layer = store.layers.find((item) => item.id === frame.id);
      // Compare against the layer's live visibility (not a cache) so the slider
      // both avoids redundant writes and re-asserts the date-driven frame after
      // a manual toggle from the Layers panel.
      if (layer && layer.visible !== visible) {
        store.setLayerVisibility(frame.id, visible);
      }
    }
  } finally {
    applyingOverlayVisibility = false;
  }
}

/**
 * Collect the store layers that carry a {@link TimeBinding} on their metadata.
 */
function getBoundLayers(): BoundLayer[] {
  const bound: BoundLayer[] = [];
  for (const layer of useAppStore.getState().layers) {
    const binding = layer.metadata?.timeBinding as TimeBinding | undefined;
    if (binding && typeof binding.property === "string") {
      bound.push({ id: layer.id, binding });
    }
  }
  return bound;
}

/**
 * Collect the store layers bound to their own internal time dimension **and**
 * currently backed by a live adapter. A binding whose adapter is not registered
 * (yet) is skipped rather than dropped: the registry subscription in
 * {@link attachBindingSync} reconciles again the moment one appears, which is
 * what lets a restored project's cube start tracking the timeline as soon as
 * its renderer finishes loading.
 */
function getSelectorLayers(): SelectorLayer[] {
  const selectors: SelectorLayer[] = [];
  for (const layer of useAppStore.getState().layers) {
    const binding = layer.metadata?.timeBinding;
    if (!isSelectorTimeBinding(binding)) continue;
    const adapter = getTemporalLayerAdapter(layer.id);
    if (!adapter) continue;
    selectors.push({ id: layer.id, binding, adapter });
  }
  return selectors;
}

/**
 * Recompute and write each bound layer's time filter for the control's current
 * date. Writes are diffed so a no-op date tick does not churn the store, and a
 * re-entrancy guard keeps these writes from retriggering the store sync.
 */
function applyBoundFilters(control: TimeSliderControl, bound: BoundLayer[]): void {
  if (bound.length === 0) return;
  const date = new Date(control.getConfig().currentDate);
  const store = useAppStore.getState();
  applyingBoundFilters = true;
  try {
    for (const { id, binding } of bound) {
      const layer = store.layers.find((item) => item.id === id);
      if (!layer) continue;
      const filter = buildTimeFilter(binding, date);
      const key = JSON.stringify(filter);
      // Compare against the last filter we applied (one serialization) rather
      // than re-serializing the stored filter on every tick.
      if (appliedFilterKeys.get(id) !== key) {
        store.updateLayer(id, { timeFilter: filter });
        appliedFilterKeys.set(id, key);
      }
    }
  } finally {
    applyingBoundFilters = false;
  }
}

// Last time index *requested* per selector-bound layer, so a tick that lands on
// the slice already showing costs nothing. Cleared when a layer is unbound or
// the dock detaches.
const appliedTimeIndices = new Map<string, number>();
// The in-flight (or just-finished) apply for each layer. New applies chain onto
// it so a layer's slices are handed to its adapter strictly in request order:
// a `setSelector` fetches chunks, and two overlapping calls could otherwise
// resolve out of order and leave the renderer on the older slice while the memo
// above records the newer index, stranding the cube behind the handle.
const selectorApplyChains = new Map<string, Promise<void>>();
// Pending throttled apply, so scrubbing (or playback) issues at most one chunk
// fetch per interval per layer instead of one per tick.
let selectorApplyTimer: ReturnType<typeof setTimeout> | null = null;
const SELECTOR_APPLY_INTERVAL_MS = 150;

/**
 * Step every selector-bound layer to the slice nearest the timeline's current
 * date, throttled: a Zarr `setSelector` fetches chunks, so dragging the handle
 * must not queue one request per intermediate date. The trailing edge always
 * runs, so the layer settles on wherever the handle was released.
 *
 * The layer set is re-read inside the timer rather than captured, so a binding
 * added or removed while an apply is pending is honored.
 *
 * @param control - The active control.
 */
function scheduleSelectorTimes(control: TimeSliderControl): void {
  if (selectorApplyTimer !== null) return;
  selectorApplyTimer = setTimeout(() => {
    selectorApplyTimer = null;
    applySelectorTimes(control);
  }, SELECTOR_APPLY_INTERVAL_MS);
}

function applySelectorTimes(control: TimeSliderControl): void {
  const selectors = getSelectorLayers();
  if (selectors.length === 0) return;
  const targetMs = new Date(control.getConfig().currentDate).getTime();
  if (!Number.isFinite(targetMs)) return;
  for (const { id, adapter } of selectors) {
    const axis = toEpochMsAxis(adapter.getTimeValues());
    if (!axis) continue;
    const index = nearestTimeIndex(axis, targetMs);
    if (index < 0 || appliedTimeIndices.get(id) === index) continue;
    appliedTimeIndices.set(id, index);
    // The adapter is handed the slice's own date, not the timeline's, so a
    // daily cube under a month-stepping slider lands on a real time value.
    // Chained per layer so the last requested index is also the last applied;
    // failures are the layer's own (a chunk fetch that 404s) and must not stop
    // the other layers, or this layer's later slices, from being applied.
    const date = new Date(axis[index]);
    const previous = selectorApplyChains.get(id) ?? Promise.resolve();
    const chained = previous.then(
      () => applySelectorTime(id, adapter, date, index),
      () => applySelectorTime(id, adapter, date, index),
    );
    selectorApplyChains.set(id, chained);
    // Drop the chain once it drains, so a quiet layer holds no reference to a
    // settled promise (and a removed layer leaves nothing behind).
    void chained.then(() => {
      if (selectorApplyChains.get(id) === chained) selectorApplyChains.delete(id);
    });
  }
}

/**
 * Hand one slice to a layer's adapter, swallowing its failure so the chain
 * survives. A failed apply drops the memo (unless a newer index has since been
 * requested) so the next tick retries rather than assuming the slice landed.
 */
async function applySelectorTime(
  id: string,
  adapter: TemporalLayerAdapter,
  date: Date,
  index: number,
): Promise<void> {
  try {
    await adapter.setTime(date);
  } catch {
    if (appliedTimeIndices.get(id) === index) appliedTimeIndices.delete(id);
  }
}

/**
 * Drop the transient time filter from layers that are no longer bound (or from
 * every layer, when the dock is torn down) so they show their full feature set
 * again.
 */
function clearBoundFilters(ids: string[]): void {
  if (ids.length === 0) return;
  const store = useAppStore.getState();
  applyingBoundFilters = true;
  try {
    for (const id of ids) {
      appliedFilterKeys.delete(id);
      const layer = store.layers.find((item) => item.id === id);
      if (layer && layer.timeFilter !== undefined) {
        store.updateLayer(id, { timeFilter: undefined });
      }
    }
  } finally {
    applyingBoundFilters = false;
  }
}

/**
 * Reconcile the timeline range with the union of every bound layer's extent and
 * refresh their filters. Called on activation and whenever the set of bound
 * layers (or their bindings) changes.
 */
function reconcileBoundLayers(control: TimeSliderControl): void {
  const selectors = getSelectorLayers();
  const bound = getBoundLayers();
  const frames = getTimeOverlayFrames();
  if (bound.length > 0 || selectors.length > 0 || frames.length > 0) {
    let min = Number.POSITIVE_INFINITY;
    let max = Number.NEGATIVE_INFINITY;
    let granularity: TimeGranularity =
      bound[0]?.binding.granularity ?? selectors[0]?.binding.granularity ?? "day";
    let widestSpan = -1;
    // A vector filter binding and a data cube's selector binding describe the
    // same thing here — an extent plus a suggested stepping unit — so they feed
    // the shared track through one pass.
    for (const { binding } of [...bound, ...selectors]) {
      if (binding.min < min) min = binding.min;
      if (binding.max > max) max = binding.max;
      const span = binding.max - binding.min;
      // The widest dataset sets the stepping granularity for the shared track.
      if (span > widestSpan) {
        widestSpan = span;
        granularity = binding.granularity;
      }
    }
    // Fold in the time-overlay frames' extents so the track covers them too.
    for (const frame of frames) {
      if (frame.begin < min) min = frame.begin;
      const frameMax = frame.end ?? frame.begin;
      if (frameMax > max) max = frameMax;
    }
    // With no data binding to set the stepping unit, derive one from the total
    // overlay span (reusing the vector path's bucketing so the two stay
    // consistent) so scrubbing steps through the frames at a sensible rate.
    if (
      bound.length === 0 &&
      selectors.length === 0 &&
      Number.isFinite(min) &&
      Number.isFinite(max)
    ) {
      granularity = pickGranularity(max - min);
    }
    const orderedDisplayUnits = resolveSelectorDisplayUnits(
      selectors.map(({ binding }) => binding),
      granularity,
    );
    const rangeKey = `${min}|${max}|${granularity}|${orderedDisplayUnits?.join(",") ?? ""}`;
    if (rangeKey !== lastBoundRangeKey) {
      // Capture the range the control had before any binding overrode it, so it
      // can be restored when every binding is later removed.
      if (lastBoundRangeKey === null) {
        const config = control.getConfig();
        preBindingRange = {
          start: config.startDate,
          end: config.endDate,
          granularity: config.granularity,
          granularities: [...(config.granularities ?? TIME_GRANULARITIES)],
        };
      }
      lastBoundRangeKey = rangeKey;
      control.setRange(new Date(min), new Date(max), undefined, granularity);
      control.setGranularities(
        orderedDisplayUnits
          ? orderedDisplayUnits
          : (preBindingRange?.granularities ??
              control.getConfig().granularities ?? [...TIME_GRANULARITIES]),
      );
    }
  } else {
    // The last binding/frame was removed: restore the pre-binding range so any
    // other temporal sources are not stranded at the bound layer's range.
    if (lastBoundRangeKey !== null && preBindingRange) {
      control.setRange(
        preBindingRange.start,
        preBindingRange.end,
        undefined,
        preBindingRange.granularity,
      );
      control.setGranularities(preBindingRange.granularities);
    }
    preBindingRange = null;
    lastBoundRangeKey = null;
  }
  // Drop the memo for any layer that is no longer selector-bound, so re-binding
  // it re-applies the current date instead of assuming the last index still holds.
  const selectorIds = new Set(selectors.map((entry) => entry.id));
  for (const id of [...appliedTimeIndices.keys()]) {
    if (!selectorIds.has(id)) appliedTimeIndices.delete(id);
  }
  scheduleSelectorTimes(control);
  applyBoundFilters(control, bound);
  applyTimeOverlayVisibility(control, frames);
}

/** Exercise binding reconciliation with a stub control in unit tests. */
export function __reconcileBoundLayersForTests(control: TimeSliderControl): void {
  reconcileBoundLayers(control);
}

/**
 * Wire the control's date changes and the GeoInt store together so bound
 * layers track the timeline. Returns a detacher that also clears every applied
 * time filter, so deactivating the dock restores full feature visibility.
 *
 * @param control - The active time-slider control.
 * @returns A teardown function.
 */
function attachBindingSync(control: TimeSliderControl): () => void {
  lastBoundRangeKey = null;
  preBindingRange = null;
  appliedTimeIndices.clear();
  selectorApplyChains.clear();
  appliedFilterKeys.clear();
  // `statechange` fires on every date change (scrub and each playback tick) plus
  // range/granularity changes, which is exactly when bound filters, data cubes,
  // and overlay frames must update.
  const onStateChange = () => {
    scheduleSelectorTimes(control);
    applyBoundFilters(control, getBoundLayers());
    applyTimeOverlayVisibility(control, getTimeOverlayFrames());
  };
  control.on("statechange", onStateChange);
  // An adapter can register after its binding is restored (a cube's renderer
  // loads asynchronously), and that never touches the store, so the registry is
  // watched separately from it.
  const unsubscribeTemporal = subscribeTemporalLayers(() => reconcileBoundLayers(control));

  // Track the bound layers AND time-overlay frames so a store change only
  // re-snaps the range when one of them was added, removed, or edited (not on
  // every opacity drag). Ignore the store writes this sync makes itself.
  let boundSignature = temporalSignature();
  let boundIds = getBoundLayers().map((entry) => entry.id);
  const unsubscribe = useAppStore.subscribe(() => {
    if (applyingBoundFilters || applyingOverlayVisibility) return;
    const nextSignature = temporalSignature();
    if (nextSignature === boundSignature) return;
    const nextIds = getBoundLayers().map((entry) => entry.id);
    const removed = boundIds.filter((id) => !nextIds.includes(id));
    boundSignature = nextSignature;
    boundIds = nextIds;
    if (removed.length > 0) clearBoundFilters(removed);
    reconcileBoundLayers(control);
  });

  // Apply once now so a binding/frame set made before activation takes effect
  // immediately.
  reconcileBoundLayers(control);

  return () => {
    control.off("statechange", onStateChange);
    unsubscribeTemporal();
    if (selectorApplyTimer !== null) {
      clearTimeout(selectorApplyTimer);
      selectorApplyTimer = null;
    }
    unsubscribe();
    clearBoundFilters(getBoundLayers().map((entry) => entry.id));
    // A cube stays on the slice it was last stepped to: unlike a filter, that is
    // a real view of the data rather than a timeline artifact. Only the memo is
    // dropped, so reactivating the dock re-applies whatever date it opens on.
    appliedTimeIndices.clear();
    selectorApplyChains.clear();
    appliedFilterKeys.clear();
    lastBoundRangeKey = null;
    preBindingRange = null;
  };
}

/**
 * A compact signature of the current bindings and time-overlay frames (ids +
 * configs/spans) used to detect temporal changes without reacting to unrelated
 * store updates.
 */
function temporalSignature(): string {
  return JSON.stringify({
    selectors: getSelectorLayers().map(({ id, binding }) => [id, binding]),
    bound: getBoundLayers().map(({ id, binding }) => [id, binding]),
    frames: getTimeOverlayFrames().map((frame) => [frame.id, frame.begin, frame.end]),
  });
}

/**
 * Read the binding stored on a layer's metadata, if any. Used by the Layers
 * panel to decide between the Bind and Unbind actions, and by
 * {@link isTimeSliderIdle}. Returns either kind: a vector-filter
 * {@link TimeBinding} or a data cube's {@link SelectorTimeBinding}.
 *
 * @param layer - A store layer.
 * @returns The binding, or `undefined` when the layer is not time-bound.
 */
export function getLayerTimeBinding(layer: {
  metadata?: Record<string, unknown>;
}): TimeBinding | SelectorTimeBinding | undefined {
  const binding = layer.metadata?.timeBinding;
  if (isSelectorTimeBinding(binding)) return binding;
  const filterBinding = binding as TimeBinding | undefined;
  return filterBinding && typeof filterBinding.property === "string" ? filterBinding : undefined;
}

/**
 * Whether the Time Slider has nothing left to drive. The Layers panel calls
 * this after removing a binding so the plugin switches itself off once the last
 * one is gone, rather than leaving the dock over a map it no longer affects.
 *
 * The slider drives three unrelated things, and all three have to be clear
 * before it is safe to switch off:
 *
 * - store layers carrying a binding, of either kind: a vector
 *   {@link TimeBinding} or a data cube's {@link SelectorTimeBinding};
 * - the dock's own sources (COG stacks, mosaics, tile templates added through
 *   its "Add data" form), which are mirrored into the store under
 *   {@link STORE_LAYER_SOURCE_KIND};
 * - KML `<TimeSpan>` / `<TimeStamp>` image overlays, which the slider animates
 *   by visibility rather than by filter.
 *
 * The last two matter because the dock is the only way to reach them: turning
 * the plugin off while either exists would take the user's own timeline data
 * with it.
 *
 * @returns True when no bindings, dock sources, or timespan overlays remain.
 */
export function isTimeSliderIdle(): boolean {
  for (const layer of useAppStore.getState().layers) {
    if (getLayerTimeBinding(layer)) return false;
    if (layer.metadata?.sourceKind === STORE_LAYER_SOURCE_KIND) return false;
    const span = layer.metadata?.timeSpan as { begin?: unknown } | undefined;
    if (span && typeof span.begin === "number") return false;
  }
  return true;
}

/**
 * Reconciles the GeoInt layer store with the control's current sources: each
 * source becomes (or updates) an external-native store layer, and store layers
 * whose source no longer exists are pruned. The maplibre layer id equals the
 * source id for every adapter type, so `nativeLayerIds` lets the Layers panel
 * and the on-map layer control drive the underlying layer.
 */
function syncStoreLayers(control: TimeSliderControl | null): void {
  if (!control) return;
  const activeIds = new Set<string>();
  for (const spec of control.getSources()) {
    if (!spec.id) continue;
    activeIds.add(spec.id);
    ensureSourceBounds(control, spec);
    addOrUpdateStoreLayer(createStoreLayer(spec));
  }

  const store = useAppStore.getState();
  const staleIds = store.layers
    .filter(
      (layer) => layer.metadata.sourceKind === STORE_LAYER_SOURCE_KIND && !activeIds.has(layer.id),
    )
    .map((layer) => layer.id);
  for (const id of staleIds) {
    store.removeLayer(id);
    forgetSourceBounds(id);
  }
}

// ----- Source extents --------------------------------------------------------
// The Layers panel's "Zoom to layer" fits `metadata.bounds`, and a dock source
// carries no extent of its own: the mirrored layer is external-native, so there
// is no MapLibre source with `bounds` to fall back on either, and the button did
// nothing. The dock resolves an extent for a COG when the layer is added
// (`spec.bounds`, from TiTiler); a mosaic's extent is only in its manifest, so
// it is fetched once per source, off the sync path.

/** Resolved WGS84 `[west, south, east, north]` extents, keyed by source id. */
const sourceBounds = new Map<string, [number, number, number, number]>();
/** Source ids whose lookup already ran, success or failure, so a source without
 * a recoverable extent is not re-fetched on every sync. */
const boundsAttempted = new Set<string>();
/** Bumped per source id whenever its cached extent is dropped. A manifest fetch
 * captures the generation it started under, so a lookup still in flight when the
 * source is removed cannot write its extent onto a *different* source that later
 * reuses the same id. */
const boundsGeneration = new Map<string, number>();

/** Narrows a value to a finite `[west, south, east, north]` extent. */
function normalizeBounds(value: unknown): [number, number, number, number] | null {
  return Array.isArray(value) && value.length === 4 && value.every((n) => Number.isFinite(n))
    ? (value as [number, number, number, number])
    : null;
}

/**
 * Makes a source's extent available to {@link createStoreLayer}, fetching it
 * when only the mosaic manifest knows it.
 *
 * Runs at most once per source id. The manifest fetch is deliberately not
 * awaited — sync is called from event handlers that must stay synchronous — so
 * it re-syncs on its own once the extent lands.
 *
 * @param control - The control the source belongs to.
 * @param spec - The dock source to resolve an extent for.
 */
function ensureSourceBounds(control: TimeSliderControl, spec: SourceSpec): void {
  const id = spec.id;
  if (!id || boundsAttempted.has(id)) return;
  boundsAttempted.add(id);

  const declared = normalizeBounds((spec as { bounds?: unknown }).bounds);
  if (declared) {
    sourceBounds.set(id, declared);
    return;
  }
  if (spec.type !== "mosaic") return;

  const generation = boundsGeneration.get(id) ?? 0;
  void (async () => {
    try {
      const url = await resolveUrl(spec.url, control.getCurrentDate());
      // Guard the fetch: an engine-rewritten COG also reports `type: "mosaic"`,
      // and parsing it as a manifest would download the whole GeoTIFF.
      if (!usesMosaicManifest(spec, url)) return;
      const { bounds } = await loadMosaic(url);
      const extent = normalizeBounds([bounds.west, bounds.south, bounds.east, bounds.north]);
      // The control may have been rebuilt or torn down while the manifest was
      // in flight; re-syncing a dead control would resurrect its store layers.
      // The source may also have been removed and a different one added under
      // the same id, in which case this extent belongs to neither.
      if (!extent || genericSliderControl !== control) return;
      if ((boundsGeneration.get(id) ?? 0) !== generation) return;
      sourceBounds.set(id, extent);
      syncStoreLayers(control);
    } catch {
      // No extent for this source: "Zoom to layer" stays inert, exactly as
      // before. A missing or unreachable manifest for the current date is the
      // expected failure here and is not worth surfacing.
    }
  })();
}

/** Drops a removed source's cached extent so a later source reusing the id
 * resolves its own, and invalidates any lookup still in flight for it. */
function forgetSourceBounds(id: string): void {
  sourceBounds.delete(id);
  boundsAttempted.delete(id);
  boundsGeneration.set(id, (boundsGeneration.get(id) ?? 0) + 1);
}

function addOrUpdateStoreLayer(layer: GeoIntLayer): void {
  const store = useAppStore.getState();
  const existingLayer = store.layers.find((item) => item.id === layer.id);
  if (!existingLayer) {
    store.addLayer(layer);
    return;
  }

  if (!shouldUpdateStoreLayer(existingLayer, layer)) return;

  // Only sync identity/source/metadata; visibility and opacity are left to the
  // user via the Layers panel so a dock-side state change cannot clobber them.
  store.updateLayer(layer.id, {
    metadata: layer.metadata,
    name: layer.name,
    source: layer.source,
  });
}

function shouldUpdateStoreLayer(existingLayer: GeoIntLayer, nextLayer: GeoIntLayer): boolean {
  return (
    existingLayer.name !== nextLayer.name ||
    JSON.stringify(existingLayer.metadata) !== JSON.stringify(nextLayer.metadata) ||
    JSON.stringify(existingLayer.source) !== JSON.stringify(nextLayer.source)
  );
}

/**
 * Mirrors one dock source into the store as an external-native layer.
 *
 * Exported so the metadata contract with the Layers panel can be asserted: the
 * `identifiable`/`pixelIdentify` pair is what decides whether the panel's
 * Identify icon is enabled and whether it reads pixels or queries features.
 *
 * @param spec - The dock source to mirror.
 * @returns The store layer representing it.
 */
export function createStoreLayer(spec: SourceSpec): GeoIntLayer {
  const sourceId = spec.id as string;
  const layerType = spec.type === "geojson" ? "geojson" : "raster";
  // COG and mosaic sources carry real source values, so Identify reads their
  // bands at the timeline's current date (see time-slider-pixel-identify) the
  // same way it reads a COG added through Add Raster Layer. XYZ/WMS sources are
  // pre-rendered picture tiles with nothing to recover, and a GeoJSON source is
  // mirrored as a vector layer that identifies through the normal map query.
  const pixelIdentify = spec.type === "cog" || spec.type === "mosaic";
  // Whether the client-side raster pipeline (deck.gl, or the WASM tiler's own
  // source) draws this layer rather than MapLibre. `mosaic` is exactly that set:
  // a real mosaic, plus a COG on the `gpu`/`wasm` engine, which the library
  // reports as a mosaic because it renders it through the same adapter.
  //
  // Carried on the layer rather than read back from the control so the Style
  // panel can react to it: a saved project restores its mirrored layers before
  // the plugin creates its control, and asking the control during that window
  // answers "no" and offers MapLibre paint sliders that cannot work.
  const clientRenderedRaster = spec.type === "mosaic";
  // The source's own extent, when one has been resolved (see
  // `ensureSourceBounds`). Read from the cache rather than taken as an argument
  // so every sync rebuilds the same layer, keeping `shouldUpdateStoreLayer`
  // stable instead of flip-flopping the metadata.
  const bounds =
    normalizeBounds((spec as { bounds?: unknown }).bounds) ?? sourceBounds.get(sourceId);
  return {
    id: sourceId,
    name: spec.name ?? sourceId,
    type: layerType,
    source: { type: layerType, sourceId },
    visible: spec.visible !== false,
    opacity: spec.opacity ?? 1,
    style: { ...DEFAULT_LAYER_STYLE },
    metadata: {
      externalNativeLayer: true,
      identifiable: pixelIdentify,
      ...(pixelIdentify ? { pixelIdentify: true } : {}),
      ...(clientRenderedRaster ? { clientRenderedRaster: true } : {}),
      // Feeds the Layers panel's "Zoom to layer", which has nothing else to fit
      // for an external-native layer.
      ...(bounds ? { bounds } : {}),
      nativeLayerIds: [sourceId],
      sourceId,
      sourceIds: [sourceId],
      sourceKind: STORE_LAYER_SOURCE_KIND,
    },
  };
}

function removeAllTimeSliderStoreLayers(): void {
  const store = useAppStore.getState();
  const ids = store.layers
    .filter((layer) => layer.metadata.sourceKind === STORE_LAYER_SOURCE_KIND)
    .map((layer) => layer.id);
  for (const id of ids) {
    store.removeLayer(id);
    forgetSourceBounds(id);
  }
}
