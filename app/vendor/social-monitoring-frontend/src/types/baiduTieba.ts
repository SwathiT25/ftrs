export interface BaiduTiebaPipelineSummary {
    pipeline_name: string;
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
}

export interface BaiduTiebaRecentPost {
    keyword: string | null;
    title: string | null;
    forum: string | null;
    author_name: string | null;
    created_at_utc: string | null;
    url: string;
}

export interface BaiduTiebaOverviewResponse {
    executive: {
        total_posts: number;
        unique_posts: number;
        total_keywords: number;
        total_authors: number;
        total_forums: number;
        last_collection: string | null;
    };
    pipelines: BaiduTiebaPipelineSummary[];
    recent_posts: BaiduTiebaRecentPost[];
    top_keywords: { keyword: string; posts: number }[];
    top_forums: { forum: string; posts: number }[];
}

export interface BaiduTiebaKeyword {
    id: number;
    keyword: string;
    group: string;
    enabled: boolean;
}

export interface BaiduTiebaStatisticsResponse {
    executive: {
        total_posts: number;
        configured_keywords: number;
        healthy_pipelines: number;
        running_pipelines: number;
        failed_pipelines: number;
        configured_pipelines: number;
    };
    pipeline: {
        runs: {
            run_date: string;
            runs: number;
            items_processed: number;
            rows_collected: number;
            rows_inserted: number;
        }[];
        health: { status: string; total: number }[];
    };
    collection: {
        keyword_distribution: { keyword: string; posts: number }[];
        posts_trend?: { period: string; posts: number }[];
        forum_distribution: { forum: string; posts: number }[];
        category_distribution: { category: string; posts: number }[];
    };
}

export interface BaiduTiebaStatisticsFilters {
    dateRange: string;
    pipeline: string;
    groupBy: string;
}
