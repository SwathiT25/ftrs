export interface FacebookPipelineSummary {

    pipeline_name: string;

    item_type: string;

    status: string;

    started_at: string | null;

    finished_at: string | null;

    duration_seconds: number | null;

    items_loaded: number;

    items_processed: number;

    rows_collected: number;

    rows_inserted: number;

    duplicates_skipped: number;

    rows_filtered: number;

    api_limit_hit: boolean;

    warnings: number;

    errors: number;

}

export interface FacebookOverviewResponse {

    executive: {

        total_posts: number;

        total_keywords: number;

        total_authors: number;

        unique_posts: number;

        last_collection: string | null;

    };

    pipelines: FacebookPipelineSummary[];

    recent_posts: Record<string, unknown>[];

    top_keywords: Record<string, unknown>[];

}

export interface FacebookPipelineRun {

    run_id: string;

    pipeline_name: string;

    item_type: string;

    started_at: string | null;

    finished_at: string | null;

    duration_seconds: number | null;

    status: string;

    items_loaded: number;

    items_processed: number;

    rows_collected: number;

    rows_inserted: number;

    duplicates_skipped: number;

    rows_filtered: number;

    api_limit_hit: boolean;

    warnings: number;

    warning_summary: Record<string, number>;

    errors: number;

    error_summary: Record<string, number>;

    status_message: string | null;

    created_at: string;

}
