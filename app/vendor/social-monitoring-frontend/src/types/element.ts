export interface ElementPipelineSummary {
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

export interface ElementRecentMessage {
    id: number;
    room_name: string | null;
    username: string | null;
    message_content: string | null;
    message_type: string | null;
    timestamp: string | null;
    element_web_link: string | null;
}

export interface ElementOverviewResponse {
    executive: {
        total_messages: number;
        unique_messages: number;
        total_rooms: number;
        total_senders: number;
        total_media: number;
        last_collection: string | null;
    };
    pipelines: ElementPipelineSummary[];
    recent_messages: ElementRecentMessage[];
    top_rooms: { room: string; messages: number }[];
    top_senders: { sender: string; messages: number }[];
}

export interface ElementRoom {
    id: number;
    room_name: string;
    /** Optional public alias, e.g. "#matrix:matrix.org". */
    room_alias: string | null;
    /** Real Matrix room id, starts with "!". */
    matrix_room_id: string;
    enabled: boolean;
    total_posts?: number | null;
    latest_post?: string | null;
    last_scraped_at?: string | null;
    posts_last_run?: number | null;
}

export interface ElementStatisticsResponse {
    executive: {
        total_messages: number;
        configured_rooms: number;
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
        room_distribution: { room: string; messages: number }[];
        sender_distribution: { sender: string; messages: number }[];
        type_distribution: { type: string; messages: number }[];
    };
}

export interface ElementStatisticsFilters {
    dateRange: string;
    pipeline: string;
    groupBy: string;
}
