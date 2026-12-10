import api from "./api";
import type { TwitterStatisticsResponse } from "../types/twitterStatistics";

export interface TwitterStatisticsFilters {

    dateRange: string;

    pipeline: string;

    groupBy: string;

}

export async function getTwitterStatistics(
    filters: TwitterStatisticsFilters
): Promise<TwitterStatisticsResponse> {

    const { data } = await api.get<TwitterStatisticsResponse>(
        "/api/platforms/twitter/statistics",
        {
            params: {
                date_range: filters.dateRange,
                pipeline: filters.pipeline,
                group_by: filters.groupBy,
            },
        }
    );

    return data;

}