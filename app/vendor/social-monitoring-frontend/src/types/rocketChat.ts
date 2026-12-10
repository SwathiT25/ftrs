export interface RocketChatPipelineSummary {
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

export interface RocketChatRecentMessage {
    message_id: string;
    channel_name: string | null;
    sender: string | null;
    text: string | null;
    posted_at: string | null;
    url: string | null;
}

export interface RocketChatOverviewResponse {
    executive: {
        total_messages: number;
        unique_messages: number;
        total_channels: number;
        total_senders: number;
        total_attachments: number;
        last_collection: string | null;
    };
    pipelines: RocketChatPipelineSummary[];
    recent_messages: RocketChatRecentMessage[];
    top_channels: { channel: string; messages: number }[];
    top_senders: { sender: string; messages: number }[];
}

export interface RocketChatChannel {
    id: number;
    /** Channel name, e.g. "121talk". */
    name: string;
    /** Rocket.Chat room id (the "rid"), e.g. "WaDBWPboXQsuvmDYd". */
    channel_id: string;
    enabled: boolean;
    total_posts?: number | null;
    latest_post?: string | null;
    last_scraped_at?: string | null;
    posts_last_run?: number | null;
}

export interface RocketChatStatisticsResponse {
    executive: {
        total_messages: number;
        configured_channels: number;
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
        posts_trend: { period: string; posts: number }[];
        channel_distribution: { channel: string; messages: number }[];
        sender_distribution: { sender: string; messages: number }[];
        type_distribution: { type: string; messages: number }[];
    };
}

export interface RocketChatStatisticsFilters {
    dateRange: string;
    pipeline: string;
    groupBy: string;
}
