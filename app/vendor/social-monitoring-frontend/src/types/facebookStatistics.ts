export interface FacebookStatisticsResponse {

    executive: {

        total_posts_collected: number;

        total_duplicates_skipped: number;

        total_rows_filtered: number;

        api_limit_hit_runs: number;

        configured_keywords: number;

        configured_profiles: number;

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

            duplicates_skipped: number;

            rows_filtered: number;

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

        profile_distribution: {

            profile: string;

            posts: number;

        }[];

    };

}
