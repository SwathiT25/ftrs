export interface LinkedinPipelineSummary {

    pipeline_name: string;

    status: string;

    started_at: string | null;

    finished_at: string | null;

    duration_seconds: number | null;

    urls_discovered: number;

    urls_fetched: number;

    items_loaded: number;

    rows_inserted: number;

    warnings: number;

    errors: number;

}

export interface LinkedinOverviewResponse {

    executive: {

        total_posts: number;

        total_keywords: number;

        total_authors: number;

        unique_posts: number;

        last_collection: string;

    };

    pipelines: LinkedinPipelineSummary[];

}


export interface LinkedinSource {

    id: number;

    name: string;

    url: string;

    enabled: boolean;

}