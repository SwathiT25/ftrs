export interface MastodonPipelineSummary {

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

    posts_stored_total: number | null;

    warnings: number;

    errors: number;

}

export interface MastodonOverviewResponse {

    executive: {

        total_posts: number;

        total_hashtags: number;

        total_authors: number;

        unique_posts: number;

        last_collection: string | null;

    };

    pipelines: MastodonPipelineSummary[];

    recent_posts: Record<string, unknown>[];

    top_hashtags: Record<string, unknown>[];

}

export interface MastodonPipelineRun {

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

    rate_limit_remaining: number | null;

    rate_limit_reset_at: string | null;

    pagination_cap_hits: number;

    posts_new: number;

    posts_stored_total: number | null;

    lock_conflict: boolean;

    lock_stale_cleared: boolean;

    config_valid: boolean;

    warnings: number;

    warning_summary: Record<string, number>;

    errors: number;

    error_summary: Record<string, number>;

    status_message: string | null;

    created_at: string;

}
