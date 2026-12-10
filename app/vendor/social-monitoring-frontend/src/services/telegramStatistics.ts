import api from "./api";
import type { TelegramStatisticsResponse } from "../types/telegramStatistics";

export interface TelegramStatisticsFilters {
    dateRange: string;
    pipeline: string;
    groupBy: string;
}

export async function getTelegramStatistics(
    filters: TelegramStatisticsFilters
): Promise<TelegramStatisticsResponse> {
    const response = await api.get<TelegramStatisticsResponse>(
        "/api/platforms/telegram/statistics",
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
