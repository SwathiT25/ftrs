export interface PinterestPipelineSummary {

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

export interface PinterestOverviewResponse {

    executive: {

        total_pins: number;

        unique_pins: number;

        total_keywords: number;

        last_collection: string;

    };

    pipelines: PinterestPipelineSummary[];

}

export interface PinterestKeyword {

    id: number;

    keyword: string;

    enabled: boolean;

}

export interface PinterestHashtag {

    hashtag: string;

    posts: number;

    last_seen: string | null;

}