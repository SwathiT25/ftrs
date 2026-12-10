import api from "./api";

import type { RedditStatisticsResponse } from "../types/redditStatistics";

export interface RedditStatisticsFilters {

    dateRange: string;

    pipeline: string;

    groupBy: string;

}

export async function getRedditStatistics(

    filters: RedditStatisticsFilters

) {

    const response = await api.get<RedditStatisticsResponse>(

        "/api/platforms/reddit/statistics",

        {

            params: {

                date_range: filters.dateRange,

                pipeline: filters.pipeline,

                group_by: filters.groupBy,

            },

        }

    );

    return response.data;

}
