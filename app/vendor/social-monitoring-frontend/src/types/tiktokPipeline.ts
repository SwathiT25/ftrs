export interface TikTokPipelineSummary {

    pipeline_name: string;

    item_type: string;

    status: string;

    started_at: string | null;

    finished_at: string | null;

    duration_seconds: number | null;

    items_enabled_total: number;

    items_in_batch: number;

    items_processed: number;

    api_requests_made: number;

    posts_new: number;

    duplicates_skipped: number;

    posts_stored_total: number | null;

    warnings: number;

    errors: number;

}

export interface TikTokOverviewResponse {

    executive: {

        total_posts: number;

        total_keywords: number;

        total_authors: number;

        unique_posts: number;

        last_collection: string | null;

    };

    pipelines: TikTokPipelineSummary[];

    recent_posts: Record<string, unknown>[];

    top_keywords: Record<string, unknown>[];

}

export interface TikTokPipelineRun {

    run_id: string;

    pipeline_name: string;

    item_type: string;

    started_at: string | null;

    finished_at: string | null;

    duration_seconds: number | null;

    status: string;

    items_enabled_total: number;

    items_in_batch: number;

    items_processed: number;

    api_requests_made: number;

    posts_new: number;

    duplicates_skipped: number;

    posts_stored_total: number | null;

    lock_conflict: boolean;

    config_valid: boolean;

    token_missing: boolean;

    aborted_due_to_systemic_error: boolean;

    warnings: number;

    warning_summary: Record<string, number>;

    errors: number;

    error_summary: Record<string, number>;

    run_settings: Record<string, unknown>;

    status_message: string | null;

    created_at: string;

}
