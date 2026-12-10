import type { Feature, FeatureCollection, MultiPolygon, Polygon } from "geojson";

/** What there is to look at for one part of a result. "none" is an answer (nothing happened); "not_stored" means it existed but was not kept. */
export type PartState = "found" | "none" | "unavailable" | "not_stored" | "unknown";

export interface ImageryRef {
  date: string | null;
  mosaic_id: number | string | null;
  image_url: string | null;
  world_file_url: string | null;
  kind: "artifact" | "mosaic" | "none";
  /** Where to ask how this picture can be shown as map tiles (a comparison's picture); the whole picture is the way back. */
  tiles_info_url?: string | null;
}

export interface ReviewManifest {
  key: { kind: "run" | "output" | "analysis"; change_run_id?: string | null; file_id?: string; analysis_id?: string };
  location: { id: number | null; name: string | null; center_lat: number | null; center_lon: number | null; radius_m: number | null; area: unknown };
  dates: { before: string | null; after: string | null };
  model: { name: string | null; threshold: number | null };
  imagery: { before: ImageryRef; after: ImageryRef };
  change: {
    state: PartState; source: "database" | "file" | "none"; count: number; area_sq_m: number | null; percent: number | null;
    valid_area_sq_m: number | null; total_area_sq_m: number | null; geojson: FeatureCollection;
  };
  cloud: {
    state: PartState; scenario: string | null; quality: string | null;
    before_percent: number | null; after_percent: number | null;
    before: FeatureCollection; after: FeatureCollection;
    before_feedback?: { sample_id: string | null; approved_by: string | null; approved_at: string | null } | null;
    after_feedback?: { sample_id: string | null; approved_by: string | null; approved_at: string | null } | null;
  };
  /**
   * Snow, the second preprocess model beside cloud: how much of each picture is snow and its outlines (read-only, never edited). Its pixels, like the
   * cloud's, are taken out of the change result. Absent on a result stored before snow detection existed.
   */
  snow?: {
    state: PartState;
    before_percent: number | null; after_percent: number | null;
    before: FeatureCollection; after: FeatureCollection;
  };
  /** Latest admin-approved feedback, used as the primary geometry while model output stays immutable. */
  correction: { state: "approved" | "none"; sample_id: string | null; reviewed_by: string | null; reviewed_at: string | null; approved_by?: string | null; approved_at?: string | null; created_at: string | null; decision: string | null; area_sq_m: number | null; count: number; geojson: FeatureCollection };
  status: string | null;
  download_url: string | null;
  /** Present for a temporary comparison: it is deleted at `expires_at`; corrections submitted from the viewer are kept. */
  temporary?: { analysis_id: string; expires_at: string | null };
  samples: { count: number; mine: { sample_id: string; decision: string; created_at: string } | null; mine_by_part?: Record<string, { sample_id: string; decision: string; created_at: string }> };
}

/** A scan result ("run"), an assistant result ("output"), or a TEMPORARY comparison from Processing -> Change detection ("analysis"). */
export type ReviewKey = { kind: "run"; changeRunId: string } | { kind: "output"; fileId: string } | { kind: "analysis"; analysisId: string };

/** What the editor is working on. */
export type EditTarget = "change" | "cloudBefore" | "cloudAfter";

export type PartLoad = "idle" | "loading" | "done" | "missing" | "error";
export type AreaGeometry = Polygon | MultiPolygon;
export type AreaFeature = Feature<AreaGeometry>;

/** One polygon in the editor: what it is now, and what the model drew (nothing for a polygon the person added). */
export interface EditFeature {
  id: string;
  origin: "model" | "user";
  status: "kept" | "edited" | "deleted" | "added";
  geometry: AreaGeometry;
  original: AreaGeometry | null;
  originalLabelId: string | null;
  properties: Record<string, unknown>;
}

export interface EditOp { op: string; id?: string; at: number; detail?: Record<string, unknown> }

export type SampleDecision = "accepted" | "corrected" | "no_change";

export interface SampleBody {
  edit_lock_token: string;
  idempotency_key: string;
  source_kind: "alert" | "assistant" | "timeline" | "other";
  change_run_id: string | null;
  file_id: string | null;
  location_id: number | null;
  location_name: string | null;
  before_date: string | null;
  after_date: string | null;
  model: string | null;
  threshold: number | null;
  before_mosaic_id: string | null;
  after_mosaic_id: string | null;
  decision: SampleDecision;
  /** What this corrects: the change outlines, or the cloud outline of one picture. */
  kind: "change" | "cloud";
  side: "before" | "after" | null;
  features: Array<{ feature_id: string; origin: "model" | "user"; status: EditFeature["status"]; geometry: AreaGeometry | null; original_geometry: AreaGeometry | null; label_id: string | null; label: string | null; color: string | null; properties: Record<string, unknown> }>;
  ops: EditOp[];
  note: string;
  client: Record<string, unknown>;
}
