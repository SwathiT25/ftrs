import api from "./api";

import type { LinkedInStatisticsResponse } from "../types/linkedinStatistics";

export interface LinkedInStatisticsFilters {

    dateRange: string;

    pipeline: string;

    groupBy: string;

}

export async function getSnapchatStatistics(

    filters: LinkedInStatisticsFilters

) {

    const response = await api.get<LinkedInStatisticsResponse>(

        "/api/platforms/snapchat/statistics",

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