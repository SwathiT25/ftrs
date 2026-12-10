import { call } from "./api";

export type IngestStatus = "ingested" | "unavailable" | "failed";
export interface IngestItem { location_id: number; location_name: string; status: IngestStatus; message: string | null }
export interface IngestCheck {
  check_id: string; checked_date: string; trigger: "auto" | "manual"; status: "running" | "completed" | "completed_with_errors" | "failed" | "cancelled";
  started_at_utc: string | null; finished_at_utc: string | null; total_places: number; missing_places: number; ingested_places: number;
  unavailable_places: number; failed_places: number; message: string | null; started_by: string | null; scope?: string | null; progress_percent?: number | null; stage?: string | null; items?: IngestItem[];
}
export interface IngestState {
  enabled: boolean; local_time: string; timezone: string; will_check_day: string; running: boolean; 
  last: IngestCheck | null; recent: IngestCheck[];
}

export const getIngest = () => call<IngestState>("/fortress/ingest/status");
export const setIngestAuto = (enabled: boolean, password = "", local_time?: string) => call<IngestState>("/fortress/ingest/auto", { method: "POST", body: JSON.stringify({ enabled, password, local_time }) });
export const runIngestNow = (date?: string, location_ids?: number[]) => call<{ check_id: string; status: string }>("/fortress/ingest/run-now", { method: "POST", body: JSON.stringify({ date, location_ids }) });
export const cancelIngest = () => call<{ check_id: string; status: string }>("/fortress/ingest/cancel", { method: "POST" });
