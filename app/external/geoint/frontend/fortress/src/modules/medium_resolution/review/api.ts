import { call } from "../../../lib/api";
import type { ReviewKey, ReviewManifest, SampleBody } from "./types";

export const fetchManifest = (key: ReviewKey) =>
  call<ReviewManifest>(
    key.kind === "run" ? `/fortress/review/runs/${encodeURIComponent(key.changeRunId)}`
    : key.kind === "analysis" ? `/fortress/analysis/${encodeURIComponent(key.analysisId)}/review`
    : `/fortress/review/outputs/${encodeURIComponent(key.fileId)}`);

export const submitSample = (body: SampleBody) =>
  call<{ sample_id: string; duplicate: boolean; decision: string; counts: Record<string, number>; iou_model_vs_final: number | null }>("/fortress/review/samples", { method: "POST", body: JSON.stringify(body) });

export interface SampleSummary {
  sample_id: string; created_at: string | null; updated_at?: string | null; username: string | null; source_kind: string | null; change_run_id: string | null; file_id: string | null;
  location_id: number | null; location_name: string | null; before_date: string | null; after_date: string | null; decision: string;
  n_model: number; n_kept: number; n_edited: number; n_deleted: number; n_added: number; model_area_sq_m: number | null; final_area_sq_m: number | null;
  iou_model_vs_final: number | null; note: string | null; review_status: string; reviewed_by: string | null; reviewed_at: string | null;
  kind?: "change" | "cloud"; side?: "before" | "after" | null;
}
export interface SampleFeatureDetail {
  feature_id: string; origin: "model" | "user"; status: "kept" | "edited" | "deleted" | "added";
  area_sq_m: number | null; geometry: unknown; original_geometry: unknown; properties: Record<string, unknown>;
  label?: string | null; color?: string | null;
  admin_updated?: boolean; admin_updated_by?: string | null; admin_updated_at?: string | null;
}
export interface SampleDetail extends SampleSummary {
  original_geojson: unknown; final_geojson: unknown; ops: unknown[]; client: Record<string, unknown>; features: SampleFeatureDetail[];
}
export const listMySamples = () => call<{ items: SampleSummary[]; total: number }>("/fortress/review/samples");
export const listAllSamples = (q: { username?: string; decision?: string; limit?: number; offset?: number } = {}) => {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(q)) if (v !== undefined && v !== "") p.set(k, String(v));
  return call<{ items: SampleSummary[]; total: number; by_decision: Record<string, number> }>(`/fortress/review/admin/samples?${p}`);
};
export const setSampleStatus = (id: string, status: "approved" | "rejected" | "submitted", editLockToken: string) =>
  call<{ sample_id: string; review_status: string }>(`/fortress/review/admin/samples/${encodeURIComponent(id)}/status`, { method: "POST", body: JSON.stringify({ status, edit_lock_token: editLockToken }) });
export const getSampleDetail = (id: string) => call<SampleDetail>(`/fortress/review/admin/samples/${encodeURIComponent(id)}`);
export const deleteSavedAnnotations = (sampleId: string, featureIds: string[], editLockToken: string) =>
  call<{ sample_id: string; deleted_count: number; feature_ids: string[]; review_status: string }>(`/fortress/review/admin/samples/${encodeURIComponent(sampleId)}/annotations/delete`, { method: "POST", body: JSON.stringify({ feature_ids: featureIds, edit_lock_token: editLockToken }) });
export const restoreSavedAnnotation = (sampleId: string, featureId: string, editLockToken: string) =>
  call<{ sample_id: string; restored_count: number; feature_ids: string[]; review_status: string }>(`/fortress/review/admin/samples/${encodeURIComponent(sampleId)}/annotations/restore`, { method: "POST", body: JSON.stringify({ feature_ids: [featureId], edit_lock_token: editLockToken }) });
export const updateSavedAnnotations = (
  sampleId: string,
  features: Array<{ feature_id: string; geometry?: unknown; label_id?: string }>,
  editLockToken: string,
  additions: Array<{ geometry: unknown; label_id?: string | null }> = [],
) => call<{ sample_id: string; updated_count: number; created_count: number; feature_ids: string[]; review_status: string }>(
  `/fortress/review/admin/samples/${encodeURIComponent(sampleId)}/annotations`,
  { method: "PUT", body: JSON.stringify({ features, additions, edit_lock_token: editLockToken }) },
);
export const SAMPLES_EXPORT_URL = "/fortress/review/admin/samples/export";
