// services/translationService.ts
// Axios service functions for the four translation statistics endpoints.

import api from "./api";
import type {
    TranslationStats,
    LanguageBreakdownItem,
    TranslationLogEntry,
    DailyTrendEntry,
} from "../types/translation";

/** Aggregated summary totals and rates, optionally filtered by platform */
export async function getTranslationStats(platform = "all"): Promise<TranslationStats> {
    const response = await api.get<TranslationStats>("/api/translation/stats", {
        params: { platform },
    });
    return response.data;
}

/** Per-source-language row counts (successful translations), optionally filtered by platform */
export async function getLanguageBreakdown(platform = "all"): Promise<LanguageBreakdownItem[]> {
    const response = await api.get<LanguageBreakdownItem[]>("/api/translation/language-breakdown", {
        params: { platform },
    });
    return response.data;
}

/**
 * Most recent translation log entries.
 * @param limit  max rows (1-200, default 50)
 * @param offset pagination offset (default 0)
 * @param platform platform filter (default "all")
 */
export async function getRecentTranslationLogs(
    limit    = 50,
    offset   = 0,
    platform = "all",
): Promise<TranslationLogEntry[]> {
    const response = await api.get<TranslationLogEntry[]>("/api/translation/recent-logs", {
        params: { limit, offset, platform },
    });
    return response.data;
}

/**
 * Daily aggregated rows_translated for the last `days` calendar days.
 * @param days 1-365, default 30
 * @param platform platform filter (default "all")
 */
export async function getDailyTranslationTrend(days = 30, platform = "all"): Promise<DailyTrendEntry[]> {
    const response = await api.get<DailyTrendEntry[]>("/api/translation/daily-trend", {
        params: { days, platform },
    });
    return response.data;
}