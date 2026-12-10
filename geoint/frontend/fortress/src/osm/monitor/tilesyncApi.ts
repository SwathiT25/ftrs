/**
 * Client for `/fortress/osm/tiles-sync/*` — GeoInt's authenticated proxy to the
 * `osm_liveserver_nas` daily vector-tile replication dashboard (:8094) and read-only snapshots.
 */
import { call } from "../../lib/api";

const B = "/fortress/osm/tiles-sync";

export interface TileSyncStep {
  num: number;
  name: string;
  desc: string;
  status: "pending" | "active" | "completed";
}

export interface TileSyncProgress {
  is_running: boolean;
  completed_count: number;
  total_count: number;
  pipeline_percent: number;
  active_region_id?: string | null;
  active_region_name?: string | null;
  active_stage_text?: string | null;
  active_percent?: number;
  stage_index?: number;
  stage_name?: string;
  pipeline_steps: TileSyncStep[];
}

export interface TileSyncStatus {
  connected: boolean;
  snapshot_mode?: boolean;
  error?: string;
  pipeline_running: boolean;
  cron_enabled: boolean;
  cron_status?: string;
  cron_human_time?: string;
  docker_tileserver?: string;
  tileserver_url?: string | null;
  pipeline_run_start?: string | null;
  pipeline_run_end?: string | null;
  pipeline_duration?: string;
  latest_log?: string | null;
  nas_storage?: { total: string; used: string; free: string; use_pct: string };
  growth_summary?: { prev_total: string; curr_total: string; increment_total: string; increment_bytes: number };
  progress?: TileSyncProgress;
}

export interface TileSyncChangeSummary {
  total_changes: number;
  total_formatted: string;
  created: number;
  modified: number;
  deleted: number;
}

export interface TileSyncRegion {
  id: string;
  name: string;
  status: string;
  local_seq: number | null;
  local_date: string | null;
  remote_seq: number | null;
  remote_date: string | null;
  gap_days: number;
  catchup_range: string;
  catchup_desc: string;
  max_zoom: number;
  prev_size: string;
  increment_size: string;
  current_size: string;
  diff_size: string;
  start_time: string | null;
  end_time: string | null;
  duration: string;
  run_status: string;
  mbtiles_size: string;
  last_modified: string;
  map_url: string | null;
  xray_url: string | null;
  changes: TileSyncChangeSummary | null;
}

export interface TileSyncSequence {
  filename: string;
  is_latest: boolean;
  sequence: string | null;
  label: string;
}

export interface TileSyncFeature {
  id: number | string;
  type: "node" | "way" | "relation";
  action: "created" | "modified" | "deleted";
  version?: number | string;
  changeset?: string | null;
  name: string;
  category: string;
  lat: number | null;
  lon: number | null;
  geometry_coords?: [number, number][] | null;
  old_name?: string | null;
  change_desc?: string;
  tags?: Record<string, string>;
  osm_url?: string;
  in_watched_area?: boolean;
  matched_areas?: string[];
  matched_borders?: string[];
  exact_changes?: {
    version_info?: string;
    editor?: string;
  };
}

export interface TileSyncChangesPayload {
  connected?: boolean;
  snapshot_mode?: boolean;
  error?: string;
  region: string;
  sequence?: string | null;
  analyzed_at?: string;
  summary?: TileSyncChangeSummary;
  categories?: Record<string, { created: number; modified: number; deleted: number; total: number }>;
  diff_file?: { filename: string; size_bytes: number; size_human: string };
  changed_features: TileSyncFeature[];
  watched_hits?: number;
}

export const fetchTileSyncStatus = () => call<TileSyncStatus>(`${B}/status`);
export const fetchTileSyncRegions = () => call<{ connected: boolean; snapshot_mode?: boolean; error?: string; regions: TileSyncRegion[] }>(`${B}/regions`);
export const fetchTileSyncLogs = () => call<{ connected: boolean; log_file: string | null; content: string; error?: string }>(`${B}/logs`);
export const fetchTileSyncSequences = (region: string) => call<{ region: string; sequences: TileSyncSequence[]; connected?: boolean; snapshot_mode?: boolean }>(`${B}/sequences?region=${encodeURIComponent(region)}`);
export const fetchTileSyncChanges = (region = "asia", file = "", border = "") => {
  const p = new URLSearchParams({ region });
  if (file) p.set("file", file);
  if (border) p.set("border", border);
  return call<TileSyncChangesPayload>(`${B}/changes?${p.toString()}`);
};
export const runTileSync = (region = "all") => call<{ success: boolean; message: string; pid?: number }>(`${B}/run?region=${encodeURIComponent(region)}`, { method: "POST", body: "{}" });
export const stopTileSync = () => call<{ success: boolean; message: string }>(`${B}/stop`, { method: "POST", body: "{}" });
export const tileSyncReportCsvUrl = () => `${B}/report.csv`;

export interface TileSyncAutosync {
  enabled: boolean;
  cadence: "daily" | "weekly";
  time_ist: string;
  day_of_week: number;
  region: string;
  cron_expression: string;
  next_run_ist: string | null;
  host_cron_enabled: boolean;
  host_cron_status: string | null;
  host_conflict: boolean;
  last_triggered_at: string | null;
  last_status: string | null;
}

export interface TileSyncAutosyncPatch {
  enabled: boolean;
  cadence: "daily" | "weekly";
  time_ist: string;
  day_of_week: number;
  region: string;
}

export const fetchTileSyncAutosync = () => call<TileSyncAutosync>(`${B}/autosync`);
export const saveTileSyncAutosync = (body: TileSyncAutosyncPatch) =>
  call<TileSyncAutosync>(`${B}/autosync`, { method: "PUT", body: JSON.stringify(body) });
