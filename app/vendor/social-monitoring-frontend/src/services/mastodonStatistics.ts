import api from "./api";

import type { MastodonStatisticsResponse } from "../types/mastodonStatistics";

export interface MastodonStatisticsFilters {

    dateRange: string;

    pipeline: string;

    groupBy: string;

}

export async function getMastodonStatistics(

    filters: MastodonStatisticsFilters

) {

    const response = await api.get<MastodonStatisticsResponse>(

        "/api/platforms/mastodon/statistics",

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
