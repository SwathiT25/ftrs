import api from "./api";

import type{ StatisticsResponse } from "../types/statistics";

export interface StatisticsFilters {

    dateRange: string;

    pipeline: string;

    groupBy: string;

}

export async function getStatistics(

    filters: StatisticsFilters

) {

    const response = await api.get<StatisticsResponse>(

        "/api/youtube/statistics",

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