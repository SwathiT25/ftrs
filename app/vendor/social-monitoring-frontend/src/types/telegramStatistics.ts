export interface TelegramStatisticsResponse {
    executive: {
        total_posts: number;
        total_channels: number;
        configured_channels: number;
        healthy_pipelines: number;
        running_pipelines: number;
        failed_pipelines: number;
        configured_pipelines: number;
    };
    pipeline: {
        runs: any[];
        health: { status: string; total: number }[];
    };
    collection: {
        posts_trend?: { period: string; posts: number }[];

        channel_distribution: {
            keyword: string;
            posts: number;
        }[];
        language_distribution: {
            keyword: string;
            posts: number;
        }[];
    };
}
