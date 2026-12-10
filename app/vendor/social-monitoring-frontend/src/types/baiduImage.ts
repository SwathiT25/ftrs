export interface BaiduImagePipelineSummary {
    pipeline_name: string;
    status: string;
    started_at: string | null;
    finished_at: string | null;
    duration_seconds: number | null;
    items_loaded: number;
    items_processed: number;
    pages_fetched: number;
    images_collected: number;
    images_inserted: number;
    duplicates_skipped: number;
    blocked_hits: number;
    warnings: number;
    errors: number;
}

export interface BaiduImageRecentImage {
    keyword: string | null;
    category: string | null;
    title: string | null;
    source: string | null;
    posted_time: string | null;
    collected_time: string | null;
    /** Original image URL (falls back to the thumbnail). */
    url: string | null;
    thumb_url: string | null;
    /** Page the image was found on. */
    page_url: string | null;
}

export interface BaiduImageOverviewResponse {
    executive: {
        total_images: number;
        unique_images: number;
        total_keywords: number;
        total_sources: number;
        total_categories: number;
        last_collection: string | null;
        configured_keywords: number;
    };
    pipelines: BaiduImagePipelineSummary[];
    recent_images: BaiduImageRecentImage[];
    top_keywords: { keyword: string; images: number }[];
    top_sources: { source: string; images: number }[];
}

export interface BaiduImageKeyword {
    id: number;
    keyword: string;
    group: string;
    enabled: boolean;
}

export interface BaiduImageStatisticsResponse {
    executive: {
        total_images: number;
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
            images_collected: number;
            images_inserted: number;
        }[];
        health: { status: string; total: number }[];
    };
    collection: {
        posts_trend?: { period: string; posts: number }[];
        keyword_distribution: { keyword: string; images: number }[];
        source_distribution: { source: string; images: number }[];
        category_distribution: { category: string; images: number }[];
    };
}

export interface BaiduImageStatisticsFilters {
    dateRange: string;
    pipeline: string;
    groupBy: string;
}
