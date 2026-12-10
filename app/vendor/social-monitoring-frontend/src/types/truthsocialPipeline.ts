export interface TruthSocialPipelineSummary {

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

export interface TruthSocialOverviewResponse {

    executive: {

        total_posts: number;

        total_keywords: number;

        total_authors: number;

        unique_posts: number;

        last_collection: string;

    };

    pipelines: TruthSocialPipelineSummary[];

}


export interface TruthSocialKeyword {

    id: string;

    keyword: string;

    variants: string[];

    enabled: boolean;

}
