export interface BaiduVideoPipelineSummary {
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

export interface BaiduVideoRecentVideo {
    keyword: string | null;
    title: string | null;
    source: string | null;
    author: string | null;
    posted_time: string | null;
    collected_time: string | null;
    url: string;
}

export interface BaiduVideoOverviewResponse {
    executive: {
        total_videos: number;
        unique_videos: number;
        total_keywords: number;
        total_authors: number;
        total_sources: number;
        last_collection: string | null;
    };
    pipelines: BaiduVideoPipelineSummary[];
    recent_videos: BaiduVideoRecentVideo[];
    top_keywords: { keyword: string; videos: number }[];
    top_sources: { source: string; videos: number }[];
}

export interface BaiduVideoKeyword {
    id: number;
    keyword: string;
    group: string;
    enabled: boolean;
}

export interface BaiduVideoStatisticsResponse {
    executive: {
        total_videos: number;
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
        posts_trend?: { period: string; posts: number }[];
        keyword_distribution: { keyword: string; videos: number }[];
        source_distribution: { source: string; videos: number }[];
        category_distribution: { category: string; videos: number }[];
    };
}

export interface BaiduVideoStatisticsFilters {
    dateRange: string;
    pipeline: string;
    groupBy: string;
}
