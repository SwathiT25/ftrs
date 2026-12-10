import api from "./api";

import type { InstagramStatisticsResponse } from "../types/instagramStatistics";

export interface InstagramStatisticsFilters {

    dateRange: string;

    pipeline: string;

    groupBy: string;

}

// Unlike statisticsService.ts (YouTube) / linkedinStatistics.ts, which call
// raw axios against a hardcoded "http://localhost:8000" with no "/api"
// prefix, this uses the shared `api` instance — Instagram's backend
// statistics route is correctly registered under "/api", so there's no
// need to bypass it.
export async function getInstagramStatistics(

    filters: InstagramStatisticsFilters

) {

    const response = await api.get<InstagramStatisticsResponse>(

        "/api/platforms/instagram/statistics",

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
