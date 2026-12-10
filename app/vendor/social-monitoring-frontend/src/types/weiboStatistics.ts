export interface WeiboStatisticsResponse {

    executive: {

        total_posts_collected: number;

        total_rows_collected: number;

        total_rows_inserted: number;

        total_duplicates_skipped: number;

        configured_keywords: number;

        healthy_pipelines: number;

        partial_pipelines: number;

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

            duplicates_skipped: number;

        }[];

        // 3-state, not the 5-state (Healthy/Running/Skipped/Failed) set
        // most other platforms use -- weibo_pipeline_runs never has a
        // "running" row (the summary is written once, at the end of the
        // run) and has no "skipped" concept either. Values are exactly
        // "Healthy" | "Partial" | "Failed".
        health: {

            status: string;

            total: number;

        }[];

    };

    collection: {

        posts_trend?: { period: string; posts: number }[];

        keyword_distribution: {

            keyword: string;

            posts: number;

        }[];

    };

}
