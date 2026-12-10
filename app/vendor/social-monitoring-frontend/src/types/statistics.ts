export interface StatisticsResponse {

    executive: {

        total_videos:number;

        total_comments:number;

        keyword_videos:number;

        channel_videos:number;

        configured_keywords:number;

        configured_channels:number;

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

            keyword_group: string;

            videos: number;

            comments: number;

        }[];

        channel_distribution: {

            keyword_group: string;

            videos: number;

            comments: number;

        }[];

    }

    content: Record<string, unknown>;

    errors: Record<string, unknown>;

    time: Record<string, unknown>;

}