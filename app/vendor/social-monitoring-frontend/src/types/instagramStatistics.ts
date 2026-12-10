export interface InstagramStatisticsResponse {

    executive: {

        total_posts_collected: number;

        total_comments_scraped: number;

        total_replies_scraped: number;

        configured_hashtags: number;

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

            comments_scraped: number;

            replies_scraped: number;

        }[];

        health: {

            status: string;

            total: number;

        }[];

    };

    collection: {
        posts_trend?: { period: string; posts: number }[];


        item_type_breakdown: {

            item_type: string;

            runs: number;

            items_processed: number;

            posts_collected: number;

            comments_scraped: number;

            replies_scraped: number;

        }[];

    };

}
