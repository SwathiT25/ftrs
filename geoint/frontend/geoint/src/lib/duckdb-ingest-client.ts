/**
 * Client for the NAS -> DuckDB ingestion endpoints
 * (`backend/geoint_server/geoint_server/app/duckdb_ingest.py`) backing
 * "Add Data -> Databases -> DuckDB -> Ingest Data".
 */

/**
 * Resolve the sidecar base URL the same way `mosaic-timeline.ts` and
 * `cd-outputs-client.ts` do. Duplicated rather than imported -- see those
 * modules' own comments on why (no shared export for this today, and it's
 * small enough not to be worth one).
 */
function resolveSidecarBaseUrl(): string {
  if (typeof window === "undefined" || !window.location) return "http://127.0.0.1:8765";
  const { protocol, hostname, origin } = window.location;
  const isTauri = protocol === "tauri:" || hostname === "tauri.localhost";
  if (isTauri) return "http://127.0.0.1:8765";
  return `${origin}/sidecar`;
}

async function fetchJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${resolveSidecarBaseUrl()}${path}`, init);
  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as { detail?: unknown } | null;
    throw new Error(typeof body?.detail === "string" ? body.detail : `HTTP ${response.status}`);
  }
  return (await response.json()) as T;
}

export type IngestDataset = "mosaics" | "annotations";

export interface DuckDbIngestDatasetInfo {
  db_file: string;
  /** This dataset's own NAS mount -- annotations reads a different share
   * from mosaics, so each is available independently. */
  nas_mount: string;
  nas_mount_available: boolean;
  /** Non-empty for datasets (currently only `annotations`) that should
   * default to -- and, per `fixed_root`, lock the picker to -- a fixed
   * subpath rather than starting the user at the mount root. */
  default_root: string;
  /** When true, the UI shouldn't offer folder browsing at all: just show
   * `default_root` read-only and let the user run the ingest directly. */
  fixed_root: boolean;
}

export interface DuckDbIngestStatus {
  available: boolean;
  module_available: boolean;
  module_error: string | null;
  /** @deprecated mirrors datasets.mosaics for older callers -- read
   * `datasets[dataset]` instead, since annotations has its own mount. */
  nas_mount: string;
  nas_mount_available: boolean;
  db_dir: string;
  db_files_present: Record<IngestDataset, boolean>;
  datasets: Record<IngestDataset, DuckDbIngestDatasetInfo>;
}

export function fetchDuckDbIngestStatus(): Promise<DuckDbIngestStatus> {
  return fetchJson<DuckDbIngestStatus>("/duckdb-ingest/status");
}

export interface DuckDbIngestBrowseResult {
  path: string;
  directories: string[];
}

/** List subdirectories at `path` (relative to `dataset`'s own NAS mount
 * root; "" = that mount's root) -- annotations browses a different NAS
 * share than mosaics. */
export function browseDuckDbIngestNas(
  path: string,
  dataset: IngestDataset,
): Promise<DuckDbIngestBrowseResult> {
  return fetchJson<DuckDbIngestBrowseResult>(
    `/duckdb-ingest/browse?path=${encodeURIComponent(path)}&dataset=${encodeURIComponent(dataset)}`,
  );
}

export interface DuckDbIngestJob {
  id: string;
  dataset: IngestDataset;
  status: "running" | "succeeded" | "failed";
  messages: string[];
  result: {
    scanned: number;
    inserted: number;
    /** Number of candidate rows found during a dry-run; zero for real runs. */
    would_insert: number;
    skipped_existing: number;
    errors: string[];
    summary: string;
  } | null;
  error: string | null;
}

export async function startDuckDbIngest(
  dataset: IngestDataset,
  nasRoot: string,
  dryRun: boolean,
): Promise<{ id: string; status: string }> {
  return fetchJson("/duckdb-ingest/run", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ dataset, nas_root: nasRoot, dry_run: dryRun }),
  });
}

export function fetchDuckDbIngestJob(jobId: string): Promise<DuckDbIngestJob> {
  return fetchJson<DuckDbIngestJob>(`/duckdb-ingest/jobs/${encodeURIComponent(jobId)}`);
}

/** Terminal job statuses -- matches the `RUNNING_JOB_STATUSES`-style idiom
 * `ConversionDialog.tsx` uses for its own submit-then-poll jobs. */
export const RUNNING_INGEST_JOB_STATUSES: ReadonlySet<DuckDbIngestJob["status"]> = new Set([
  "running",
]);
