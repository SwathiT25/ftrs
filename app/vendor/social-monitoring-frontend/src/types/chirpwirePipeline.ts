export interface ChirpwirePipelineSummary {

    pipeline_name: string;

    item_type: string;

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

export interface ChirpwireRecentPost {

    hashtag: string | null;

    author_name: string | null;

    title: string | null;

    created_at_utc: string | null;

    url: string | null;

}

export interface ChirpwireTopHashtag {

    hashtag: string;

    posts: number;

}

export interface ChirpwireOverviewResponse {

    executive: {

        total_posts: number;

        unique_posts: number;

        total_hashtags: number;

        total_authors: number;

        last_collection: string | null;

    };

    pipelines: ChirpwirePipelineSummary[];

    recent_posts: ChirpwireRecentPost[];

    top_hashtags: ChirpwireTopHashtag[];

}

export interface ChirpwirePipelineRun {

    run_id: string;

    pipeline_name: string;

    item_type: string;

    started_at: string | null;

    finished_at: string | null;

    duration_seconds: number | null;

    status: string;

    items_loaded: number;

    items_processed: number;

    rows_collected: number;

    rows_inserted: number;

    duplicates_skipped: number;

    warnings: number;

    errors: number;

    error_messages: string[];

    warning_messages: string[];

    created_at: string;

}
