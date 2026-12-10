/**
 * Client for two sidecar features the AI Assistant's "Zoom to region" action
 * combines to show more than just camera movement:
 *
 * - The change-detection run's own output files (`/assistant/cd-outputs/...`,
 *   `backend/geoint_server/geoint_server/app/assistant_outputs.py`): the
 *   change-area GeoJSON, and the mask/overlay/heatmap PNGs with their world
 *   file, resolved by `file_id` since the RAG API's own `images` field is
 *   unreliable (see that module's docstring).
 * - The satellite mosaic database (`/mosaics/...`,
 *   `backend/geoint_server/geoint_server/app/mosaics.py`, the same one
 *   `packages/plugins/src/plugins/mosaic-timeline.ts` browses): resolving the
 *   RAG API's `location_name` + `pre_date`/`post_date` to the actual
 *   before/after mosaic imagery, since the change-detection run's own outputs
 *   are change visualizations, not the raw imagery itself.
 */

import type { FeatureCollection } from "geojson";

/**
 * Resolve the sidecar base URL the same way `@geoint/processing`'s
 * sidecar-client and `mosaic-timeline.ts` do. Duplicated rather than
 * imported: `@geoint/processing` doesn't export this helper publicly, and it
 * is small enough that adding a new export (or a cross-package dependency for
 * `mosaic-timeline.ts`'s copy) isn't worth it for one more caller.
 *
 * Note: like `mosaic-timeline.ts`'s copy, this does not attach the per-launch
 * `X-GeoInt-Token` Tauri desktop builds require — the Assistant's sidecar
 * calls are read-only GETs against endpoints that, like `/mosaics/*`, are not
 * currently gated behind that token in the Docker/web deployment (the
 * same-origin nginx proxy injects it server-side there; a future Tauri build
 * of this feature would need the token threaded through similarly).
 */
function resolveSidecarBaseUrl(): string {
  if (typeof window === "undefined" || !window.location) return "http://127.0.0.1:8765";
  const { protocol, hostname, origin } = window.location;
  const isTauri = protocol === "tauri:" || hostname === "tauri.localhost";
  if (isTauri) return "http://127.0.0.1:8765";
  return `${origin}/sidecar`;
}

async function fetchSidecarJson<T>(path: string): Promise<T> {
  const response = await fetch(`${resolveSidecarBaseUrl()}${path}`);
  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as { detail?: unknown } | null;
    throw new Error(typeof body?.detail === "string" ? body.detail : `HTTP ${response.status}`);
  }
  return (await response.json()) as T;
}

// --- Change-detection run outputs -------------------------------------------

/** Which output pieces exist for a change-detection run, keyed by kind —
 * mirrors `ALL_KINDS` in `assistant_outputs.py`. The past/present/cloud_*
 * kinds are always present in the real response (the manifest reports every
 * kind in `ALL_KINDS`) but marked optional here since no UI reads them yet —
 * see assistant_outputs.py's run-directory layout (images/, cloud/) for what
 * each backs. */
export interface CdOutputManifest {
  mask_png: boolean;
  overlay_png: boolean;
  heatmap_png: boolean;
  mask_pgw: boolean;
  mask_prj: boolean;
  geojson: boolean;
  cloud_geojson?: boolean;
  past_png?: boolean;
  past_pgw?: boolean;
  present_png?: boolean;
  present_pgw?: boolean;
  cloud_mask_before?: boolean;
  cloud_mask_after?: boolean;
  cloud_mask_union?: boolean;
  /** Snow, the second preprocess model (beside cloud): outlines and the three masks. Absent on a run made before snow detection existed. */
  snow_geojson?: boolean;
  snow_mask_before?: boolean;
  snow_mask_after?: boolean;
  snow_mask_union?: boolean;
}

/** Fetch which output files exist for a change-detection run. A run still in
 * progress, or one that never produced a GeoJSON, is a normal partial/empty
 * result — not an error. */
export function getCdOutputManifest(fileId: string): Promise<CdOutputManifest> {
  return fetchSidecarJson<CdOutputManifest>(
    `/assistant/cd-outputs/${encodeURIComponent(fileId)}`,
  );
}

/** Fetch one output file's raw bytes (the mask/overlay/heatmap PNGs, the
 * original past/present tiles, or a cloud-detector mask). */
export async function fetchCdOutputBytes(
  fileId: string,
  kind:
    | "mask_png"
    | "overlay_png"
    | "heatmap_png"
    | "past_png"
    | "present_png"
    | "cloud_mask_before"
    | "cloud_mask_after"
    | "cloud_mask_union"
    | "snow_mask_before"
    | "snow_mask_after"
    | "snow_mask_union",
): Promise<Uint8Array> {
  const response = await fetch(
    `${resolveSidecarBaseUrl()}/assistant/cd-outputs/${encodeURIComponent(fileId)}/${kind}`,
  );
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return new Uint8Array(await response.arrayBuffer());
}

/** Fetch one output file's text content (the world file / .prj). */
export async function fetchCdOutputText(
  fileId: string,
  kind: "mask_pgw" | "mask_prj" | "past_pgw" | "present_pgw",
): Promise<string> {
  const response = await fetch(
    `${resolveSidecarBaseUrl()}/assistant/cd-outputs/${encodeURIComponent(fileId)}/${kind}`,
  );
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.text();
}

/** Fetch the change-area GeoJSON, when the run produced one (see
 * {@link getCdOutputManifest}'s `geojson` field). */
export async function fetchCdOutputGeoJson(fileId: string): Promise<FeatureCollection> {
  const response = await fetch(
    `${resolveSidecarBaseUrl()}/assistant/cd-outputs/${encodeURIComponent(fileId)}/geojson`,
  );
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return (await response.json()) as FeatureCollection;
}

/** Fetch the native-resolution cloud polygons produced on the same common
 * grid as the change GeoJSON. */
export async function fetchCdOutputCloudGeoJson(fileId: string): Promise<FeatureCollection> {
  const response = await fetch(
    `${resolveSidecarBaseUrl()}/assistant/cd-outputs/${encodeURIComponent(fileId)}/cloud_geojson`,
  );
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return (await response.json()) as FeatureCollection;
}

/** Fetch the snow polygons of a run (``snow_side`` before/after), on the same common grid as the change and cloud GeoJSON. */
export async function fetchCdOutputSnowGeoJson(fileId: string): Promise<FeatureCollection> {
  const response = await fetch(
    `${resolveSidecarBaseUrl()}/assistant/cd-outputs/${encodeURIComponent(fileId)}/snow_geojson`,
  );
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return (await response.json()) as FeatureCollection;
}

/** Split a combined cloud OR snow GeoJSON (one file, both pictures) into its before and after halves, by ``<kind>_side`` (or the ``feature`` name). */
export function splitSideGeoJson(
  collection: FeatureCollection,
  kind: "cloud" | "snow",
): { before: FeatureCollection; after: FeatureCollection } {
  const before: FeatureCollection["features"] = [];
  const after: FeatureCollection["features"] = [];
  for (const feature of collection.features ?? []) {
    const properties = feature.properties as Record<string, unknown> | null | undefined;
    const explicitSide = typeof properties?.[`${kind}_side`] === "string" ? (properties?.[`${kind}_side`] as string) : "";
    const featureSide = typeof properties?.feature === "string" ? properties.feature : "";
    const side = explicitSide || featureSide.replace(new RegExp(`^${kind}_`), "");
    if (side === "before") before.push(feature);
    if (side === "after") after.push(feature);
  }
  return {
    before: { type: "FeatureCollection", features: before },
    after: { type: "FeatureCollection", features: after },
  };
}

/** Split the snow GeoJSON into the before / after layers (see {@link splitSideGeoJson}). */
export function splitSnowGeoJson(snow: FeatureCollection): { before: FeatureCollection; after: FeatureCollection } {
  return splitSideGeoJson(snow, "snow");
}

/** Split the common cloud GeoJSON into the two review layers used by the
 * before/after viewer.  The backend deliberately writes one file so both
 * masks share exactly the same WGS84 transform; the UI must still expose
 * separate cloud-before/cloud-after layers instead of collapsing them into a
 * single layer or silently dropping one side. */
export function splitCloudGeoJson(cloud: FeatureCollection): {
  before: FeatureCollection;
  after: FeatureCollection;
} {
  return splitSideGeoJson(cloud, "cloud");
}

/** URL for the "Download all" button: a zip of every available output for
 * this run (mask/overlay/heatmap PNGs, the mask world file + projection, the
 * change-area GeoJSON, and the full shapefile bundle). A plain URL rather
 * than a fetched blob so the browser drives the download natively and picks
 * up the filename from the response's `Content-Disposition` header.
 *
 * `locationName`/`preDate`/`postDate` (the same RAG API fields the panel
 * already uses to *display* before/after mosaic imagery -- see
 * `findMosaicLocationByName`/`findMosaicByDate` below) let the zip also
 * embed that actual satellite imagery under `imagery/`, named by the mosaic
 * database's own path -- not just the change-detection model's derived
 * mask/overlay/heatmap. Omit them (or leave any one unset) to get the
 * change-detection outputs only, as before. */
export function cdOutputZipUrl(
  fileId: string,
  imagery?: { locationName: string | null; preDate: string | null; postDate: string | null },
): string {
  const base = `${resolveSidecarBaseUrl()}/assistant/cd-outputs/${encodeURIComponent(fileId)}/zip`;
  if (!imagery?.locationName || !imagery.preDate || !imagery.postDate) return base;
  const params = new URLSearchParams({
    location_name: imagery.locationName,
    pre_date: imagery.preDate,
    post_date: imagery.postDate,
  });
  return `${base}?${params.toString()}`;
}

// --- Satellite mosaic lookups (before/after imagery) ------------------------

export interface MosaicLocation {
  location_id: number;
  location_name: string;
  center_lat: number;
  center_lon: number;
  radius_m: number;
  mosaic_count: number;
}

export interface MosaicDateEntry {
  /** Live Fortress IDs are 64-bit BIGINTs and arrive as exact strings. */
  mosaic_id: number | string;
  mosaic_no: number;
  acquisition_date: string;
}

export interface MosaicBbox {
  west: number;
  south: number;
  east: number;
  north: number;
  /** Exact outer image corners in MapLibre order: TL, TR, BR, BL. */
  corners?: [number, number][];
}

export type MosaicCoordinates = [
  [number, number],
  [number, number],
  [number, number],
  [number, number],
];

/** Normalize a location name for fuzzy matching: lowercase, and collapse any
 * run of non-alphanumeric characters to nothing — the RAG API's Postgres
 * copy and this DuckDB copy of the same underlying location table have been
 * observed to agree exactly, but this tolerates a stray casing/spacing/
 * underscore difference rather than failing a real match over it. */
function normalizeLocationName(name: string): string {
  return name.toLowerCase().replace(/[^a-z0-9]/g, "");
}

/**
 * Find the mosaic database's location matching the RAG API's resolved
 * `location_name` — exact (case-insensitive) match first, falling back to a
 * normalized comparison. Returns null (not an error) when nothing matches:
 * the two location tables are independently maintained copies of the same
 * data, so a location present in one and not the other is possible.
 */
export async function findMosaicLocationByName(name: string): Promise<MosaicLocation | null> {
  const { locations } = await fetchSidecarJson<{ locations: MosaicLocation[] }>(
    "/mosaics/locations",
  );
  const lowerName = name.toLowerCase();
  const exact = locations.find((location) => location.location_name.toLowerCase() === lowerName);
  if (exact) return exact;
  const normalized = normalizeLocationName(name);
  return (
    locations.find((location) => normalizeLocationName(location.location_name) === normalized) ??
    null
  );
}

/** Find the mosaic acquired on exactly `date` (`YYYY-MM-DD`) for a location,
 * or null when there isn't one. */
export async function findMosaicByDate(
  locationId: number,
  date: string,
): Promise<MosaicDateEntry | null> {
  const { mosaics } = await fetchSidecarJson<{ mosaics: MosaicDateEntry[] }>(
    `/mosaics/dates?location_id=${locationId}`,
  );
  return mosaics.find((entry) => entry.acquisition_date === date) ?? null;
}

/** URL of the catalogued mosaic preview. This is a single image source, not
 * a client-side COG/tile request, and is safe for exact 64-bit live IDs. */
export function mosaicImageUrl(mosaicId: number | string): string {
  return `${resolveSidecarBaseUrl()}/mosaics/image/${mosaicId}`;
}

/** How a mosaic can be shown as map tiles (``GET /mosaics/tiles/{id}/info``): ``tiles`` = the date's original tiles, ``cut`` = tiles saved from the stitched mosaic,
 *  ``none`` = not possible, show the whole picture instead. ``url`` is a versioned ``{z}/{x}/{y}`` template relative to the sidecar. */
export interface MosaicTileInfo {
  source: "tiles" | "cut" | "none";
  url?: string;
  minzoom?: number;
  maxzoom?: number;
  bounds?: [number, number, number, number];
}

export async function fetchMosaicTileInfo(mosaicId: number | string): Promise<MosaicTileInfo> {
  return fetchSidecarJson<MosaicTileInfo>(`/mosaics/tiles/${mosaicId}/info`);
}

/** The absolute tile template of a mosaic's tiles, from the ``url`` of {@link fetchMosaicTileInfo}. */
export function mosaicTileTemplate(info: MosaicTileInfo): string | null {
  return info.source !== "none" && info.url ? `${resolveSidecarBaseUrl()}${info.url}` : null;
}

export function mosaicImageCoordinates(bbox: MosaicBbox): MosaicCoordinates {
  if (bbox.corners?.length === 4 && bbox.corners.every((corner) => corner.length >= 2)) {
    return bbox.corners.map(([longitude, latitude]) => [longitude, latitude]) as MosaicCoordinates;
  }
  return [
    [bbox.west, bbox.north],
    [bbox.east, bbox.north],
    [bbox.east, bbox.south],
    [bbox.west, bbox.south],
  ];
}

/** A mosaic's footprint, for framing the before/after imagery. */
export function fetchMosaicBbox(mosaicId: number | string): Promise<MosaicBbox> {
  return fetchSidecarJson<MosaicBbox>(`/mosaics/bbox/${mosaicId}`);
}
