import api from "./api";

export interface CentralLogEntry {
    logged_at: string;
    platform: string;
    scraper_name: string | null;
    run_id: string | null;
    level: string;
    message: string;
    details: Record<string, unknown> | null;
}

export interface CentralLogResponse {
    items: CentralLogEntry[];
    total: number;
    limit: number;
    offset: number;
}

export interface CentralLogFilters {
    platform?: string;
    level?: string;
    start?: string;
    end?: string;
    search?: string;
    limit?: number;
    offset?: number;
}

export async function getCentralLogs(filters: CentralLogFilters): Promise<CentralLogResponse> {
    const response = await api.get<CentralLogResponse>("/api/central/logs", {
        params: {
            platform: filters.platform || undefined,
            level: filters.level && filters.level !== "ALL" ? filters.level : undefined,
            start: filters.start || undefined,
            end: filters.end || undefined,
            search: filters.search?.trim() || undefined,
            limit: filters.limit ?? 100,
            offset: filters.offset ?? 0,
        },
    });
    return response.data;
}
