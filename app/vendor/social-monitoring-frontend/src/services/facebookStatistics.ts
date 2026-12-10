import api from "./api";

import type { FacebookStatisticsResponse } from "../types/facebookStatistics";

export interface FacebookStatisticsFilters {

    dateRange: string;

    pipeline: string;

    groupBy: string;

}

export async function getFacebookStatistics(

    filters: FacebookStatisticsFilters

) {

    const response = await api.get<FacebookStatisticsResponse>(

        "/api/platforms/facebook/statistics",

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
