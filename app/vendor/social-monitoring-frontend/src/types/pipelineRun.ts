export interface PipelineRun {

    pipeline_name: string;

    started_at: string;

    finished_at: string;

    duration_seconds: number;

    status: string;

    items_loaded: number;

    items_processed: number;

    rows_collected: number;

    rows_inserted: number;

    duplicates_skipped: number;

    video_metadata_upserted: number;

    warnings: number;

    errors: number;

    status_message: string;

}