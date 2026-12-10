/** Client and plain-language helpers for uploaded pictures and for comparisons without a position (the imagery and analysis routes of the customer's API).
 *  Everything that decides something lives in small exported functions with no React in them, so it is unit-tested. */
import { apiUrl, call } from "./api";
import type { GeorefReport } from "./georef";

export const PICTURE_ACCEPT = ".tif,.tiff,.png,.jpg,.jpeg,.pgw,.pngw,.jgw,.jpgw,.jpegw,.tfw,.tifw,.wld,.prj";
const PICTURE_EXT = new Set([".tif", ".tiff", ".png", ".jpg", ".jpeg"]);
const SIDECAR_EXT = new Set([".pgw", ".pngw", ".jgw", ".jpgw", ".jpegw", ".tfw", ".tifw", ".tiffw", ".wld", ".prj"]);

export interface InspectedPicture {
  name: string;
  located: boolean;
  source: string;                      // geotiff | worldfile | none
  crs: string | null;
  needs_crs: boolean;
  width: number;
  height: number;
  bounds: [number, number, number, number] | null;   // west, south, east, north
  gsd_m: number | null;
  date_guess: string | null;
  message: string;
  warnings: string[];
  has_world_file: boolean;
  has_prj: boolean;
  error: { code: string; message: string } | null;
}
export interface InspectResult {
  pictures: InspectedPicture[];
  all_located: boolean;
  any_located: boolean;
  needs_crs: boolean;
  next: "upload" | "choose_crs" | "georeference_or_run_without_position";
}
export interface UploadRecord {
  upload_id: string;
  imagery_run_id: string;
  mosaic_id: number;
  location_id: number;
  acquisition_date: string;
  zoom: number;
  gsd_m: number;
  cover_percent: number;
  bounds: number[];
  mosaic_path: string;
  location_name?: string;
  radius_m?: number;
  center_lat?: number;
  center_lon?: number;
}
export interface UploadRow {
  upload_id: string;
  owner: string | null;
  location_id: number;
  location_name: string;
  imagery_run_id: string;
  mosaic_id: number | null;
  acquisition_date: string;
  filename: string;
  size_bytes: number;
  georef_source: string | null;
  crs: string | null;
  gsd_m: number | null;
  zoom_level: number | null;
  created_at: string;
}
export interface UploadList { uploads: UploadRow[]; used_bytes: number; quota_bytes: number }

export interface AnalysisStats {
  located?: boolean;
  warnings?: string[];
  change_percentage?: number | null;
  feature_count?: number | null;
  files?: Record<string, string>;
  before_date?: string | null;
  after_date?: string | null;
  stage?: string;
  source?: "drawn" | "file" | "pictures";
  cloud?: { before_percent: number | null; after_percent: number | null; scenario: string | null; quality: string | null; feature_count: number };
  /** Snow, the second preprocess model (beside cloud); absent on a comparison made before snow detection existed. */
  snow?: { before_percent: number | null; after_percent: number | null; feature_count: number };
  area?: { geometry: unknown; area_km2: number; tile_count: number };
  requested_before?: string;
  requested_after?: string;
  before_picture?: unknown;
  before?: { name: string; size: number[] };
  after?: { name: string; size: number[] };
}
export interface Analysis {
  analysis_id: string;
  owner: string | null;
  kind: string;
  label: string | null;
  status: "running" | "completed" | "failed" | string;
  model: string | null;
  threshold: number | null;
  file_id: string | null;
  stats: AnalysisStats;
  error: string | null;
  created_at: string | null;
  expires_at: string | null;
}

// ---------------------------------------------------------------------------------------------------------- plain logic
/** What the screen offers next for an inspected set of files. */
export type NextStep = "upload" | "choose_crs" | "georeference" | "problem" | "choose_files";
export function nextStep(result: InspectResult | null): NextStep {
  if (!result || result.pictures.length === 0) return "choose_files";
  if (result.pictures.some((p) => p.error)) return "problem";
  if (result.pictures.length > 1) return "problem";            // one picture at a time, with its world file
  if (result.needs_crs) return "choose_crs";
  return result.all_located ? "upload" : "georeference";
}

export function problemText(result: InspectResult | null): string {
  if (!result) return "";
  const withError = result.pictures.find((p) => p.error);
  if (withError?.error) return `${withError.name}: ${withError.error.message}`;
  if (result.pictures.length > 1) return "Choose one picture at a time, together with its world file if it has one.";
  return "";
}

/** True when a chosen file list holds exactly one picture (the rest may only be its world file and .prj). */
export function splitFiles(files: { name: string }[]): { pictures: number; sidecars: number; unknown: string[] } {
  let pictures = 0, sidecars = 0;
  const unknown: string[] = [];
  for (const f of files) {
    const ext = extension(f.name);
    if (PICTURE_EXT.has(ext)) pictures += 1;
    else if (SIDECAR_EXT.has(ext)) sidecars += 1;
    else unknown.push(f.name);
  }
  return { pictures, sidecars, unknown };
}
export function extension(name: string): string {
  const i = name.lastIndexOf(".");
  return i < 0 ? "" : name.slice(i).toLowerCase();
}

export function formatBytes(n: number | null | undefined): string {
  if (n == null) return "-";
  const v = Number(n);
  if (!Number.isFinite(v) || v < 0) return "-";
  if (v < 1024) return `${Math.round(v)} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let x = v / 1024, i = 0;
  while (x >= 1024 && i < units.length - 1) { x /= 1024; i += 1; }
  return `${x >= 100 ? Math.round(x) : x >= 10 ? x.toFixed(1) : x.toFixed(2)} ${units[i]}`;
}

export function quotaText(used: number, quota: number): string {
  if (!quota) return `${formatBytes(used)} used`;
  const pct = Math.min(100, Math.round((used / quota) * 100));
  return `${formatBytes(used)} of ${formatBytes(quota)} used (${pct}%)`;
}

export function boundsText(bounds: number[] | null | undefined): string {
  if (!bounds || bounds.length < 4 || bounds.some((b) => !Number.isFinite(b))) return "-";
  const [w, s, e, n] = bounds;
  return `${s.toFixed(4)}, ${w.toFixed(4)}  to  ${n.toFixed(4)}, ${e.toFixed(4)}`;
}

export function resolutionText(gsd: number | null | undefined): string {
  if (gsd == null || !Number.isFinite(gsd)) return "-";
  return gsd < 1 ? `${(gsd * 100).toFixed(0)} cm per pixel` : `${gsd.toFixed(1)} m per pixel`;
}

export function sourceText(source: string): string {
  return source === "geotiff" ? "GeoTIFF (position inside the file)" : source === "worldfile" ? "World file next to the picture" : "No position";
}

/** "Kept for 5 more days" / "expires in 3 hours" / "expired", from the server's expiry time (UTC, no zone suffix). */
export function expiryText(expiresAt: string | null | undefined, now: number = Date.now()): string {
  if (!expiresAt) return "";
  const t = Date.parse(/[zZ]|[+-]\d\d:?\d\d$/.test(expiresAt) ? expiresAt : `${expiresAt.replace(" ", "T")}Z`);
  if (!Number.isFinite(t)) return "";
  const ms = t - now;
  if (ms <= 0) return "expired";
  const hours = ms / 3_600_000;
  if (hours < 1) return `expires in ${Math.max(1, Math.round(ms / 60_000))} min`;
  if (hours < 48) return `expires in ${Math.round(hours)} h`;
  return `kept for ${Math.round(hours / 24)} more days`;
}

export function changeText(a: Pick<Analysis, "status" | "stats" | "error">): string {
  if (a.status === "running") return "Comparing…";
  if (a.status === "failed") return a.error || "The comparison failed.";
  const pct = a.stats.change_percentage;
  const n = a.stats.feature_count;
  const parts = [typeof pct === "number" ? `${pct.toFixed(2)}% of the picture changed` : "Finished", typeof n === "number" ? `${n} changed area${n === 1 ? "" : "s"}` : ""];
  return parts.filter(Boolean).join(" · ");
}

/** Safe URL of one stored picture of a comparison. */
/** The URL of one of a comparison's files. ``max`` asks for a smaller copy of a picture (longer side in pixels, made once on the server and cached): for a small frame, so
 *  a 10 MB picture is not downloaded and decoded just to be drawn 600 px wide. Every picture of one size is shrunk the same way, so overlays stay in step. */
export function analysisFileUrl(id: string, kind: string, max?: number): string {
  return `${apiUrl(`/analysis/${encodeURIComponent(id)}/files/${encodeURIComponent(kind)}`)}${max ? `?max=${Math.round(max)}` : ""}`;
}
export function overlayKind(a: Pick<Analysis, "stats">): string | null {
  const files = a.stats.files ?? {};
  return ["overlay", "heatmap", "mask"].find((k) => files[k]) ?? null;
}
export const isRunning = (a: Pick<Analysis, "status"> | null | undefined) => a?.status === "running";

/** Date input rule: required, a real calendar day, not in the future. Returns the problem or "". */
export function dateProblem(value: string, today: Date = new Date()): string {
  if (!value) return "Give the date the picture was taken.";
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return "Use the form YYYY-MM-DD.";
  const d = new Date(`${value}T00:00:00Z`);
  if (Number.isNaN(d.getTime()) || d.toISOString().slice(0, 10) !== value) return "That is not a real date.";
  if (value > today.toISOString().slice(0, 10)) return "The picture date is in the future.";
  if (value < "2000-01-01") return "The picture date is before 2000.";
  return "";
}

// ------------------------------------------------------------------------------------------------------------- client
function form(files: File[], fields: Record<string, string | number | undefined | null>, fileField = "files"): FormData {
  const f = new FormData();
  for (const file of files) f.append(fileField, file, file.name);
  for (const [k, v] of Object.entries(fields)) if (v !== undefined && v !== null && v !== "") f.append(k, String(v));
  return f;
}

export const inspectPictures = (files: File[], crs?: string) =>
  call<InspectResult>("/imagery/inspect", { method: "POST", body: form(files, { crs }) });

export const uploadPicture = (files: File[], o: { location_id: number; acquisition_date?: string; crs?: string; gcps?: string; password?: string }) =>
  call<UploadRecord>("/imagery/upload", { method: "POST", body: form(files, { ...o, password: o.password ?? "" }) });

export const uploadPictureNewPlace = (files: File[], o: { new_place_name: string; new_place_radius_m?: number; acquisition_date?: string; crs?: string; gcps?: string; password?: string }) =>
  call<UploadRecord>("/imagery/upload-new-place", { method: "POST", body: form(files, { ...o, password: o.password ?? "" }) });

/** How well matched points fit a picture that has no position (nothing is stored). `gcps` is the JSON of [{px, py, lon, lat}] in ORIGINAL picture pixels (lib/georef.ts). */
export const checkGeoreference = (files: File[], gcps: string) =>
  call<GeorefReport>("/imagery/georeference/check", { method: "POST", body: form(files, { gcps }) });

export const listUploads = (locationId?: number) =>
  call<UploadList>(`/imagery/uploads${locationId != null ? `?location_id=${locationId}` : ""}`);
export const deleteUpload = (id: string) => call<{ upload_id: string; files_removed: number }>(`/imagery/uploads/${encodeURIComponent(id)}`, { method: "DELETE" });

/** One side of a comparison: the picture, with its world file (and .prj) when it is a PNG/JPG (or a TIFF without its own position). */
export interface PictureSide { picture: File; world?: File | null; prj?: File | null }

/** Sort the files chosen for ONE side (before or after) into picture, world file and .prj. Exactly one picture is needed; a world file is the sidecar that is not a .prj. */
export function pickSide(files: { name: string }[]): { side: { picture: number; world: number | null; prj: number | null } | null; problem: string } {
  const at = (pred: (ext: string) => boolean) => files.map((f, i) => [i, extension(f.name)] as const).filter(([, ext]) => pred(ext)).map(([i]) => i);
  const pictures = at((e) => PICTURE_EXT.has(e));
  const proj = at((e) => e === ".prj");
  const worlds = at((e) => SIDECAR_EXT.has(e) && e !== ".prj");
  const unknown = files.filter((f) => { const e = extension(f.name); return !PICTURE_EXT.has(e) && !SIDECAR_EXT.has(e); });
  if (files.length === 0) return { side: null, problem: "" };
  if (unknown.length) return { side: null, problem: `${unknown[0].name}: choose a GeoTIFF, PNG or JPG, with its world file (.pgw, .tfw, .jgw or .wld) if it has one.` };
  if (pictures.length !== 1) return { side: null, problem: pictures.length === 0 ? "Choose the picture itself (GeoTIFF, PNG or JPG), together with its world file." : "Choose one picture for this side." };
  if (worlds.length > 1 || proj.length > 1) return { side: null, problem: "Choose one world file (and at most one .prj) for this side." };
  return { side: { picture: pictures[0], world: worlds[0] ?? null, prj: proj[0] ?? null }, problem: "" };
}

export function startPictureComparison(before: PictureSide, after: PictureSide, o: { label?: string; password?: string; crs?: string; beforeDate?: string; afterDate?: string }) {
  const f = new FormData();
  f.append("before", before.picture, before.picture.name);
  f.append("after", after.picture, after.picture.name);
  if (before.world) f.append("before_world", before.world, before.world.name);
  if (after.world) f.append("after_world", after.world, after.world.name);
  if (before.prj) f.append("before_prj", before.prj, before.prj.name);
  if (after.prj) f.append("after_prj", after.prj, after.prj.name);
  if (o.crs?.trim()) f.append("crs", o.crs.trim());
  if (o.beforeDate) f.append("before_date", o.beforeDate);
  if (o.afterDate) f.append("after_date", o.afterDate);
  f.append("label", o.label?.trim() || "Comparison");
  f.append("password", o.password ?? "");
  return call<Analysis>("/analysis/unlocated", { method: "POST", body: f });
}
export const startComparison = (before: File, after: File, o: { label?: string; password?: string }) => startPictureComparison({ picture: before }, { picture: after }, o);
export const getComparison = (id: string) => call<Analysis>(`/analysis/${encodeURIComponent(id)}`);
export const listComparisons = (everyone = false) => call<{ analyses: Analysis[]; keep_days: number }>(`/analysis${everyone ? "?all=true" : ""}`);
export const deleteComparison = (id: string) => call<{ analysis_id: string; deleted: boolean }>(`/analysis/${encodeURIComponent(id)}`, { method: "DELETE" });

/** How a comparison was made, for the history list. */
export function madeByText(a: Pick<Analysis, "kind" | "stats">): string {
  const source = a.stats.source ?? (a.kind === "area" ? "drawn" : "pictures");
  return source === "drawn" ? "Drawn polygon" : source === "file" ? "Uploaded shape" : "Uploaded pictures";
}
/** "10-01-2026 → 10-06-2026" style pair of the days a comparison used, or "" when it has none. */
export function daysText(a: Pick<Analysis, "stats">, format: (v: string) => string): string {
  const { before_date: b, after_date: x } = a.stats;
  return b && x ? `${format(b)} → ${format(x)}` : b || x ? format((b || x) as string) : "";
}
