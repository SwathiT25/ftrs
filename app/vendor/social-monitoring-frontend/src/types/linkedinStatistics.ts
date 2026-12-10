export interface LinkedInStatisticsResponse  {

    executive: {

        total_posts:number;

        configured_keywords:number;

        configured_sources:number;

        healthy_pipelines:number;

        running_pipelines:number;

        failed_pipelines:number;

        configured_pipelines:number;

    };

    pipeline: {

        runs: any[];

        health: any[];

    };

    collection: {
        posts_trend?: { period: string; posts: number }[];


        keyword_distribution: {

            keyword: string;

            posts: number;

        }[];

        source_distribution: {

            keyword: string;

            posts: number;

        }[];

    };

}