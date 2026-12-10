export interface DiscordPipelineSummary {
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
    rows_filtered?: number;
    warnings: number;
    errors: number;
    status_message?: string | null;
}

export interface DiscordOverviewResponse {
    executive: {
        configured_keywords: number;
        configured_pipelines: number;
        healthy_pipelines: number;
        failed_pipelines: number;
    };
    pipelines: DiscordPipelineSummary[];
    latest_pipeline: DiscordPipelineSummary | null;
}

export interface DiscordKeyword {
    id: number;
    keyword: string;
    group: string;
    enabled: boolean;
}

export interface DiscordStatisticsResponse {
    executive: {
        total_messages: number;
        matched_messages: number;
        configured_keywords: number;
        healthy_pipelines: number;
        running_pipelines: number;
        failed_pipelines: number;
        configured_pipelines: number;
    };
    pipeline: {
        health: { status: string; total: number }[];
    };
    collection: {
        posts_trend?: { period: string; posts: number }[];
        keyword_distribution: { keyword: string; messages: number }[];
        server_distribution: { server: string; messages: number }[];
        channel_distribution: { channel: string; messages: number }[];
        category_distribution: { category: string; messages: number }[];
    };
}

export interface DiscordStatisticsFilters {
    dateRange: string;
    pipeline: string;
    groupBy: string;
}
