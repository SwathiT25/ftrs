export interface PipelineSummary {

    pipeline_name: string;

    last_run: string;

    status: string;

    duration_seconds: number;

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