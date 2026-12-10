import { call } from "./api";
import { announceScanStarted } from "./fortress";

export interface BorderInfo { code: string; country: string; border_tiles: number }
export interface BordersOverview { borders: BorderInfo[]; zoom: number; block_tiles: number; limits: { side_tiles: number; block_tiles: [number, number]; max_targets: number } }
/** Tiles on each side of a border, everywhere a corridor is drawn, counted or scanned: one on the India side and one on the neighbour's side. */
export const DEFAULT_SIDE_TILES = 1;

export interface BorderStats { code: string; country?: string; border_tiles: number; india_tiles: number; foreign_tiles: number; total_tiles: number; area_km2: number }
export interface LatLon { lat: number; lon: number }
/** Two points on the map: the scan covers the stretch of border between them (each is snapped to the nearest border line). */
export interface BorderSegment { a: LatLon; b: LatLon; code?: string | null }
export interface SegmentInfo { code: string; country: string; length_km: number; a: LatLon & { off_km: number }; b: LatLon & { off_km: number } }
export interface StateInfo { key: string; name: string; border_tiles: number; borders: { code: string; country: string; border_tiles: number }[] }
/** Narrow a border scan: only the part inside these states (their keys), or only the stretch between two points. */
export interface BorderScope { states?: string[]; segment?: BorderSegment | null }
/** A state + country pair is written ``"ARUNACHAL PRADESH:CHN"``; a bare state key means every border the state has (older operations). */
export const pairId = (state: string, code: string) => `${state}:${code}`;
const titleCase = (key: string) => key.toLowerCase().replace(/\b\w/g, (c) => c.toUpperCase()).replace(/\bAnd\b/g, "and");
export function expandStates(entries: Iterable<string>, list: StateInfo[]): Set<string> {
  const out = new Set<string>();
  for (const e of entries) {
    if (e.includes(":")) out.add(e);
    else for (const b of list.find((s) => s.key === e)?.borders ?? []) out.add(pairId(e, b.code));
  }
  return out;
}
/** "Arunachal Pradesh — China" (or, without the list, "Arunachal Pradesh — CHN"). */
export function choiceLabel(id: string, list: StateInfo[] = []): string {
  const [key, code] = id.split(":");
  const st = list.find((s) => s.key === key);
  const country = st?.borders.find((b) => b.code === code)?.country ?? code;
  return `${st?.name ?? titleCase(key)}${country ? ` — ${country}` : ""}`;
}
export interface BorderPlan {
  codes: string[]; states?: string[]; state_names?: Record<string, string>; segment?: SegmentInfo | null; target_area_km2?: number; india_n: number; foreign_n: number; block_tiles: number;
  borders: BorderStats[]; total: Omit<BorderStats, "code" | "country">; targets: number; too_many: boolean; max_targets: number;
}
export type OperationKind = "border" | "region" | "predefined" | "coordinates";
export interface Operation {
  operation_id: string; name: string; kind: OperationKind; params: Record<string, unknown>; status: string;
  created_by: string | null; created_at: string | null; last_run_at: string | null; last_run_id: string | null; last_run_status: string | null;
  targets_total: number; targets_scanned: number;
  auto_enabled: boolean; auto_batch: number; auto_frequency: "daily" | "weekly" | "monthly"; auto_weekdays: number[]; auto_monthday: number; schedule_text: string;
}
export interface OperationTarget { location_id: number; label: string; border_code: string | null; tile_count: number | null; last_queued_at: string | null; center_lat: number | null; center_lon: number | null; radius_m: number | null; last_imagery_date: string | null }
export interface RunPreview { operation_id: string; name: string; batch: number; targets_total: number; plan_only: boolean; preview: string[]; run_id?: string; status?: string; before_date?: string | null; after_date?: string | null }
export interface ReferenceLayer {
  layer_id: string; title: string; source: "packaged" | "uploaded"; version: number; sha256: string; size_bytes: number; feature_count: number | null;
  filename: string | null; uploaded_by: string | null; uploaded_at: string | null;
  history: { version: number; filename: string | null; size_bytes: number; uploaded_by: string | null; uploaded_at: string | null; active: boolean }[];
}

export const getBorders = () => call<BordersOverview>("/fortress/borders");
export const getBorderStates = () => call<{ states: StateInfo[] }>("/fortress/borders/states").then((r) => r.states);
export const planBorders = (body: { codes: string[] | null; india_n: number; foreign_n: number; block_tiles: number } & BorderScope) => call<BorderPlan>("/fortress/borders/plan", { method: "POST", body: JSON.stringify(body) });
export const listOperations = () => call<{ items: Operation[] }>("/fortress/operations").then((r) => r.items);
export const createOperation = (body: Record<string, unknown>) => call<Operation>("/fortress/operations", { method: "POST", body: JSON.stringify(body) });
export const deleteOperation = (id: string) => call<void>(`/fortress/operations/${encodeURIComponent(id)}`, { method: "DELETE" });
export const operationTargets = (id: string, limit: number, offset: number) => call<{ total: number; items: OperationTarget[] }>(`/fortress/operations/${encodeURIComponent(id)}/targets?limit=${limit}&offset=${offset}`);
export const runOperation = (id: string, body: { max_targets: number; plan_only: boolean; before_date?: string; after_date?: string; email_alerts?: boolean }) => call<RunPreview>(`/fortress/operations/${encodeURIComponent(id)}/run`, { method: "POST", body: JSON.stringify(body) }).then((r) => { if (!body.plan_only) announceScanStarted(); return r; });
export const getReferenceLayers = () => call<{ layers: ReferenceLayer[] }>("/fortress/reference/layers").then((r) => r.layers);
export const uploadReferenceLayer = (layerId: string, file: File) => { const form = new FormData(); form.append("file", file); return call<ReferenceLayer>(`/fortress/reference/${layerId}`, { method: "POST", body: form }); };
export const restoreReferenceLayer = (layerId: string, version: number | null) => call<ReferenceLayer>(`/fortress/reference/${layerId}/restore`, { method: "POST", body: JSON.stringify({ version }) });
export const setAutoScan = (enabled: boolean, password = "") => call<{ enabled: boolean }>("/fortress/scan/auto", { method: "POST", body: JSON.stringify({ enabled, password }) });

export const KIND_LABEL: Record<OperationKind, string> = { border: "Border", region: "Region", predefined: "Predefined list", coordinates: "New coordinates" };
export const fmt = (n: number, digits = 0) => n.toLocaleString("en-IN", { maximumFractionDigits: digits });

export type TileRuns = [number, number, number][];          // [row y, first x, last x] at zoom 15
export interface BorderCoverage {
  zoom: number; codes: string[]; states?: string[]; segment?: SegmentInfo | null; lines?: LineCollection | null; india_n: number; foreign_n: number;
  borders: BorderStats[]; total: Omit<BorderStats, "code" | "country">;
  /** Exact-km corridor (night light only): the outline of each side and its ground area. */
  corridor?: { india: GeoJSON.Geometry | null; foreign: GeoJSON.Geometry | null }; km2?: { india: number; foreign: number; total: number };
  runs: Record<string, { border: TileRuns; india: TileRuns; foreign: TileRuns }>;
}
export interface BorderLineProps { CODE: string; COUNTRY: string; BORDER: string }
export type LineCollection = GeoJSON.FeatureCollection<GeoJSON.LineString | GeoJSON.MultiLineString, BorderLineProps>;
export type TargetCollection = GeoJSON.FeatureCollection<GeoJSON.Polygon, { location_id: number; label: string; border_code: string | null; queued: boolean; imagery: boolean }>;

export const getCoverage = (body: { codes: string[] | null; india_n?: number; foreign_n?: number; india_km?: number; foreign_km?: number } & BorderScope) => call<BorderCoverage>("/fortress/borders/coverage", { method: "POST", body: JSON.stringify({ ...body, block_tiles: 6 }) });
export const getBorderLines = () => call<LineCollection>("/fortress/borders/lines");
export const getOperationGeometry = (id: string) => call<TargetCollection>(`/fortress/operations/${encodeURIComponent(id)}/geometry`);
export const updateOperation = (id: string, body: Record<string, unknown>) => call<Operation>(`/fortress/operations/${encodeURIComponent(id)}`, { method: "PUT", body: JSON.stringify(body) });

/** The colours of the original Border Atlas: one per neighbour, and the three parts of a corridor. */
export const BORDER_COLORS: Record<string, string> = { PAK: "#dd6b38", AFG: "#a86445", CHN: "#bd4a3d", NPL: "#297f78", BTN: "#6f8a54", BGD: "#d29a2e", MMR: "#596f9a" };
export const FALLBACK_BORDER_COLOR = "#ef7b35";
export const PART_COLORS = {
  border: { fill: "rgba(32,111,106,.64)", line: "rgba(19,84,80,.96)" },
  india: { fill: "rgba(239,123,53,.32)", line: "rgba(190,76,28,.7)" },
  foreign: { fill: "rgba(101,86,166,.3)", line: "rgba(82,67,145,.72)" },
} as const;
export const borderColor = (code: string) => BORDER_COLORS[code] ?? FALLBACK_BORDER_COLOR;

export interface RegionShape { shape: "rectangle" | "circle" | "polygon"; west?: number; south?: number; east?: number; north?: number; lat?: number; lon?: number; radius_km?: number; geojson?: unknown }
export interface RegionPlan { shape: RegionShape; block_tiles: number; targets: number; tiles: number; area_km2: number; too_many: boolean; max_targets: number }
export const planRegion = (region: RegionShape, block_tiles: number) => call<RegionPlan>("/fortress/regions/plan", { method: "POST", body: JSON.stringify({ region, block_tiles }) });
export const setOperationAuto = (id: string, enabled: boolean | null, password = "", batch?: number, schedule?: { frequency: "daily" | "weekly" | "monthly"; weekdays: number[]; monthday: number }) =>
  call<Operation>(`/fortress/operations/${encodeURIComponent(id)}/auto`, { method: "POST", body: JSON.stringify({ enabled, password, batch, ...schedule }) });
export interface OperationResult {
  location_id: number; label: string; change_run_id: string | null; before_date: string | null; after_date: string | null; status: string | null; model: string | null;
  total_km2: number; valid_km2: number; changed_m2: number; changed_percent: number; features: number; cloud_before_percent: number | null; cloud_after_percent: number | null;
  finished_at: string | null; alert: string | null; scan_status: string | null; scan_note: string | null; review_link: string | null;
}
export interface OperationResults { operation_id: string; name: string; targets: number; with_results: number; alerts: number; changed_m2: number; items: OperationResult[] }
/** What an operation's scans found: the change-detection result of every target, with a link that opens the review. */
export const getOperationResults = (id: string) => call<OperationResults>(`/fortress/operations/${encodeURIComponent(id)}/results`);
