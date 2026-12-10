import api from "./api";

import type { ChirpwireStatisticsResponse } from "../types/chirpwireStatistics";

export interface ChirpwireStatisticsFilters {

    dateRange: string;

    pipeline: string;

    groupBy: string;

}

export async function getChirpwireStatistics(

    filters: ChirpwireStatisticsFilters

) {

    const response = await api.get<ChirpwireStatisticsResponse>(

        "/api/platforms/chirpwire/statistics",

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
