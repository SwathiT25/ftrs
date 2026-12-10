import api from "./api";

import type { TikTokStatisticsResponse } from "../types/tiktokStatistics";

export interface TikTokStatisticsFilters {

    dateRange: string;

    pipeline: string;

    groupBy: string;

}

export async function getTikTokStatistics(

    filters: TikTokStatisticsFilters

) {

    const response = await api.get<TikTokStatisticsResponse>(

        "/api/platforms/tiktok/statistics",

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
