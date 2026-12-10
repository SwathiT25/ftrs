export interface TelegramPipelineSummary {
    pipeline_name: string;
    status: string;
    started_at: string | null;
    finished_at: string | null;
    duration_seconds: number;
    items_loaded?: number;
    items_processed?: number;
    rows_inserted?: number;
    duplicates_skipped?: number;
    warnings?: number;
    errors?: number;
}

export interface TelegramRecentPost {
    channel_name: string;
    channel_id?: string;
    message_id: string;
    text: string | null;
    title: string;
    created_at_utc: string | null;
    scraped_at: string | null;
    reaction_count_hint?: number;
    comment_count_hint?: number;
    url: string;
}

export interface TelegramTopChannel {
    channel_name: string;
    posts: number;
    views: number;
    forwards: number;
}

export interface TelegramOverviewResponse {
    executive: {
        total_posts: number;
        total_channels: number;
        total_views: number;
        total_forwards: number;
        last_collection: string | null;
    };
    recent_posts: TelegramRecentPost[];
    top_channels: TelegramTopChannel[];
    pipelines: TelegramPipelineSummary[];
}

export interface TelegramChannel {
    id: number;
    name: string;
    url: string;
    channel_id: string;
    enabled: boolean;
}
