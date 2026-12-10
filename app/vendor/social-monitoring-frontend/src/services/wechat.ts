import { recordTargetAdded } from "./targetMetadata";
import api from "./api";
import { getCentralPipelineRuns } from "./centralPipelineRuns";
import type { WechatKeyword, WechatOverviewResponse, WechatStatisticsFilters, WechatStatisticsResponse } from "../types/wechat";

const WECHAT_URL = "/api/platforms/wechat";

export interface WechatLogParams {
    pipeline?: string;
    year?: string | number;
    month?: string | number;
    day?: string | number;
    hour?: string | number;
    level?: string;
    search?: string;
    page?: number;
    [key: string]: unknown;
}

export async function getWechatOverview() {
    const response = await api.get<WechatOverviewResponse>(`${WECHAT_URL}/overview`);
    return response.data;
}

export async function getWechatPipelineRuns() {
    return getCentralPipelineRuns("wechat", `${WECHAT_URL}/pipeline-runs`);
}

export async function getWechatStatistics(params: Partial<WechatStatisticsFilters> = {}) {
    const response = await api.get<WechatStatisticsResponse>(`${WECHAT_URL}/statistics`, { params });
    return response.data;
}

export async function getWechatKeywords() {
    const response = await api.get<WechatKeyword[]>(`${WECHAT_URL}/keywords`);
    return response.data;
}

export async function addWechatKeyword(keyword: string) {
    const response = await api.post(`${WECHAT_URL}/keywords`, { keyword });
        if (response.data?.success !== false) {
        await recordTargetAdded("wechat", "keyword", keyword).catch(() => {});
    }
    return response.data;
}

export async function updateWechatKeyword(keywordId: number | string, keyword: string) {
    const response = await api.put(`${WECHAT_URL}/keywords/${encodeURIComponent(String(keywordId))}`, { keyword });
    return response.data;
}

export async function deleteWechatKeyword(keywordId: number | string) {
    const response = await api.delete(`${WECHAT_URL}/keywords/${encodeURIComponent(String(keywordId))}`);
    return response.data;
}

export async function toggleWechatKeyword(keywordId: number | string) {
    const response = await api.patch(`${WECHAT_URL}/keywords/${encodeURIComponent(String(keywordId))}/toggle`);
    return response.data;
}

export async function getLogMetadata() {
    const response = await api.get(`${WECHAT_URL}/logs/metadata`);
    return response.data;
}

export async function getLogs(
    pipeline: string,
    year?: string,
    month?: string,
    day?: string,
    hour?: string,
    level?: string,
    search?: string,
    page = 1,
) {
    const response = await api.get(`${WECHAT_URL}/logs`, {
        params: {
            pipeline: pipeline || "all",
            year: year || undefined,
            month: month || undefined,
            day: day || undefined,
            hour: hour ? Number(hour) : undefined,
            level: level === "ALL" ? undefined : level,
            search: search?.trim() ? search.trim() : undefined,
            page,
        },
    });
    return response.data;
}
