import api from "./api";

import type { WhatsappStatisticsResponse } from "../types/whatsapp";

export interface WhatsappStatisticsFilters {

    dateRange: string;

    pipeline: string;

    groupBy: string;

}

export async function getWhatsappStatistics(

    filters: WhatsappStatisticsFilters

) {

    const response = await api.get<WhatsappStatisticsResponse>(

        "/api/platforms/whatsapp/statistics",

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
