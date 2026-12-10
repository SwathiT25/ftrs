export interface WechatPipelineSummary {
    run_id?: string | null;
    pipeline_name: string;
    scraper_name?: string;
    item_type?: string;
    status: string;
    started_at: string | null;
    finished_at: string | null;
    duration_seconds: number | null;
    items_loaded: number;
    items_processed: number;
    rows_collected: number;
    rows_inserted: number;
    duplicates_skipped: number;
    warnings: number;
    errors: number;
    status_message?: string | null;
    error_message?: string | null;
}

export interface WechatOverviewResponse {
    executive: {
        total_posts: number;
        unique_posts: number;
        total_keywords: number;
        total_accounts: number;
        last_collection: string | null;
        configured_keywords: number;
        configured_pipelines: number;
        healthy_pipelines: number;
        failed_pipelines: number;
    };
    pipelines: WechatPipelineSummary[];
    latest_pipeline: WechatPipelineSummary | null;
}

export interface WechatKeyword {
    id: number;
    keyword: string;
    enabled: boolean;
    total_posts?: number | null;
    latest_post?: string | null;
    last_scraped_at?: string | null;
    posts_last_run?: number | null;
}

export interface WechatStatisticsResponse {
    executive: {
        total_posts_collected: number;
        configured_keywords: number;
        healthy_pipelines: number;
        running_pipelines: number;
        failed_pipelines: number;
        configured_pipelines: number;
    };
    pipeline: {
        health: { status: string; total: number }[];
        runs?: {
            run_date: string;
            runs: number;
            items_processed: number;
            rows_collected: number;
            rows_inserted: number;
            duplicates_skipped: number;
        }[];
    };
    collection: {
        posts_trend?: { period: string; posts: number }[];
        keyword_distribution: { keyword: string; posts: number }[];
        account_distribution: { account: string; posts: number }[];
    };
}

export interface WechatStatisticsFilters {
    dateRange: string;
    pipeline: string;
    groupBy: string;
}
