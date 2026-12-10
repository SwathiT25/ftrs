export interface MastodonStatisticsResponse {

    executive: {

        total_posts_collected: number;

        total_posts_new: number;

        total_api_requests: number;

        pagination_cap_hit_runs: number;

        lock_conflict_runs: number;

        configured_hashtags: number;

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

            pagination_cap_hits: number;

        }[];

        health: {

            status: string;

            total: number;

        }[];

    };

    collection: {
        posts_trend?: { period: string; posts: number }[];


        hashtag_distribution: {

            hashtag: string;

            posts: number;

        }[];

    };

}
