import api from "./api";

import type { WeiboStatisticsResponse } from "../types/weiboStatistics";

export interface WeiboStatisticsFilters {

    dateRange: string;

    pipeline: string;

    groupBy: string;

}

export async function getWeiboStatistics(

    filters: WeiboStatisticsFilters

) {

    const response = await api.get<WeiboStatisticsResponse>(

        "/api/platforms/weibo/statistics",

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
