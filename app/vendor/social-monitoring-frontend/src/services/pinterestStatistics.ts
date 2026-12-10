import api from "./api";

import type { PinterestStatisticsResponse } from "../types/pinterestStatistics";

export interface PinterestStatisticsFilters {

    dateRange: string;

    pipeline: string;

    groupBy: string;

}

export async function getPinterestStatistics(

    filters: PinterestStatisticsFilters

) {

    const response = await api.get<PinterestStatisticsResponse>(

        "/api/platforms/pinterest/statistics",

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
