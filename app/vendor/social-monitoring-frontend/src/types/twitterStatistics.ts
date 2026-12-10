export interface TwitterStatisticsResponse {

    executive: {

        total_tweets_collected: number;

        total_tweets_scraped: number;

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

            tweets_scraped: number;

        }[];

        health: {

            status: string;

            total: number;

        }[];

    };

    collection: {
        posts_trend?: { period: string; posts: number }[];


        top_profiles: {

            username: string;

            runs: number;

            items_processed: number;

            tweets_collected: number;

            tweets_scraped: number;

        }[];

    };

}