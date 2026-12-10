/** The OSM Border Monitoring page's calls to /fortress/osm-monitor/api, and the shapes they return. */
import { call } from "../../../lib/api";

const B = "/fortress/osm-monitor/api";

export interface Change {
  region: string; type: "node" | "way" | "relation"; osm_id: number; version: number; ts: string; editor: string; uid: string; changeset: string; comment: string; name: string;
  lat: number | null; lon: number | null; tag_changes: string; is_sensitive: number; displacement: number; sensitive: boolean;
}
export interface Alert { id: number; k: string; ts: string; region: string; sev: "high" | "medium" | "low"; rule: string; msg: string; url: string }
export interface Summary { edits: number; editors: number; objects: number; sensitive: number; latest: string | null; monthly: { m: string; n: number }[]; top: { editor: string; n: number }[]; daily: { d: string; n: number }[] }

export type Status = "ok" | "warn" | "fail" | "none" | "info";
export interface Check { id: string; name: string; status: Status; detail: string; hint: string }
export interface RegionHealth {
  status: Status; reason: string; last_run: { ts: string; found: number; new: number; err: string | null } | null; last_ok_hours_ago: number | null;
  edits: number; no_coords: number; no_name: number; latest_edit: string | null; paused: boolean;
}
export interface Health {
  poll_hours: number; regions: Record<string, RegionHealth>;
  overall: { status: Status; headline: string; reasons: string[]; counts: Record<string, number> };
  checks: Check[];
  recent_runs: { run_id: number; status: string; started_at: string | null; finished_at: string | null; rows_in: number; rows_out: number; error: string | null; seconds: number | null;
    stages?: { stage: string; status: string; seconds: number | null; error?: string | null }[] }[];
  collector: { connected: boolean; error: string | null; configured: boolean; paused: boolean; next_run: string | null; last_success: string | null; running: boolean; schedule: string | null;
    failure_streak?: number; retry_at?: string | null; active?: { request_id: number | null; scheduled?: boolean; progress?: string | null; pct?: number | null; stage?: string | null; state: string; since: string | null; options: { hours?: number; quiet?: boolean; resume_of?: number } } | null };
}

export interface Delta { now: number; before: number; diff: number; pct: number | null }
export interface Compare {
  days: number; now_from: string; now_to: string; before_from: string; before_to: string;
  totals: Record<"edits" | "sensitive" | "editors" | "objects" | "new_objects" | "moved", Delta>;
  daily: { offset: number; now_date: string; before_date: string; now: number; before: number }[];
  top_editors: { editor: string; now: number; before: number }[];
  top_tags: { key: string; now: number; before: number; added: number; changed: number; removed: number }[];
  movers: { type: string; osm_id: number; name: string; displacement_m: number; editor: string; ts: string; lat: number | null; lon: number | null }[];
  sensitive: { type: string; osm_id: number; name: string; editor: string; ts: string; hits: string[] }[];
}

export interface TagChange { op: "ADDED" | "CHANGED" | "REMOVED"; key: string; old: string | null; new: string | null }
export interface Version {
  v: number; ts: string; user: string; uid: string; changeset: string; comment: string; visible: boolean; lat: number | null; lon: number | null; tags: Record<string, string>;
  changes: TagChange[]; has_previous: boolean; displacement_m: number | null; hits: string[]; sensitive_keys: string[]; stored_in: string[]; url: string;
}
export interface History {
  kind: "node" | "way" | "relation"; osm_id: number; current_version: number; total_versions: number; shown: number; mode: "full" | "recent"; truncated: boolean; versions: Version[]; url: string;
}

export interface ShapeFeature { type: "Feature"; geometry: { type: "Point" | "LineString" | "Polygon"; coordinates: unknown }; properties: { role: string } }
/** One object as it was at one moment: the raw OSM XML and its shape. */
export interface Snapshot {
  kind: string; osm_id: number; at: string | null; found: boolean; detail: "geom" | "bounds"; note: string | null; version?: number; timestamp?: string; user?: string;
  tags: Record<string, string>; features: ShapeFeature[]; points: number; xml: string; xml_bytes: number; xml_cut: boolean;
}

export interface ChangesetRow { changeset: string; editor: string; uid: string; comment: string; first: string; last: string; edits: number; objects: number; sensitive: number; areas: string; bbox: number[] | null; max_move_m: number; url: string }
export interface EditorRow { editor: string; uid: string; edits: number; objects: number; changesets: number; sensitive: number; first: string; last: string; areas: string; in_window: number; new: boolean; url: string }
export type OsmAction = "create" | "modify" | "delete";
export interface ChangesetObject { action: OsmAction; type: "node" | "way" | "relation"; id: number; version: number; name: string; tag_count: number; lat: number | null; lon: number | null }
/** One changeset from OpenStreetMap: who, editor, comment, size, discussion, the raw osmChange XML, and which of its edits GeoInt stored. */
export interface ChangesetDetail {
  found: boolean; id: number; user: string; uid: string; created_at: string | null; closed_at: string | null; open: boolean; changes_count: number; comments_count: number; bbox: number[] | null;
  tags: Record<string, string>; comment: string; editor: string; source: string; imagery: string; discussion: { user: string; date: string; text: string }[];
  counts: Record<OsmAction, Record<"node" | "way" | "relation", number>>; objects: ChangesetObject[]; total: number; objects_capped: boolean; note: string | null;
  xml: string; xml_bytes: number; xml_cut: boolean; url: string;
  stored: { type: string; osm_id: number; version: number; ts: string; name: string; tag_changes: string; hits: string[]; displacement_m: number | null }[];
}

/** What a detail view in the map panel is about: one OSM object (and the version it was opened at). */
export interface Target { type: "node" | "way" | "relation"; osm_id: number; name?: string; version?: number }

/** `days` = the last N days (0 = all stored); `from` / `to` (YYYY-MM-DD, both included) = a chosen date range, which wins over `days`. */
export interface Filter { region: string; kind: "All" | "Sensitive" | "ADDED" | "CHANGED" | "REMOVED"; q: string; days: number; from?: string; to?: string; sort?: "newest" | "oldest" | "moved" | "editor" | "object" }
const qs = (f: Filter, extra: Record<string, string | number> = {}): string => {
  const p = new URLSearchParams({ region: f.region, kind: f.kind, days: String(f.days), ...Object.fromEntries(Object.entries(extra).map(([k, v]) => [k, String(v)])) });
  if (f.q.trim()) p.set("q", f.q.trim());
  if (f.from) p.set("date_from", f.from);
  if (f.to) p.set("date_to", f.to);
  if (f.sort && f.sort !== "newest") p.set("sort", f.sort);
  return p.toString();
};

/** One page of changes (`limit` at a time from `offset`), in the order `f.sort` asks for (the server orders the whole list, so page 2 continues page 1). */
export const fetchChanges = (f: Filter, limit = 300, offset = 0) => call<Change[]>(`${B}/changes?${qs(f, { limit, ...(offset ? { offset } : {}) })}`);
/** How many changes match the filters in all (the list is loaded a page at a time). */
export const fetchChangeCount = (f: Filter) => call<{ total: number }>(`${B}/changes/count?${qs({ ...f, sort: undefined })}`).then((r) => r.total);
export const fetchSummary = (region: string, days = 0, from = "", to = "") => {
  const p = new URLSearchParams({ region });
  if (days > 0) p.set("days", String(days));
  if (from) p.set("date_from", from);
  if (to) p.set("date_to", to);
  return call<Summary>(`${B}/summary?${p.toString()}`);
};
export const fetchHealth = () => call<Health>(`${B}/health`);
export const fetchAlerts = (limit = 100) => call<Alert[]>(`${B}/alerts?limit=${limit}`);
export const fetchCompare = (region: string, days: number) => call<Compare>(`${B}/compare?region=${encodeURIComponent(region)}&days=${days}`);
export const fetchHistory = (kind: string, id: number, limit = 80) => call<History>(`${B}/object/${kind}/${id}/history?limit=${limit}`);
/** `at` is a UTC time like 2026-01-31T12:00:00Z; leave it out for the object as it is now. */
/** `version` lets the server answer from the database when that version's shape has been read before (instant); otherwise it asks OpenStreetMap and keeps the answer. */
export const fetchSnapshot = (kind: string, id: number, at?: string, version?: number) => {
  const q = new URLSearchParams(); if (at) q.set("at", at); if (version) q.set("v", String(version));
  return call<Snapshot>(`${B}/object/${kind}/${id}/snapshot${q.size ? `?${q}` : ""}`);
};
export const fetchChangesets = (region: string, days: number, q: string, sensitiveOnly: boolean, from = "", to = "") =>
  call<ChangesetRow[]>(`${B}/changesets?${new URLSearchParams({ region, days: String(days), q, sensitive_only: String(sensitiveOnly), ...(from ? { date_from: from } : {}), ...(to ? { date_to: to } : {}) })}`);
export const fetchEditors = (region: string, days: number, q: string, from = "", to = "") => call<EditorRow[]>(`${B}/editors?${new URLSearchParams({ region, days: String(days), q, ...(from ? { date_from: from } : {}), ...(to ? { date_to: to } : {}) })}`);
export const fetchChangeset = (id: string | number) => call<ChangesetDetail>(`${B}/changeset/${id}`);
export const stopScan = () => call<{ result: string }>(`${B}/stop`, { method: "POST", body: "{}" });
/** The raw XML of one exact version (nodes / members and tags) from the OSM API: fast, unlike the dated shape query. */
export interface VersionXml { kind: string; osm_id: number; version: number; found: boolean; note: string | null; xml: string; xml_bytes: number; xml_cut: boolean; nodes?: number; members?: number }
export const fetchVersionXml = (kind: string, id: number, version: number) => call<VersionXml>(`${B}/object/${kind}/${id}/version/${version}`);
export const runScan = (hours?: number) => call<{ started: boolean; already_running: boolean }>(`${B}/run${hours ? `?hours=${hours}` : ""}`, { method: "POST", body: "{}" });
/** Load `days` of history quietly: of every watched area, or only of the named ones (a new area loads itself without re-reading the others). */
export const backfill = (days: number, areaIds: string[] = []) =>
  call<{ started: boolean; already_running: boolean }>(`${B}/backfill?days=${days}${areaIds.map((i) => `&area_id=${encodeURIComponent(i)}`).join("")}`, { method: "POST", body: "{}" });

export type ScheduleMode = "manual" | "daily" | "interval";
export interface ScheduleView { mode: ScheduleMode; times: string[]; every_hours: number | null; chosen: boolean; text: string; default_text: string; paused: boolean; error?: string }
export interface Storage {
  shapes?: number; shape_bytes?: number;
  edits: number; links: number; runs: number; est_bytes: number; avg_row_bytes: number; oldest: string | null; newest: string | null; span_days: number;
  edits_last_30_days: number; edits_per_day_30: number; bytes_per_day_30: number;
  per_area: { area: string; edits: number; est_bytes: number }[]; by_month: { month: string; edits: number }[];
}
export interface Settings { schedule: ScheduleView; retention: { days: number; choices: number[]; last_purge: { at: string; days: number; edits: number; links: number; runs: number } | null }; storage: Storage | null }
export const fetchSettings = () => call<Settings>(`${B}/settings`);
export const saveSettings = (body: { schedule?: { mode: ScheduleMode | "default"; times?: string[]; every_hours?: number }; retention_days?: number }) =>
  call<Settings>(`${B}/settings`, { method: "PUT", body: JSON.stringify(body) });
export const purgeOlder = (days?: number) => call<{ edits: number; links: number; runs: number; days: number }>(`${B}/purge${days ? `?days=${days}` : ""}`, { method: "POST", body: "{}" });
export const testAlert = () => call<{ sent: boolean; email_sent: boolean; email_error: string }>(`${B}/test-alert`, { method: "POST", body: "{}" });
export const clearAlerts = () => call<{ cleared: boolean }>(`${B}/clear-alerts`, { method: "POST", body: "{}" });
export const seedSample = () => call<{ seeded: number; minutes: number }>(`${B}/seed-sample`, { method: "POST", body: "{}" });
export const exportUrl = (f: Filter, what: "csv" | "geojson"): string => `${B}/${what === "csv" ? "export/csv" : "changes.geojson"}?${qs(f, { limit: 100_000 })}`;

/** Fetch a file with the app's own (guarded) fetch, then save it: a plain link would not carry the session in a framed GeoInt. */
export async function downloadFile(url: string, fallbackName: string): Promise<void> {
  const res = await fetch(url, { credentials: "same-origin" });
  if (!res.ok) throw new Error(`Download failed (${res.status})`);
  const m = /filename="?([^";]+)"?/i.exec(res.headers.get("Content-Disposition") ?? "");
  const blob = await res.blob();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = m ? m[1] : fallbackName;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 60_000);
}
