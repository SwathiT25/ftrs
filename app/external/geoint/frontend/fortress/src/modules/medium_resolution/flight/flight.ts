/** Aircraft counting: the client for /fortress/flight and the plain logic of the Aircraft page (no React in here). */
import { call } from "../../../lib/api";

export interface FlightModel { reachable: boolean; loaded: boolean; name?: string; version?: string; backend?: string; labels?: string[]; error?: string | null; cloud_aware?: boolean }
export interface FlightSettings { enabled: boolean; min_confidence: number; alert_enabled: boolean; alert_increase: number; alert_min_count: number; min_visible_percent: number; alert_recent_days: number }
export interface FlightStatus { model: FlightModel; settings: FlightSettings; places_enabled: number; places_total: number }
export interface PlaceRow {
  location_id: number; location_name: string; enabled: boolean;
  latest: { flight_run_id: string; picture_date: string; count: number; visible_percent: number | null; model: string | null } | null;
  previous: { picture_date: string; count: number } | null; last_status: string | null; last_error: string | null;
}
export interface FlightRun {
  flight_run_id: string; location_id: number; picture_date: string; source: "scan" | "manual"; status: "running" | "completed" | "no_model" | "failed"; model: string | null; model_version: string | null;
  count: number; detected_count: number; visible_percent: number | null; picture_width: number | null; picture_height: number | null; gaps: string[]; error: string | null; requested_by: string | null; created_at: string; finished_at: string | null;
}
export interface Detection {
  detection_id: string; label: string; confidence: number; lon: number | null; lat: number | null; box: [number, number, number, number] | null; polygon: number[][] | null;
  in_cloud: boolean; review: "" | "confirmed" | "rejected"; reviewed_by: string | null;
}
export interface Analysis { count: number; width: number; height: number; georeferenced: boolean; visible_percent: number | null; resolution_m: number | null; model: string; model_version: string; seconds: number; detections: (Omit<Detection, "detection_id" | "review" | "reviewed_by" | "polygon"> & { polygon: number[][] | null })[] }

export const SETTING_LABELS: Record<keyof FlightSettings, string> = {
  enabled: "Aircraft counting on", min_confidence: "Smallest confidence kept", alert_enabled: "Raise alerts", alert_increase: "Alert when the count rises by",
  alert_min_count: "Alert when at least this many are present", min_visible_percent: "A picture counts as clear above (% visible)", alert_recent_days: "Alert only for pictures from the last (days)",
};

/** "5 aircraft (+2 since 2026-11-20)", "3 aircraft (no earlier count)", "no aircraft". */
export function countText(p: Pick<PlaceRow, "latest" | "previous">): string {
  if (!p.latest) return "not counted yet";
  const n = p.latest.count;
  const head = n === 0 ? "no aircraft" : `${n} aircraft`;
  if (!p.previous) return `${head} (no earlier count)`;
  const d = n - p.previous.count;
  return `${head} (${d === 0 ? "same as" : d > 0 ? `+${d} since` : `${d} since`} ${p.previous.picture_date})`;
}
export const trendTone = (p: Pick<PlaceRow, "latest" | "previous">): "bad" | "ok" | "neutral" => (p.latest && p.previous && p.latest.count > p.previous.count ? "bad" : p.latest && p.previous && p.latest.count < p.previous.count ? "ok" : "neutral");

/** How far "none found" can be trusted. */
export function visibleText(v: number | null | undefined): string {
  if (v == null) return "visibility not measured";
  return v >= 90 ? `${Math.round(v)}% of the ground visible` : v >= 50 ? `${Math.round(v)}% visible (some cloud)` : `only ${Math.round(v)}% visible (cloudy: a low count may be wrong)`;
}
export function runStatusText(r: Pick<FlightRun, "status" | "error" | "count">): string {
  switch (r.status) {
    case "running": return "Counting…";
    case "completed": return r.count === 0 ? "No aircraft found" : `${r.count} aircraft`;
    case "no_model": return `No model: ${r.error ?? "not configured"}`;
    default: return `Failed: ${r.error ?? "unknown reason"}`;
  }
}
export const isRunning = (runs: Pick<FlightRun, "status">[]): boolean => runs.some((r) => r.status === "running");

/** The line above the page: the model must be loaded before anything can be counted. */
export function modelLine(s: FlightStatus | null): { tone: "ok" | "warn" | "bad" | "neutral"; text: string } {
  if (!s) return { tone: "neutral", text: "Checking the aircraft model…" };
  if (!s.model.reachable) return { tone: "bad", text: "The detection service cannot be reached, so nothing can be counted right now." };
  if (!s.model.loaded) return { tone: "warn", text: `No aircraft model is loaded: ${s.model.error ?? "put the model file in the weights folder"}. Places can be switched on, but nothing is counted until it is.` };
  const m = s.model;
  return { tone: s.settings.enabled ? "ok" : "warn", text: `${m.name} ${m.version ?? ""} (${m.backend ?? "model"}) is loaded${m.cloud_aware ? ", cloud aware" : ""}. ${s.places_enabled} of ${s.places_total} places are switched on.${s.settings.enabled ? "" : " Counting is switched off in the settings."}` };
}

/** Pixel box -> CSS percentages inside the displayed picture (the box stays in place whatever size the picture is shown at). */
export function boxStyle(box: [number, number, number, number], w: number, h: number): { left: string; top: string; width: string; height: string } {
  const pc = (v: number, total: number) => `${((v / total) * 100).toFixed(3)}%`;
  return { left: pc(box[0], w), top: pc(box[1], h), width: pc(box[2] - box[0], w), height: pc(box[3] - box[1], h) };
}

/** Rings for the map: rejected boxes are not drawn; confirmed ones are green, the rest red; a box under cloud is amber. */
export function detectionShapes(dets: Pick<Detection, "detection_id" | "polygon" | "review" | "in_cloud">[]) {
  return dets.filter((d) => d.polygon && d.review !== "rejected")
    .map((d) => ({ id: d.detection_id, geometry: { type: "Polygon" as const, coordinates: [d.polygon as number[][]] }, tone: (d.review === "confirmed" ? "good" : d.in_cloud ? "other" : "bad") as "good" | "bad" | "other" | "chosen" }));
}
export function boxesBounds(dets: Pick<Detection, "lon" | "lat">[]): [number, number, number, number] | null {
  const pts = dets.filter((d) => d.lon != null && d.lat != null) as { lon: number; lat: number }[];
  if (!pts.length) return null;
  const pad = 0.003;
  return [Math.min(...pts.map((p) => p.lon)) - pad, Math.min(...pts.map((p) => p.lat)) - pad, Math.max(...pts.map((p) => p.lon)) + pad, Math.max(...pts.map((p) => p.lat)) + pad];
}

/** The counts over time as an SVG polyline (oldest left). Cloudy observations are returned separately so the chart can draw them hollow. */
export function timeline(runs: Pick<FlightRun, "picture_date" | "count" | "status" | "visible_percent">[], w = 240, h = 48, minVisible = 50) {
  const done = runs.filter((r) => r.status === "completed").slice().sort((a, b) => a.picture_date.localeCompare(b.picture_date));
  if (!done.length) return { points: [] as { x: number; y: number; date: string; count: number; clear: boolean }[], path: "" };
  const max = Math.max(1, ...done.map((r) => r.count));
  const step = done.length > 1 ? (w - 8) / (done.length - 1) : 0;
  const points = done.map((r, i) => ({ x: 4 + i * step, y: 4 + (h - 8) * (1 - r.count / max), date: r.picture_date, count: r.count, clear: r.visible_percent == null || r.visible_percent >= minVisible }));
  return { points, path: points.map((p, i) => `${i ? "L" : "M"}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ") };
}

export const confidenceText = (c: number): string => `${Math.round(c * 100)}%`;
export const bulkIds = (rows: PlaceRow[], picked: Set<number>, enable: boolean): number[] => rows.filter((r) => picked.has(r.location_id) && r.enabled !== enable).map((r) => r.location_id);

/** The setting a person typed, as the number the server wants ("" is refused). */
export function parseSetting(key: keyof FlightSettings, text: string): number | null {
  const n = Number(text);
  if (text.trim() === "" || !Number.isFinite(n)) return null;
  return key === "min_confidence" ? Math.min(0.99, Math.max(0.05, n)) : n;
}

export const fetchStatus = () => call<FlightStatus>("/fortress/flight/status");
export const fetchPlaces = () => call<{ places: PlaceRow[] }>("/fortress/flight/places").then((r) => r.places);
export const fetchRuns = (id: number) => call<{ runs: FlightRun[] }>(`/fortress/flight/places/${id}/runs`).then((r) => r.runs);
export const fetchRun = (runId: string) => call<{ run: FlightRun; detections: Detection[] }>(`/fortress/flight/runs/${runId}`);
export const switchPlace = (id: number, enabled: boolean) => call(`/fortress/flight/places/${id}`, { method: "PUT", body: JSON.stringify({ enabled }) });
export const switchPlaces = (ids: number[], enabled: boolean) => call<{ changed: number; skipped: number }>("/fortress/flight/places/bulk", { method: "POST", body: JSON.stringify({ location_ids: ids, enabled }) });
export const countNow = (id: number, date?: string, force = false) => call<FlightRun>(`/fortress/flight/places/${id}/detect`, { method: "POST", body: JSON.stringify({ date: date || null, force }) });
export const reviewDetection = (id: string, review: Detection["review"]) => call(`/fortress/flight/detections/${id}/review`, { method: "POST", body: JSON.stringify({ review }) });
export const saveSettings = (patch: Partial<FlightSettings>) => call<{ settings: FlightSettings }>("/fortress/flight/settings", { method: "PUT", body: JSON.stringify(patch) }).then((r) => r.settings);
export function analysePicture(file: File, pgw: File | null, minConfidence?: number) {
  const f = new FormData();
  f.append("file", file, file.name);
  if (pgw) f.append("pgw", pgw, pgw.name);
  if (minConfidence != null) f.append("min_confidence", String(minConfidence));
  return call<Analysis>("/fortress/flight/analyse", { method: "POST", body: f });
}
