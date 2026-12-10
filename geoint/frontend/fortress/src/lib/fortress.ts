/** Fortress regular-scan API client. */
import { errorText } from "./api";
import { OPTIONAL_RESOURCE_HEADER } from "@app/lib/diagnostics";
import type { Marker } from "@app/features/monitoring/marker";

export const OPEN_FORTRESS_SCAN_EVENT = "geoint:open-fortress-scan";

export function openFortressScanProgress(): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(new Event(OPEN_FORTRESS_SCAN_EVENT));
}

export interface FortressSettings {
  enabled: boolean;
  frequency: string;
  weekdays: number[];
  monthday: number;
  schedule_text?: string;
  local_time: string;
  timezone: string;
  location_scope: string;
  acquisition_policy: string;
  ingestion_mode: "auto" | "planet" | "preingested";
  lookback_days: number;
  max_scene_cloud_percent: number;
  min_tile_coverage_percent: number;
  planet_zoom_level: number;
  change_model: string;
  change_threshold: number;
  max_cloud_percent: number;
  min_valid_pixel_percent: number;
  alert_enabled: boolean;
  min_changed_area_percent: number;
  min_changed_area_sq_m: number;
  min_feature_count: number;
  dry_run: boolean;
  planet_api_key_configured?: boolean;
  planet_plan_id_configured?: boolean;
  planet_report_user_configured?: boolean;
}

export interface FortressPlanetValidation {
  valid?: boolean;
  status_code?: number;
  message?: string;
  expires_at?: string | null;
  expiry?: string | null;
  expires?: string | null;
}

export interface FortressScanStatus {
  enabled: boolean;
  local_time: string;
  timezone: string;
  queued_runs: number;
  last_run: Record<string, unknown> | null;
  scheduler: Record<string, unknown> | null;
  current_run: {
    run: Record<string, unknown>;
    items: FortressScanItemProgress[];
  } | null;
  planet_api_key_configured?: boolean;
}

export interface FortressScanPreflightMissing {
  location_id: number;
  location_name: string;
  role: "before" | "after";
  date: string;
  /** Tiles Planet would be asked for if this date is fetched (null when the server could not tell). */
  estimated_tiles?: number | null;
}

export interface FortressScanPreflight {
  ready: boolean;
  missing: FortressScanPreflightMissing[];
  before_date: string | null;
  after_date: string;
  compare_two_dates: boolean;
}

export interface FortressScanItemProgress {
  item_id: string;
  location_id: number;
  location_name: string;
  status: string;
  stage: string;
  progress_percent: number;
  message: string | null;
  error_message: string | null;
  started_at_utc: string | null;
  finished_at_utc: string | null;
}

export interface FortressPreingestSyncStatus {
  job_id: string;
  status: "queued" | "running" | "completed" | "completed_with_errors" | "failed" | string;
  stage: string;
  progress_percent: number;
  selected_location_count?: number | null;
  locations: number;
  imagery: number;
  changes: number;
  features: number;
  message: string | null;
  error: string | null;
  created_at?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
}

export interface FortressPreingestState {
  needs_sync: boolean;
  source_signature?: string;
  historical_imagery: number;
  historical_changes: number;
  latest: FortressPreingestSyncStatus | null;
}

export interface FortressImportPreview {
  import_id: string;
  filename: string;
  rows: Array<Record<string, unknown>>;
  counts: Record<string, number>;
  requires_commit: boolean;
}

export interface FortressLocation {
  location_id: number;
  location_key: string;
  location_name: string;
  active: boolean;
  timezone: string | null;
  source: string | null;
  aoi_id: string | null;
  aoi_version: number | null;
  center_lat: number | null;
  center_lon: number | null;
  radius_m: number | null;
  square_mode: "bounding" | "inscribed" | string | null;
  last_imagery_date: string | null;
  /** "circle" (a point and a radius) or "polygon" (a drawn or uploaded area; ``radius_m`` is then the radius of the circle with the same area). */
  geometry_type?: "circle" | "polygon" | string | null;
  /** The stored outline as a GeoJSON Feature string (the circle's polygon for a circle place). */
  aoi_geojson?: unknown;
  /** What the marker should say: the newest scan that finished completely, and how the newest attempt went. */
  marker?: Marker | null;
  last_scan_date?: string | null;
}

export interface FortressImageryDescriptor {
  imagery_run_id: string;
  acquisition_date: string | null;
  provider: string;
  mosaic_id: number | string | null;
  image_url?: string | null;
  cog_url: string | null;
}

export interface FortressArtifact {
  kind: string;
  url: string;
  bytes: number;
  source?: string;
}

export interface FortressChangeRun {
  change_run_id: string;
  location_id: number;
  before_date: string | null;
  after_date: string | null;
  status: string;
  changed_area_sq_m: number | null;
  changed_area_percent: number | null;
  changed_feature_count?: number | null;
  geojson_path: string | null;
  shapefile_manifest_path: string | null;
  geojson?: GeoJSON.FeatureCollection | null;
  /** Source/model geometry retained for comparison when feedback is primary. */
  model_geojson?: GeoJSON.FeatureCollection | null;
  model_result?: {
    changed_area_sq_m: number | null;
    changed_area_percent: number | null;
    changed_feature_count: number | null;
    geojson: GeoJSON.FeatureCollection | null;
  };
  primary_feedback?: {
    state: "submitted" | "approved" | "none";
    sample_id: string | null;
    reviewed_by: string | null;
    reviewed_at: string | null;
    created_at: string | null;
    decision: string | null;
    area_sq_m: number | null;
    count: number;
  };
  geojson_url?: string | null;
  before: FortressImageryDescriptor | null;
  after: FortressImageryDescriptor | null;
  location_name?: string | null;
  aoi?: {
    center_lat: number | null;
    center_lon: number | null;
    radius_m: number | null;
    geometry: GeoJSON.Feature | null;
    square_geometry: GeoJSON.Feature | null;
  } | null;
  artifacts: FortressArtifact[];
  download_url?: string;
}

async function parse<T>(response: Response): Promise<T> {
  if (!response.ok) {
    throw new Error(errorText(response.status, await response.text().catch(() => "")));
  }
  return (await response.json()) as T;
}

export async function fetchFortressSettings(): Promise<FortressSettings> {
  return parse<FortressSettings>(await fetch("/fortress/settings"));
}

export async function updateFortressSettings(settings: FortressSettings): Promise<FortressSettings> {
  return parse<FortressSettings>(
    await fetch("/fortress/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(settings),
    }),
  );
}

export async function fetchFortressScanStatus(): Promise<FortressScanStatus> {
  // The status endpoint changes every few seconds while workers acquire
  // imagery and run inference.  Do not let the browser or an intermediate
  // proxy reuse an earlier queued/0% response.
  return parse<FortressScanStatus>(
    await fetch("/fortress/scan/status", {
      cache: "no-store",
      headers: { [OPTIONAL_RESOURCE_HEADER]: "true" },
    }),
  );
}

export async function runFortressNow(
  force = false,
  logicalDate?: string,
  locationIds?: number[],
  beforeDate?: string,
  compareTwoDates = false,
  acquireMissing = false,
  password = "",
): Promise<{ run_id: string; status: string }> {
  const started = await parse<{ run_id: string; status: string }>(
    await fetch("/fortress/scan/run-now", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        force,
        logical_date: logicalDate || undefined,
        before_date: compareTwoDates ? beforeDate || undefined : undefined,
        after_date: compareTwoDates ? logicalDate || undefined : undefined,
        compare_two_dates: compareTwoDates,
        acquire_missing: acquireMissing,
        location_ids: locationIds?.length ? locationIds : undefined,
        password,
      }),
    }),
  );
  announceScanStarted();
  return started;
}

/** Tell every screen that shows scan progress that a scan was just queued, so its progress card (and Cancel button) appears at once. */
export const SCAN_STARTED_EVENT = "fortress:scan-started";
export function announceScanStarted(): void {
  if (typeof window !== "undefined") window.dispatchEvent(new Event(SCAN_STARTED_EVENT));
}

export async function preflightFortressScan(options: {
  afterDate: string;
  beforeDate?: string;
  compareTwoDates?: boolean;
  locationIds?: number[];
}): Promise<FortressScanPreflight> {
  return parse<FortressScanPreflight>(
    await fetch("/fortress/scan/preflight", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        after_date: options.afterDate,
        before_date: options.compareTwoDates ? options.beforeDate || undefined : undefined,
        compare_two_dates: Boolean(options.compareTwoDates),
        location_ids: options.locationIds?.length ? options.locationIds : undefined,
      }),
    }),
  );
}

export async function syncFortressPreingested(locationIds?: number[]): Promise<FortressPreingestSyncStatus> {
  const query = new URLSearchParams();
  for (const locationId of locationIds ?? []) query.append("location_ids", String(locationId));
  const suffix = query.toString() ? `?${query.toString()}` : "";
  return parse<FortressPreingestSyncStatus>(
    await fetch(`/fortress/preingest/sync${suffix}`, { method: "POST" }),
  );
}

export async function fetchFortressPreingestStatus(jobId: string): Promise<FortressPreingestSyncStatus> {
  // Progress is persisted by the worker and changes while a fresh deployment
  // is scanning the NAS. Never allow the browser/proxy to reuse the queued
  // 0% response.
  return parse<FortressPreingestSyncStatus>(
    await fetch(`/fortress/preingest/sync/${encodeURIComponent(jobId)}`, { cache: "no-store" }),
  );
}

export async function fetchFortressPreingestState(): Promise<FortressPreingestState> {
  return parse<FortressPreingestState>(
    await fetch("/fortress/preingest/status", { cache: "no-store" }),
  );
}

export async function validateFortressPlanet(): Promise<FortressPlanetValidation> {
  return parse<FortressPlanetValidation>(
    await fetch("/fortress/settings/validate-planet", { method: "POST" }),
  );
}

export async function previewFortressLocations(file: File, createOnly = false): Promise<FortressImportPreview> {
  const form = new FormData();
  form.append("file", file);
  return parse<FortressImportPreview>(
    await fetch(createOnly ? "/fortress/locations/import/create-preview" : "/fortress/locations/import/preview", { method: "POST", body: form }),
  );
}

export async function downloadFortressPlaceTemplate(): Promise<void> {
  const response = await fetch("/fortress/locations/import/template");
  if (!response.ok) throw new Error(errorText(response.status, await response.text().catch(() => "")));
  const blob = await response.blob();
  const name = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") ?? "")?.[1] ?? "places-template.xlsx";
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url; a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export interface FortressImportResult { added: number; changed: number; unchanged: number; skipped: number; skipped_rows?: Array<{ row_number?: number; location_name?: string; error: string }> }

/** The places as a real Excel file (``template``: an empty sheet with an example row and a how-to page). */
export async function downloadFortressPlaces(template = false): Promise<void> {
  const response = await fetch(`/fortress/locations/export${template ? "?template=true" : ""}`);
  if (!response.ok) throw new Error(errorText(response.status, await response.text().catch(() => "")));
  const blob = await response.blob();
  const name = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") ?? "")?.[1] ?? (template ? "places-template.xlsx" : "places.xlsx");
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url; a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export async function commitFortressLocations(importId: string, createOnly = false, password = ""): Promise<FortressImportResult> {
  return parse<FortressImportResult>(
    await fetch(createOnly ? "/fortress/locations/import/create-commit" : "/fortress/locations/import/commit", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ import_id: importId, password }),
    }),
  );
}

export async function deleteOwnFortressLocation(locationId: number): Promise<void> {
  const response = await fetch(`/fortress/locations/${locationId}/mine`, { method: "DELETE" });
  if (!response.ok) throw new Error(errorText(response.status, await response.text().catch(() => "")));
}

export async function updateFortressImport(importId: string, rows: Array<Record<string, unknown>>): Promise<FortressImportPreview> {
  return parse<FortressImportPreview>(
    await fetch(`/fortress/locations/import/${encodeURIComponent(importId)}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ rows }),
    }),
  );
}

export async function fetchFortressLocations(): Promise<FortressLocation[]> {
  return parse<FortressLocation[]>(await fetch("/fortress/locations?active_only=false"));
}

export async function updateFortressLocation(
  locationId: number,
  update: { location_name?: string; active?: boolean; timezone?: string | null },
): Promise<FortressLocation> {
  return parse<FortressLocation>(
    await fetch(`/fortress/locations/${locationId}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(update),
    }),
  );
}

export async function updateFortressAoi(
  locationId: number,
  update: { center_lat: number; center_lon: number; radius_m: number; square_mode: string },
): Promise<FortressLocation> {
  return parse<FortressLocation>(
    await fetch(`/fortress/locations/${locationId}/aoi`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(update),
    }),
  );
}

export async function fetchFortressChangeRun(runId: string): Promise<FortressChangeRun> {
  return parse<FortressChangeRun>(
    await fetch(`/fortress/change-runs/${encodeURIComponent(runId)}`),
  );
}

/** Pause a scan at a safe checkpoint. */
export async function pauseScanRun(runId: string): Promise<{ run_id: string; status: string; pausing: boolean }> {
  return parse(await fetch(`/fortress/scan/runs/${encodeURIComponent(runId)}/pause`, { method: "POST" }));
}

/** Stop a scan at a safe checkpoint; completed work and downloaded tiles are retained for resume. */
export async function cancelScanRun(runId: string): Promise<{ run_id: string; status: string; stopping: boolean }> {
  return parse(await fetch(`/fortress/scan/runs/${encodeURIComponent(runId)}/cancel`, { method: "POST" }));
}

/** Continue a paused or cancelled scan without repeating completed places. */
export async function resumeScanRun(runId: string): Promise<{ run_id: string; status: string; places_left: number }> {
  return parse(await fetch(`/fortress/scan/runs/${encodeURIComponent(runId)}/resume`, { method: "POST" }));
}
