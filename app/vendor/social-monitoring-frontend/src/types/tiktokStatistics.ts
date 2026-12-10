export interface TikTokStatisticsResponse {

    executive: {

        total_posts_collected: number;

        total_posts_new: number;

        total_api_requests: number;

        total_duplicates_skipped: number;

        lock_conflict_runs: number;

        token_missing_runs: number;

        systemic_abort_runs: number;

        configured_keywords: number;

        healthy_pipelines: number;

        running_pipelines: number;

        skipped_pipelines: number;

        failed_pipelines: number;

        configured_pipelines: number;

    };

    pipeline: {

        runs: {

            run_date: string;

            runs: number;

            items_processed: number;

            api_requests_made: number;

            posts_new: number;

            duplicates_skipped: number;

        }[];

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
