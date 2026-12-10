import api from "./api";

import type { TruthSocialStatisticsResponse } from "../types/truthsocialStatistics";

export interface TruthSocialStatisticsFilters {

    dateRange: string;

    pipeline: string;

    groupBy: string;

}

export async function getTruthSocialStatistics(

    filters: TruthSocialStatisticsFilters

) {

    const response = await api.get<TruthSocialStatisticsResponse>(

        "/api/platforms/truthsocial/statistics",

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
