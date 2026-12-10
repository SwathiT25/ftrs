import { recordTargetAdded } from "./targetMetadata";

import api from "./api";
import { getCentralPipelineRuns } from "./centralPipelineRuns";

import type { DiscordStatisticsFilters } from "../types/discord";

// ============================================================
// API CONFIGURATION
// ============================================================

// Uses the shared `api` client so every call carries the login token and
// goes to the same origin in production (see services/api.ts).
const DISCORD_URL = "/api/platforms/discord";

// ============================================================
// TYPES
// ============================================================

export interface DiscordKeywordPayload {
    keyword: string;
    group?: string;
}

export interface DiscordLogParams {
    pipeline?: string;
    year?: string | number;
    month?: string | number;
    day?: string | number;
    hour?: string | number;
    level?: string;
    search?: string;
    page?: number;
    page_size?: number;
    [key: string]: unknown;
}

export type DiscordStatisticsParams = Partial<DiscordStatisticsFilters>;

// ============================================================
// OVERVIEW
// ============================================================

export async function getDiscordOverview() {
    const response = await api.get(
        `${DISCORD_URL}/overview`
    );

    return response.data;
}

// ============================================================
// PIPELINE RUNS
// ============================================================

export async function getDiscordPipelineRuns() {
    return getCentralPipelineRuns("discord", `${DISCORD_URL}/pipeline-runs`);
}

// ============================================================
// STATISTICS
// ============================================================

export async function getDiscordStatistics(
    params: DiscordStatisticsParams = {}
) {
    const response = await api.get(
        `${DISCORD_URL}/statistics`,
        { params }
    );

    return response.data;
}

// ============================================================
// KEYWORDS
// ============================================================

export async function getDiscordKeywords() {
    const response = await api.get(
        `${DISCORD_URL}/keywords`
    );

    return response.data;
}

export async function addDiscordKeyword(
    payload: DiscordKeywordPayload
) {
    const response = await api.post(
        `${DISCORD_URL}/keywords`,
        {
            keyword: payload.keyword,
            group: payload.group ?? "general",
        }
    );

        if (response.data?.success !== false) {
        await recordTargetAdded("discord", "keyword", payload.keyword).catch(() => {});
    }
    return response.data;
}

export async function updateDiscordKeyword(
    keywordId: number | string,
    payload: DiscordKeywordPayload
) {
    const response = await api.put(
        `${DISCORD_URL}/keywords/${encodeURIComponent(String(keywordId))}`,
        {
            keyword: payload.keyword,
            group: payload.group ?? "general",
        }
    );

    return response.data;
}

export async function deleteDiscordKeyword(
    keywordId: number | string
) {
    const response = await api.delete(
        `${DISCORD_URL}/keywords/${encodeURIComponent(String(keywordId))}`
    );

    return response.data;
}

// Backend route:
// PATCH /platforms/discord/keywords/{keyword_id}/toggle
export async function toggleDiscordKeyword(
    keywordId: number | string
) {
    const response = await api.patch(
        `${DISCORD_URL}/keywords/${encodeURIComponent(String(keywordId))}/toggle`
    );

    return response.data;
}

// ============================================================
// LOG METADATA
// ============================================================

export async function getLogMetadata() {
    const response = await api.get(
        `${DISCORD_URL}/logs/metadata`
    );

    return response.data;
}

// ============================================================
// LOG ENTRIES
// ============================================================

export async function getLogs(
    params: DiscordLogParams = {}
) {
    const cleanParams = Object.fromEntries(
        Object.entries({
            ...params,
            pipeline: params.pipeline || "all",
            level: params.level === "ALL" ? undefined : params.level,
        }).filter(
            ([, value]) =>
                value !== "" &&
                value !== undefined &&
                value !== null
        )
    );

    const response = await api.get(
        `${DISCORD_URL}/logs`,
        { params: cleanParams }
    );

    return response.data;
}

// Backward-compatible alias.
export const getDiscordLogs = getLogs;

// ============================================================
// DEFAULT EXPORT
// ============================================================

const discordService = {
    getDiscordOverview,
    getDiscordPipelineRuns,
    getDiscordStatistics,
    getDiscordKeywords,
    getDiscordLogs,
    getLogs,
    getLogMetadata,
    addDiscordKeyword,
    updateDiscordKeyword,
    deleteDiscordKeyword,
    toggleDiscordKeyword,
};

export default discordService;

