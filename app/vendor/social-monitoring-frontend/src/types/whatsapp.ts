export interface WhatsappChannel {

    id: number;

    name: string;

    enabled: boolean;

}

export interface WhatsappPipelineSummary {

    pipeline_name: string;

    status: string;

    started_at: string | null;

    finished_at: string | null;

    duration_seconds: number | null;

    items_loaded: number;

    items_processed?: number;

    duplicates_skipped?: number;

    rows_inserted: number;

    warnings: number;

    errors: number;

}

export interface WhatsappOverviewResponse {

    executive: {

        total_messages: number;

        total_channels: number;

        unique_messages: number;

        last_collection: string;

    };

    pipelines: WhatsappPipelineSummary[];

}

export interface WhatsappStatisticsResponse {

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

        health: {

            status: string;

            total: number;

        }[];

    };

    collection: {

        posts_trend?: { period: string; posts: number }[];
        channel_distribution: {

            keyword: string;

            posts: number;

        }[];

    };

}
