// `platform` is kept as a plain string (not a strict union) on purpose: a new
// platform showing up in the API response should not require a frontend type
// change. Per-platform display metadata is looked up separately, with a
// fallback for unknown platform strings (see `utils/platformMeta.tsx`).
export interface PipelineFailure {

    id: string;

    platform: string;

    pipeline_name: string;

    status: string;

    started_at: string;

    finished_at: string | null;

    status_message: string | null;

}
