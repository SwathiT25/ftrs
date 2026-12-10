/** Night-light panel client: the catalog of nights, one place's light history, outages / surges, health and settings. Plain calls, no React. */
import { call } from "../lib/api";
import type { Feed, FeedRequest } from "../feeds/feeds";
import type { BorderCoverage, BorderScope, BordersOverview, LineCollection, StateInfo } from "../lib/borders";

export type NightState = "accepted" | "no_light";
export interface OrbitalPass { folder: string; pass_no: number; date: string; ist_time: string; satellite: string; available?: boolean }
export interface NightDay { date: string; state: NightState; registered_at: string | null; passes?: { satellite: string; registered_at: string | null; valid_cells: number; mean_radiance: number }[]; orbital_passes?: OrbitalPass[]; satellites: string[]; used_satellite: string | null; valid_cells: number; mean_radiance: number; has_display: boolean; has_cloud: boolean; has_quality: boolean }
export interface Bbox { date: string; bounds: { west: number; south: number; east: number; north: number }; coordinates: [[number, number], [number, number], [number, number], [number, number]] }
export interface Point {
  date: string; satellite: string; state?: NightState; observed_cells: number; total_cells: number; observed_percent: number; mean: number | null; median: number | null; p90: number | null; max: number | null; sum: number | null;
  low: number; average: number; high: number; change_percent: number | null;
}
export interface RegionRow { region_id: number; name: string; kind: "preset" | "drawn"; lat: number; lon: number; watched: boolean; geometry: GeoJSON.Polygon; created_by?: string | null; created_at?: string | null; latest: { date: string; mean: number | null; observed_percent: number } | null }
export interface NightStats { date: string; satellite: string; sampled_cells: number; sampling: string; accepted_cells: number; classes: Record<"low" | "average" | "high", { cells: number; share: number }>; mean: number | null; median: number | null; p90: number | null; max: number | null }
export interface EventRow { event_id: string; location_id: number; place: string; date: string; rule: "outage" | "surge"; mean: number | null; baseline: number | null; change_percent: number | null; observed_percent: number | null; alert_id: number | null }
export interface Check { name: string; ok: boolean; text: string }
export interface RunRow { run_id: string; date: string; version: string | null; status: string; places_checked: number; alerts_raised: number; quiet: boolean; error: string | null; started_at: string | null; finished_at: string | null }
export interface Health { verdict: "healthy" | "degraded" | "down"; checks: Check[]; nights: number; latest: string | null; age_days?: number | null; runs?: RunRow[] }
export type Settings = Record<string, number | boolean>;

const B = "/fortress/nightlight";
const qs = (params: Record<string, string | number | undefined>) => {
  const s = Object.entries(params).filter(([, v]) => v !== undefined && v !== "").map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`).join("&");
  return s ? `?${s}` : "";
};
export interface DisplayFilterParams {
  passFolder?: string;
  minRad?: number;
  maxRad?: number;
  gamma?: number;
  pctStretch?: boolean;
  medianFilter?: boolean;
  minNeighbors?: number;
  cloudMask?: boolean;
  moonFilter?: boolean;
  szaFilter?: boolean;
  vzaFilter?: boolean;
}

export const fetchDates = () => call<{ dates: NightDay[] }>(`${B}/dates`).then((r) => r.dates);
export const fetchBbox = (day: string, satellite?: string, passFolder?: string) =>
  call<Bbox>(`${B}/bbox/${day}${qs({ satellite, pass_folder: passFolder })}`);
export const imageUrl = (
  day: string,
  kind: "display" | "cloud" | "quality" = "display",
  satellite?: string,
  opts?: DisplayFilterParams,
) =>
  `${B}/image/${day}${qs({
    kind,
    satellite,
    pass_folder: opts?.passFolder,
    min_rad: opts?.minRad !== undefined && Math.abs(opts.minRad - 2.0) > 1e-4 ? opts.minRad : undefined,
    max_rad: opts?.maxRad !== undefined && Math.abs(opts.maxRad - 100.0) > 1e-4 ? opts.maxRad : undefined,
    gamma: opts?.gamma !== undefined && Math.abs(opts.gamma - 1.0) > 1e-4 ? opts.gamma : undefined,
    pct_stretch: opts?.pctStretch ? "true" : undefined,
    median_filter: opts?.medianFilter ? "true" : undefined,
    min_neighbors: opts?.minNeighbors && opts.minNeighbors > 1 ? opts.minNeighbors : undefined,
    cloud_mask: opts?.cloudMask ? "true" : undefined,
    moon_filter: opts?.moonFilter ? "true" : undefined,
    sza_filter: opts?.szaFilter ? "true" : undefined,
    vza_filter: opts?.vzaFilter ? "true" : undefined,
  })}`;
export const fetchRegions = () => call<{ regions: RegionRow[] }>(`${B}/regions`).then((r) => r.regions);
export const fetchSeries = (id: number) => call<{ name: string; points: Point[] }>(`${B}/regions/${id}/series`);
export const fetchNightStats = (
  day: string,
  satellite?: string,
  lowMax?: number,
  avgMax?: number,
  medianFilter?: boolean,
  minNeighbors?: number,
  opts?: Pick<DisplayFilterParams, "passFolder" | "cloudMask" | "moonFilter" | "szaFilter" | "vzaFilter">,
) =>
  call<NightStats>(
    `${B}/stats/${day}${qs({
      satellite,
      low_max: lowMax,
      avg_max: avgMax,
      median_filter: medianFilter ? "true" : undefined,
      min_neighbors: minNeighbors && minNeighbors > 1 ? minNeighbors : undefined,
      pass_folder: opts?.passFolder,
      cloud_mask: opts?.cloudMask ? "true" : undefined,
      moon_filter: opts?.moonFilter ? "true" : undefined,
      sza_filter: opts?.szaFilter ? "true" : undefined,
      vza_filter: opts?.vzaFilter ? "true" : undefined,
    })}`,
  );
/** The night (or orbital pass) as a GeoTIFF of radiance values. */
export const rasterUrl = (day: string, satellite?: string, opts?: DisplayFilterParams) =>
  new URL(
    `${B}/raster/${day}.tif${qs({
      satellite,
      pass_folder: opts?.passFolder,
      median_filter: opts?.medianFilter ? "true" : undefined,
      min_neighbors: opts?.minNeighbors && opts.minNeighbors > 1 ? opts.minNeighbors : undefined,
      cloud_mask: opts?.cloudMask ? "true" : undefined,
      moon_filter: opts?.moonFilter ? "true" : undefined,
      sza_filter: opts?.szaFilter ? "true" : undefined,
      vza_filter: opts?.vzaFilter ? "true" : undefined,
    })}`,
    window.location.origin,
  ).href;
export const tierUrl = (day: string, tier: "low" | "average" | "high", satellite?: string, lowMax?: number, avgMax?: number, medianFilter?: boolean, minNeighbors?: number) =>
  `${B}/tier/${day}/${tier}${qs({ satellite, low_max: lowMax, avg_max: avgMax, median_filter: medianFilter ? "true" : undefined, min_neighbors: minNeighbors && minNeighbors > 1 ? minNeighbors : undefined })}`;
export const referenceUrl = (name: "india" | "eez" | "rigs" | "neighbours") => `${B}/reference/${name}`;
export const addRegion = (name: string, geometry: GeoJSON.Polygon, watched = false) => call<{ region: RegionRow }>(`${B}/regions`, { method: "POST", body: JSON.stringify({ name, geometry, watched }) }).then((r) => r.region);
export type RegionShapeKind = "box" | "circle" | "point";
export const patchRegion = (id: number, patch: { name?: string; watched?: boolean; latitude?: number; longitude?: number; half_width_km?: number; shape?: RegionShapeKind }) => call<{ region: RegionRow }>(`${B}/regions/${id}`, { method: "PATCH", body: JSON.stringify(patch) });
export const deleteRegion = (id: number) => call(`${B}/regions/${id}`, { method: "DELETE" });
export const switchRegions = (ids: number[], watched: boolean) => call<{ changed: number }>(`${B}/regions/bulk`, { method: "POST", body: JSON.stringify({ region_ids: ids, watched }) });
export const fetchEvents = (rule?: "outage" | "surge", limit = 200) => call<{ events: EventRow[]; total: number }>(`${B}/events?limit=${limit}${rule ? `&rule=${rule}` : ""}`);
export const fetchHealth = () => call<Health>(`${B}/health`);
export const fetchSettings = () => call<{ settings: Settings; defaults: Settings }>(`${B}/settings`);
export const saveSettings = (patch: Partial<Settings>) => call<{ settings: Settings }>(`${B}/settings`, { method: "PUT", body: JSON.stringify(patch) });
export const drawnTimeline = (
  geometry: GeoJSON.Polygon | GeoJSON.Point,
  radiusKm = 0.25,
  since?: string,
  until?: string,
  opts?: { medianFilter?: boolean; minNeighbors?: number; minValidPercent?: number },
) =>
  call<{ points: Point[] }>(`${B}/aoi/timeline`, {
    method: "POST",
    body: JSON.stringify({
      geometry,
      radius_km: radiusKm,
      ...(since ? { since } : {}),
      ...(until ? { until } : {}),
      ...(opts?.medianFilter ? { median_filter: true } : {}),
      ...(opts?.minNeighbors && opts.minNeighbors > 1 ? { min_neighbors: opts.minNeighbors } : {}),
      ...(opts?.minValidPercent ? { min_valid_percent: opts.minValidPercent } : {}),
    }),
  }).then((r) => r.points);
export const reprocess = (dates: string[], quiet = true) => call<{ runs: { status: string }[] }>(`${B}/reprocess`, { method: "POST", body: JSON.stringify({ dates, quiet }) });

export interface ClipStat { cells: number; lit: number; mean: number | null; peak: number | null; sum: number; low: number; average: number; high: number }
type Corners = [[number, number], [number, number], [number, number], [number, number]];
export interface BorderMeasured { date: string; kind: "corridor" | "box"; token: string; coordinates: Corners; total: ClipStat; parts: Record<string, ClipStat>; names?: Record<string, string>; india_n?: number; foreign_n?: number; india_km?: number; foreign_km?: number; tiles?: { total_tiles?: number; area_km2?: number } }
export interface BorderBody { date: string; codes?: string[] | null; states?: string[]; segment?: { a: { lat: number; lon: number }; b: { lat: number; lon: number }; code?: string | null } | null; india_n?: number; foreign_n?: number; india_km?: number; foreign_km?: number; region?: { west?: number; south?: number; east?: number; north?: number } | null }
export const borderMeasure = (body: BorderBody) => call<BorderMeasured>(`${B}/border/measure`, { method: "POST", body: JSON.stringify(body) });
export const clipUrl = (token: string) => `${B}/clip/${token}`;
export const regionLight = (id: number, day: string) => call<{ region_id: number; name: string; date: string; token: string; coordinates: Corners; stat: ClipStat }>(`${B}/regions/${id}/light/${day}`);
export interface SpikeProps { region: string; status: "NEW_HIGH" | "MAIN_SPIKE" | "SPIKE" | "NEW_SPIKE" | "LOST_SPIKE" | "NOT_COMPARED"; change: string; rad_bef: number | null; rad_aft: number | null; delta: number | null; ratio: number | null; lat: number; lon: number; note: string; date_bef: string; date_aft: string }
export interface Spikes { region: string; status: "ok" | "no_pair" | "no_data"; note?: string; before?: string; after?: string; threshold_nw?: number; counts?: Record<string, number>; change_area_km2?: Record<string, number>; overlap_share?: number; features: GeoJSON.FeatureCollection<GeoJSON.Point, SpikeProps> }
export const fetchSpikes = (id: number, before?: string, after?: string) => call<Spikes>(`${B}/regions/${id}/spikes${before && after ? `?before=${before}&after=${after}` : ""}`);

export interface RgbPlan { region_id: number; name: string; nights: { date: string; coverage: number; usable: boolean }[]; usable: string[]; triplets: string[][]; random: string[][]; min_coverage: number }
export interface RgbResult { token: string; coordinates: Corners; view: "rgb" | "change"; dates: string[]; coverage?: number[]; legend: [string, string][] }
export const fetchRgbPlan = (id: number, minCoverage = 0.4) => call<RgbPlan>(`${B}/regions/${id}/rgb/plan${qs({ min_coverage: minCoverage })}`);
export const fetchRgb = (id: number, dates: string[], view: "rgb" | "change", keepOrder = false, smooth = 0, medianFilter = false) =>
  call<RgbResult>(`${B}/regions/${id}/rgb?dates=${dates.join(",")}&view=${view}${keepOrder ? "&keep_order=true" : ""}${smooth ? `&smooth=${smooth}` : ""}${medianFilter ? "&median_filter=true" : ""}`);
/** A file of the composite to keep: png (titled, with axes and legend), tif (the picture, for QGIS) or stack (the three nights as log10 radiance, for QGIS). An absolute address the browser downloads. */
export const rgbExportUrl = (id: number, dates: string[], view: "rgb" | "change", format: "png" | "tif" | "stack", keepOrder = false, smooth = 0) => `${B}/regions/${id}/rgb/export?dates=${dates.join(",")}&view=${view}&format=${format}${keepOrder ? "&keep_order=true" : ""}${smooth ? `&smooth=${smooth}` : ""}`;
export const rgbSheetUrl = (id: number, set: "sliding" | "random", view: "rgb" | "change", smooth = 0) => `${B}/regions/${id}/rgb/sheet?set=${set}&view=${view}${smooth ? `&smooth=${smooth}` : ""}`;
export interface Eez { name: string; sovereign: string; iso: string; type: string; area_km2: number; region: string }
export interface Ban { period: string; states: string[]; status: "ACTIVE" | "INACTIVE"; objective: string; mechanized_trawling: string; traditional_artisanal: string }
export interface SeaLight { lat: number; lon: number; radiance: number; snr?: number; vessel_hint?: string; class: "platform" | "ais" | "no_ais" | "unknown" }
export interface LitVsAis { date: string; satellite?: string; threshold_nw: number; mask_mode?: string; coastal_buffer_km?: number; median_filter?: boolean; total: number; counts: Record<SeaLight["class"], number>; ais_reports: number; ais_vessels: number; ais_recorded: boolean; candidates: SeaLight[]; caveat: string }
export const fetchEez = () => call<{ count: number; total_marine_area_km2: number; india_eez_total_km2: number; eezs: Eez[] }>(`${B}/maritime/eez`);
export const fetchBans = () => call<{ date: string; east_coast: Ban; west_coast: Ban }>(`${B}/maritime/fishing-bans`);
export const fetchLitVsAis = (day: string, threshold: number, opts?: { maskMode?: string; coastalBufferKm?: number; medianFilter?: boolean; satellite?: string }) =>
  call<LitVsAis>(`${B}/maritime/lit-vs-ais/${day}${qs({ threshold, mask_mode: opts?.maskMode, coastal_buffer_km: opts?.coastalBufferKm, median_filter: opts?.medianFilter ? "true" : undefined, satellite: opts?.satellite })}`);
export const fetchMaritimeMaskBbox = (day: string, satellite?: string) => call<Bbox>(`${B}/maritime/mask-bbox/${day}${qs({ satellite })}`);
export const maritimeMaskUrl = (day: string, mode: "both" | "water" | "ground", coastalBufferKm = 0, medianFilter = false, satellite?: string) =>
  `${B}/maritime/mask/${day}${qs({ mode, coastal_buffer_km: coastalBufferKm || undefined, median_filter: medianFilter ? "true" : undefined, satellite })}`;

export interface ManualTrendPoint { date: string; value: number; note?: string }
export interface ManualTrend { target_key: string; label: string; baseline_nw: number | null; slope_nw_per_day: number; altimetry_status: string; points: ManualTrendPoint[]; notes: string; updated_by?: string | null; updated_at?: string | null }
export const fetchManualTrend = (targetKey: string) => call<{ trend: ManualTrend | null }>(`${B}/manual-trend${qs({ target_key: targetKey })}`).then((r) => r.trend);
export const saveManualTrend = (body: Omit<ManualTrend, "updated_by" | "updated_at">) => call<{ trend: ManualTrend }>(`${B}/manual-trend`, { method: "PUT", body: JSON.stringify(body) }).then((r) => r.trend);
export const deleteManualTrend = (targetKey: string) => call<{ deleted: boolean }>(`${B}/manual-trend${qs({ target_key: targetKey })}`, { method: "DELETE" });

export interface StorageNight { date: string; satellites: string[]; bytes: number; files: number; missing: number; age_days: number; state: "accepted" | "no_light" }
export interface Storage { nights: StorageNight[]; total_bytes: number; total_files: number; missing_files: number; oldest: string | null; newest: string | null }
export const fetchStorage = () => call<Storage>(`${B}/storage`);

/** The Border explorer's four read-only calls, on the night-light routes (so night-light users need only the night-light permission, never the scan one). Same answers as the Border scan's. */
export const nightBorderClient = {
  getBorders: () => call<BordersOverview>(`${B}/border/overview`),
  getBorderStates: () => call<{ states: StateInfo[] }>(`${B}/border/states`).then((r) => r.states),
  getBorderLines: () => call<LineCollection>(`${B}/border/lines`),
  getCoverage: (body: { codes: string[] | null; india_n?: number; foreign_n?: number; india_km?: number; foreign_km?: number } & BorderScope) => call<BorderCoverage>(`${B}/border/coverage`, { method: "POST", body: JSON.stringify({ ...body, block_tiles: 6 }) }),
};

/** A region from a coordinate centre and radius / half-width (circle, ~0.5 km point, or square). */
export const addBoxRegion = (b: { name: string; latitude: number; longitude: number; half_width_km: number; shape?: RegionShapeKind; watched?: boolean }) => call<{ region: RegionRow }>(`${B}/regions/box`, { method: "POST", body: JSON.stringify(b) }).then((r) => r.region);

export interface SheetRow { row_number: number; name: string; lat?: number; lon?: number; half_width_km?: number; shape?: RegionShapeKind; watched?: boolean; status: "new" | "update" | "problem"; error?: string }
export interface SheetPreview { import_id: string; filename: string; counts: { new: number; update: number; problem: number }; rows: SheetRow[]; requires_commit: boolean }
export const previewRegionSheet = (file: File) => { const f = new FormData(); f.append("file", file); return call<SheetPreview>(`${B}/regions/import/preview`, { method: "POST", body: f }); };
export const commitRegionSheet = (importId: string) => call<{ added: number; changed: number; skipped: number; skipped_rows: { row_number: number; name: string; error: string }[] }>(`${B}/regions/import/commit`, { method: "POST", body: JSON.stringify({ import_id: importId }) });

async function saveBlobResponse(res: Response, fallback: string, errorLabel: string): Promise<void> {
  if (!res.ok) throw new Error(`${errorLabel} (${res.status}).`);
  const blob = await res.blob();
  const name = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") ?? "")?.[1] ?? fallback;
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url; a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** The regions as an Excel file (template: an empty sheet with an example row and a how-to page). */
export async function downloadRegionSheet(template = false): Promise<void> {
  const res = await fetch(`${B}/regions/export${template ? "?template=true" : ""}`, { credentials: "same-origin" });
  return saveBlobResponse(res, template ? "regions-template.xlsx" : "regions.xlsx", "Could not download the sheet");
}

function rangeQuery(fmt: "csv" | "xlsx", since?: string, until?: string): string {
  const p = new URLSearchParams({ format: fmt });
  if (since) p.set("since", since);
  if (until) p.set("until", until);
  return p.toString();
}

export const regionSeriesExportUrl = (id: number, fmt: "csv" | "xlsx", since?: string, until?: string) => `${B}/regions/${id}/series/export?${rangeQuery(fmt, since, until)}`;
export const allRegionsDailyExportUrl = (fmt: "csv" | "xlsx", since?: string, until?: string) => `${B}/regions/daily-export?${rangeQuery(fmt, since, until)}`;

export async function downloadDailyExport(url: string, fallback: string): Promise<void> {
  const res = await fetch(url, { credentials: "same-origin" });
  return saveBlobResponse(res, fallback, "Could not download daily values");
}

export async function downloadAoiDailyExport(geometry: GeoJSON.Polygon | GeoJSON.Point, fmt: "csv" | "xlsx", name = "Drawn AOI", radiusKm = 0.25): Promise<void> {
  const res = await fetch(`${B}/aoi/timeline/export`, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ geometry, format: fmt, name, radius_km: radiusKm }),
  });
  return saveBlobResponse(res, `nightlight-aoi-daily.${fmt}`, "Could not download AOI daily values");
}

/** The Data hub: the NASA download switch, whether the collector's Earthdata login is set (never the values), the data folder and what the download found and kept. */
export interface DownloadCandidate { sat: string; night: string; key: string; aoi_overlap: string; moon_index: string; sun_alt: string; vza_est: string; clear_frac: string; score: string; status: string; mode: string }
export interface DownloadManifestRow { night: string; sat: string; key: string; t_utc: string; dnb: string; geo: string; cld: string; overlap: string; clear: string; moon: string; vza_est: string; score: string; mode: string }
export interface NightPassFile { kind: string; name: string; bytes: number }
export interface NightPassEntry { folder: string; pass_no: number; satellite: string; ist_date: string; ist_time: string; files: NightPassFile[]; total_bytes: number }
export interface NightArchiveProduct { satellite: string; tif: string; qa_present: boolean; bytes: number }
export interface NightArchiveRow { night: string; products: NightArchiveProduct[]; passes: NightPassEntry[]; pass_count: number; file_count: number; total_bytes: number }
export interface DownloadState { acquire_enabled: boolean; pipeline?: "primary" | "secondary" | "auto"; token_set?: boolean; username_set: boolean; password_set: boolean; configured: boolean; candidates: DownloadCandidate[]; manifest: DownloadManifestRow[]; nights?: NightArchiveRow[]; counts: { granules_on_disk: number; bytes_on_disk: number }; defaults: { pipeline?: string; aoi: number[]; mode: string; products: string[]; satellites: string[] } }
export const fetchDownload = () => call<DownloadState>(`${B}/download`);
export const testNasaLogin = (pipeline?: "primary" | "secondary" | "auto") => call<{ ok: boolean; message: string; pipeline?: string }>(`${B}/download/test-login`, { method: "POST", body: JSON.stringify(pipeline ? { pipeline } : {}) });

/** The night-light collector (its own routes, for those who manage night light: the generic feeds API is for administrators). Same shapes as the feeds client. */

export const fetchCollector = () => call<{ connected: boolean; reason: string | null; feed: Feed | null }>(`${B}/collector`);
export const runCollector = (options: Record<string, unknown>) => call<FeedRequest>(`${B}/collector/run`, { method: "POST", body: JSON.stringify({ options }) });
export const cancelCollectorRun = (runId: number) => call(`${B}/collector/runs/${runId}/cancel`, { method: "POST", body: "{}" });

/** RGB composite over an area or pixel (point/polygon) and three nights chosen: first red, second green, third blue. */
export const fetchAreaPlan = (geometry: GeoJSON.Polygon | GeoJSON.Point, radiusKm = 0.25, minCoverage = 0.4) =>
  call<Omit<RgbPlan, "region_id">>(`${B}/rgb/plan`, { method: "POST", body: JSON.stringify({ geometry, radius_km: radiusKm, min_coverage: minCoverage }) });
export const fetchAreaRgb = (geometry: GeoJSON.Polygon | GeoJSON.Point, dates: string[], view: "rgb" | "change", smooth: number, radiusKm = 0.25, medianFilter = false) =>
  call<RgbResult>(`${B}/rgb`, { method: "POST", body: JSON.stringify({ geometry, radius_km: radiusKm, dates, view, smooth, median_filter: medianFilter, keep_order: true }) });
/** Download a file of the area composite (png: titled picture, tif: picture for QGIS, stack: the three nights as log10 bands). */
export async function downloadAreaRgb(geometry: GeoJSON.Polygon | GeoJSON.Point, dates: string[], view: "rgb" | "change", smooth: number, format: "png" | "tif" | "stack", radiusKm = 0.25): Promise<void> {
  const res = await fetch(`${B}/rgb/export`, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ geometry, radius_km: radiusKm, dates, view, smooth, format, keep_order: true }) });
  if (!res.ok) { const j = await res.json().catch(() => null); throw new Error(typeof j?.detail === "string" ? j.detail : `Could not make the file (${res.status}).`); }
  const blob = await res.blob();
  const name = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") ?? "")?.[1] ?? `nightlight_area.${format === "png" ? "png" : "tif"}`;
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a"); a.href = url; a.download = name; document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** Night-light region groups and who was given what. */
export interface RegionGroup { group_id: number; name: string; description: string; created_by: string | null; created_at: string | null; region_ids: number[]; people: number }
export const fetchGroups = () => call<{ groups: RegionGroup[] }>(`${B}/region-groups`).then((r) => r.groups);
export const saveGroup = (id: number | null, body: { name: string; description: string; region_ids: number[] }) =>
  id === null ? call<{ group: RegionGroup }>(`${B}/region-groups`, { method: "POST", body: JSON.stringify(body) }) : call<{ group: RegionGroup }>(`${B}/region-groups/${id}`, { method: "PUT", body: JSON.stringify(body) });
export const deleteGroup = (id: number) => call(`${B}/region-groups/${id}`, { method: "DELETE" });
export interface UserGrants { groups: number[]; regions: number[] }
export const fetchUserGrants = (userId: string) => call<UserGrants>(`${B}/users/${encodeURIComponent(userId)}/regions`);
export const saveUserGrants = (userId: string, body: UserGrants) => call<UserGrants>(`${B}/users/${encodeURIComponent(userId)}/regions`, { method: "PUT", body: JSON.stringify(body) });
export const fetchMyRegions = () => call<{ scope: "all" | "granted"; total: number; of: number }>(`${B}/my-regions`);

/** Intelligence Hub (change detection dashboard): KPIs, usual-vs-peak scatter, region ranking, per-night activity, alert register, resolved log, and spike-radar. */
export type ThreatLevel = "INFO" | "AVERAGE" | "HIGH" | "BLACKOUT" | "FLOOD";
export type ScatterLevel = ThreatLevel | "NORMAL";
export interface HubKpis {
  active_total: number; info: number; average: number; high: number; blackout: number; flood: number;
  resolved: number; watched_regions: number; measured_regions: number; latest_night: string | null;
}
export interface ScatterPoint {
  region_id: number; name: string; kind: "preset" | "drawn"; watched: boolean; lat: number; lon: number;
  usual_nw: number; peak_nw: number; latest_mean_nw: number | null; latest_date: string;
  observed_percent: number | null; change_percent: number | null; level: ScatterLevel; active_alerts: number;
}
export interface RankingRow {
  region_id: number; name: string; watched: boolean; total: number;
  info: number; average: number; high: number; blackout: number; flood: number;
  max_abs_change: number; worst_level: ThreatLevel;
}
export interface ActivityRow { date: string; new: number; escalated: number; faded: number; blackout: number; flood: number; total: number }
export interface FeedbackRecord {
  event_id: string; location_id: number; date: string; rule: string; level: ThreatLevel;
  label: "confirmed" | "rejected"; reason: string | null; note: string; reviewed_by: string | null; reviewed_at: string;
}
export interface HubAlertRow {
  event_id: string; region_id: number; region: string; date: string; rule: "outage" | "surge";
  level: ThreatLevel; status: "NEW" | "ESCALATED" | "PERSISTENT" | "RESOLVED"; raw_status: "NEW" | "ESCALATED" | "PERSISTENT";
  resolved: boolean; resolved_date: string | null; resolved_mean_nw: number | null;
  observed_peak_nw: number | null; observed_mean_nw: number | null; normal_baseline_nw: number | null;
  multiplier: number | null; change_percent: number | null; observed_percent: number | null;
  total_cells: number; observed_cells: number; satellite: string | null;
  confidence: "HIGH" | "MEDIUM" | "LOW"; cause: string; lat: number; lon: number; alert_id: number | null;
  feedback?: FeedbackRecord | null;
}
export interface SpikeRadar {
  status: "CLEAR" | "ELEVATED" | "CRITICAL" | "BLACKOUT";
  latest_night: string | null;
  counts: { active: number; moderate: number; critical_surge: number; blackout: number; resolved: number };
  regions_scanned: number;
  watched_regions: number;
  top_alerts: { region_id: number; region: string; date: string; level: ThreatLevel; status: string; change_percent: number | null; observed_peak_nw: number | null; normal_baseline_nw: number | null }[];
}
export interface ChangeHubData {
  kpis: HubKpis; scatter: ScatterPoint[]; ranking: RankingRow[]; activity: ActivityRow[];
  active_alerts: HubAlertRow[]; resolved_alerts: HubAlertRow[]; spike_radar: SpikeRadar;
}

export function fetchChangeHub(opts: { includeResolved?: boolean; level?: ThreatLevel | ""; regionId?: number | null; search?: string; days?: number } = {}): Promise<ChangeHubData> {
  const q = new URLSearchParams();
  if (opts.includeResolved !== undefined) q.set("include_resolved", String(opts.includeResolved));
  if (opts.level) q.set("level", opts.level);
  if (opts.regionId) q.set("region_id", String(opts.regionId));
  if (opts.search?.trim()) q.set("search", opts.search.trim());
  if (opts.days !== undefined) q.set("days", String(opts.days));
  const qs = q.toString();
  return call<ChangeHubData>(`${B}/change-hub${qs ? `?${qs}` : ""}`);
}

export function changeHubExportUrl(opts: { tab: "active" | "resolved"; level?: ThreatLevel | ""; regionId?: number | null; search?: string; days?: number }): string {
  const q = new URLSearchParams({ tab: opts.tab });
  if (opts.level) q.set("level", opts.level);
  if (opts.regionId) q.set("region_id", String(opts.regionId));
  if (opts.search?.trim()) q.set("search", opts.search.trim());
  if (opts.days !== undefined) q.set("days", String(opts.days));
  return `${B}/change-hub/export?${q.toString()}`;
}

export const fetchSpikeRadar = (regionId?: number | null) =>
  call<SpikeRadar>(`${B}/spike-radar${regionId ? `?region_id=${regionId}` : ""}`);

/** Analyst feedback (confirm / reject), threshold calibration, and accuracy review. */
export interface ReplayScore { tp: number; fp: number; fn: number; tn: number; precision: number | null; recall: number | null; f1: number | null; suppressed_false_alarms: number }
export interface ThresholdSet { drop_percent: number; surge_percent: number; min_observed_percent: number }
export interface CalibrationRecommendation {
  ready: boolean; sample_count: number; min_required: number; confirmed_count: number; rejected_count: number;
  current: ThresholdSet; recommended: ThresholdSet; changed: boolean; before: ReplayScore; after: ReplayScore; rationale: string[];
}
export interface CalibrationHistoryRow {
  calibration_id: string; created_at: string; created_by: string | null; sample_count: number; confirmed_count: number; rejected_count: number;
  precision_before: number | null; precision_after: number | null; old: ThresholdSet; new: ThresholdSet; applied: boolean; notes: string;
}
export interface FeedbackLogRow {
  event_id: string; region_id: number; region: string; date: string; rule: string; level: ThreatLevel;
  label: "confirmed" | "rejected"; reason: string | null; note: string; change_percent: number | null;
  mean: number | null; baseline: number | null; observed_percent: number | null; reviewed_by: string | null; reviewed_at: string;
}
export interface CalibrationOverview {
  total_events: number; total_labeled: number; unlabeled: number; confirmed: number; rejected: number;
  precision_percent: number | null; false_alarm_rate_percent: number | null;
  by_rule: Record<"outage" | "surge", { total: number; confirmed: number; rejected: number; precision: number | null }>;
  by_level: { level: ThreatLevel; total: number; confirmed: number; rejected: number; precision: number }[];
  rejection_reasons: { reason: string; count: number }[];
  calibration: CalibrationRecommendation;
  settings: Settings;
  reasons: string[];
  feedback_log: FeedbackLogRow[];
  history: CalibrationHistoryRow[];
}

export const submitEventFeedback = (eventId: string, body: { label: "confirmed" | "rejected" | ""; reason?: string | null; note?: string }) =>
  call<{ event_id: string; feedback: FeedbackRecord | null }>(`${B}/events/${encodeURIComponent(eventId)}/feedback`, { method: "POST", body: JSON.stringify(body) });

export const fetchCalibration = () => call<CalibrationOverview>(`${B}/calibration`);

export const applyCalibration = (body: { drop_percent: number; surge_percent: number; min_observed_percent: number; notes?: string }) =>
  call<CalibrationOverview>(`${B}/calibration/apply`, { method: "POST", body: JSON.stringify(body) });

/** 90-day raw granule retention review (Scan, Keep, Delete, Keep All, Delete Pending). */
export interface RetentionMetrics { pending: number; total_bytes: number; raw_bytes: number; processed_bytes: number; kept: number; freed_bytes: number; dates_total: number }
export interface RetentionDateRow {
  date: string; age_days: number; satellites: string[]; raw_bytes: number; raw_files: number; processed_bytes: number; processed_files: number;
  total_bytes: number; status: "pending" | "kept" | "active" | "processed_only"; decision_at: string | null; decision_by: string | null;
}
export interface RetentionState {
  configured: boolean; retention_days: number; metrics: RetentionMetrics; dates: RetentionDateRow[];
  action?: string; affected_dates?: string[]; freed_now_bytes?: number; deleted_now_files?: number;
}
export const fetchRetention = (retentionDays = 90) => call<RetentionState>(`${B}/retention?retention_days=${retentionDays}`);
export const decideRetention = (date: string, action: "keep" | "delete", retentionDays = 90) =>
  call<RetentionState>(`${B}/retention/decision`, { method: "POST", body: JSON.stringify({ date, action, retention_days: retentionDays }) });
export const decideAllRetention = (action: "keep" | "delete", retentionDays = 90) =>
  call<RetentionState>(`${B}/retention/decision-all`, { method: "POST", body: JSON.stringify({ action, retention_days: retentionDays }) });
