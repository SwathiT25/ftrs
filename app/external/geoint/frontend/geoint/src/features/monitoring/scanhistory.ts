/** A place's scan history (GET locations/{id}/scans under the customer's API) in plain words. No React in here. */
import { call } from "./api";
import { areaText } from "./areas";
import { ERROR_REASONS, reasonText, type ChipTone } from "./marker";

export interface HistoryPicture { imagery_run_id: string | null; provider: string | null; date: string | null }
export interface HistoryChange { change_run_id: string; before_date: string | null; after_date: string | null; status: string | null; changed_area_sq_m: number | null; changed_area_percent: number | null; feature_count: number | null }
export interface HistoryAoi { aoi_id: string | null; version: number | null; geometry_type: string | null; center_lat: number | null; center_lon: number | null; radius_m: number | null }
export interface ScanHistoryRow {
  scan_item_id: string;
  run_id: string;
  location_id?: number | null;
  location_name?: string | null;
  region_group?: string | null;
  category?: "place" | "region" | "border" | "manual";
  kind: "daily" | "manual" | "operation" | "regrid" | string;
  scan_date: string | null;
  compared_two_dates: boolean;
  status: string;
  stage: string | null;
  error_code: string | null;
  error: string | null;
  attempts: number | null;
  started_at: string | null;
  finished_at: string | null;
  aoi: HistoryAoi;
  after_picture: HistoryPicture;
  before_picture: HistoryPicture | null;
  change: HistoryChange | null;
}
export const fetchScanHistory = (locationId: number) => call<{ location_id: number; scans: ScanHistoryRow[] }>(`/locations/${locationId}/scans`);

export const KIND_TEXT: Record<string, string> = { daily: "Daily scan", manual: "Scan now", operation: "Border / region scan", regrid: "Picture re-grid" };
export const kindText = (kind: string): string => KIND_TEXT[kind] ?? kind;

export function statusChip(status: string): { tone: ChipTone; label: string } {
  switch (status) {
    case "completed": return { tone: "ok", label: "Finished" };
    case "failed": return { tone: "bad", label: "Failed" };
    case "running": return { tone: "info", label: "Running" };
    case "queued": return { tone: "info", label: "Waiting" };
    case "retry": return { tone: "info", label: "Will retry" };
    case "skipped": return { tone: "neutral", label: "Skipped" };
    case "baseline_missing": return { tone: "warn", label: "No earlier picture" };
    case "cancelled": return { tone: "neutral", label: "Cancelled" };
    default: return { tone: "neutral", label: status };
  }
}

/** Why a scan did not finish: the plain sentence for its code, else the server's own message, else nothing. */
export function scanReason(row: Pick<ScanHistoryRow, "status" | "error_code" | "error">): string {
  if (row.status === "completed") return "";
  const byCode = reasonText(row.error_code);
  if (row.error_code && row.error_code in ERROR_REASONS) return byCode;                 // a code we have a sentence for wins over the raw message
  return (row.error ?? "").trim() || byCode;
}

/** The area the scan used: a drawn area (about N km², version) or a circle (radius, version). */
export function areaUsedText(aoi: HistoryAoi | null | undefined): string {
  if (!aoi || (!aoi.aoi_id && aoi.radius_m == null)) return "-";
  const version = aoi.version != null ? ` (version ${aoi.version})` : "";
  if (aoi.geometry_type === "polygon") return `Drawn area, about ${areaText(aoi.radius_m != null ? (Math.PI * aoi.radius_m * aoi.radius_m) / 1e6 : null)}${version}`;
  return aoi.radius_m != null ? `Circle, radius ${(aoi.radius_m / 1000).toFixed(1)} km${version}` : `Area${version}`;
}

export const PROVIDER_TEXT: Record<string, string> = { planet: "Planet", upload: "Uploaded", live: "Stored" };
export function pictureText(p: HistoryPicture | null | undefined, formatDate: (v: string) => string): string {
  if (!p || !p.date) return "-";
  const who = p.provider ? (PROVIDER_TEXT[p.provider] ?? p.provider) : "";
  return `${formatDate(p.date)}${who ? ` · ${who}` : ""}`;
}

/** "12,300 m² changed (0.84%) · 7 polygons". */
export function foundText(c: HistoryChange | null | undefined): string {
  if (!c) return "";
  const m2 = c.changed_area_sq_m;
  const area = m2 == null ? "" : m2 >= 1e6 ? `${(m2 / 1e6).toFixed(2)} km²` : `${Math.round(m2).toLocaleString("en-US")} m²`;
  const pct = c.changed_area_percent == null ? "" : `${c.changed_area_percent.toFixed(2)}%`;
  const n = c.feature_count == null ? "" : `${c.feature_count} polygon${c.feature_count === 1 ? "" : "s"}`;
  const head = area ? `${area} changed${pct ? ` (${pct})` : ""}` : pct ? `${pct} changed` : "";
  return [head, n].filter(Boolean).join(" · ") || "Finished";
}


// ------------------------------------------------------------------------------------------------ every place at once (Administration -> Scan history)
export type Outcome = "all" | "finished" | "changes" | "attention" | "active";
export const OUTCOME_TABS: { id: Outcome; label: string; hint: string }[] = [
  { id: "all", label: "All scans", hint: "Every scan, newest first." },
  { id: "changes", label: "Found changes", hint: "Finished scans that found at least one changed area." },
  { id: "finished", label: "Finished", hint: "Scans that completed (with or without changes)." },
  { id: "attention", label: "Need attention", hint: "Scans that failed, were skipped, had no earlier picture or were cancelled." },
  { id: "active", label: "Running", hint: "Scans that are waiting or running now." },
];
export interface ScansOverview { total: number; counts: Record<Outcome, number>; scans: ScanHistoryRow[] }
export type ScanCategory = "all" | "place" | "region" | "border" | "manual";
export const CATEGORY_TABS: { id: ScanCategory; label: string; hint: string }[] = [
  { id: "all", label: "All work", hint: "Everything, newest first." },
  { id: "place", label: "Places", hint: "Daily and one-off scans of monitored places." },
  { id: "region", label: "Regions", hint: "Scans of named regions." },
  { id: "border", label: "Borders", hint: "Border-corridor scans." },
  { id: "manual", label: "Manually processed", hint: "Results produced by the Processing window." },
];
export interface OverviewFilter { outcome: Outcome; query: string; since: string; until: string; limit: number; offset: number; category?: ScanCategory; region?: string }

/** The query string of GET /scans for a filter (empty values are left out). */
export function overviewQuery(f: OverviewFilter): string {
  const p = new URLSearchParams();
  p.set("limit", String(f.limit));
  p.set("offset", String(f.offset));
  if (f.outcome !== "all") p.set("outcome", f.outcome);
  if (f.query.trim()) p.set("q", f.query.trim());
  if (/^\d{4}-\d{2}-\d{2}$/.test(f.since)) p.set("since", f.since);
  if (/^\d{4}-\d{2}-\d{2}$/.test(f.until)) p.set("until", f.until);
  if (f.category && f.category !== "all") p.set("category", f.category);
  if (f.region?.trim()) p.set("region", f.region.trim());
  return p.toString();
}
export const fetchScansOverview = (f: OverviewFilter) => call<ScansOverview>(`/scans?${overviewQuery(f)}`);

/** "No scans yet." / "No scans match these filters." — said differently when a filter is on. */
export function emptyText(f: Pick<OverviewFilter, "outcome" | "query" | "since" | "until">): string {
  return f.outcome !== "all" || f.query.trim() || f.since || f.until ? "No scans match these filters." : "No scans yet.";
}
/** "Showing 50 of 1,635". */
export function shownText(shown: number, total: number): string {
  return `Showing ${shown.toLocaleString("en-US")} of ${total.toLocaleString("en-US")}`;
}

/** Results made in Processing (keyword `processing`), shown in the Manually processed tab of Scan history. */
export interface ProcessingItem {
  item_id: string; keyword: string; title: string; summary: string; created_at: string; payload_json: string | null;
}
export const fetchProcessingHistory = () => call<{ total: number; items: ProcessingItem[] }>("/change-items?keyword=processing&limit=100");
