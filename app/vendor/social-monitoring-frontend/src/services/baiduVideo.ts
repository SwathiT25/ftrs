import { recordTargetAdded } from "./targetMetadata";
import api from "./api";
import { getCentralPipelineRuns } from "./centralPipelineRuns";

// Use the shared authenticated client (same one Baidu Tieba uses).
// The previous version imported plain `axios`, so no auth token was sent
// and every call failed with "Not authenticated".
const BAIDU_VIDEO_URL = "/api/platforms/baidu-video";

// ============================================================
// TYPES
// ============================================================

export interface BaiduVideoKeywordPayload {
    keyword: string;
    group?: string;
}

export interface BaiduVideoLogParams {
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

export interface BaiduVideoStatisticsParams {
    start_date?: string;
    end_date?: string;
    pipeline?: string;
    [key: string]: unknown;
}

// ============================================================
// OVERVIEW
// ============================================================

export async function getBaiduVideoOverview() {
    const response = await api.get(
        `${BAIDU_VIDEO_URL}/overview`
    );

    return response.data;
}

// ============================================================
// PIPELINE RUNS
// ============================================================

export async function getBaiduVideoPipelineRuns() {
    return getCentralPipelineRuns("baidu-video", `${BAIDU_VIDEO_URL}/pipeline-runs`);
}

// ============================================================
// STATISTICS
// ============================================================

export async function getBaiduVideoStatistics(
    params: BaiduVideoStatisticsParams = {}
) {
    const response = await api.get(
        `${BAIDU_VIDEO_URL}/statistics`,
        { params }
    );

    return response.data;
}

// ============================================================
// KEYWORDS
// ============================================================

export async function getBaiduVideoKeywords() {
    const response = await api.get(
        `${BAIDU_VIDEO_URL}/keywords`
    );

    return response.data;
}

export async function addBaiduVideoKeyword(
    payload: BaiduVideoKeywordPayload
) {
    const response = await api.post(
        `${BAIDU_VIDEO_URL}/keywords`,
        {
            keyword: payload.keyword,
            group: payload.group ?? "general",
        }
    );

        if (response.data?.success !== false) {
        await recordTargetAdded("baidu_video", "keyword", payload.keyword).catch(() => {});
    }
    return response.data;
}

export async function updateBaiduVideoKeyword(
    keywordId: number | string,
    payload: BaiduVideoKeywordPayload
) {
    const response = await api.put(
        `${BAIDU_VIDEO_URL}/keywords/${encodeURIComponent(String(keywordId))}`,
        {
            keyword: payload.keyword,
            group: payload.group ?? "general",
        }
    );

    return response.data;
}

export async function deleteBaiduVideoKeyword(
    keywordId: number | string
) {
    const response = await api.delete(
        `${BAIDU_VIDEO_URL}/keywords/${encodeURIComponent(String(keywordId))}`
    );

    return response.data;
}

// Backend route:
// PATCH /platforms/baidu-video/keywords/{keyword_id}/toggle
export async function toggleBaiduVideoKeyword(
    keywordId: number | string,
    enabled?: boolean
) {
    const response = await api.patch(
        `${BAIDU_VIDEO_URL}/keywords/${encodeURIComponent(String(keywordId))}/toggle`,
        enabled === undefined ? undefined : { enabled }
    );

    return response.data;
}

// ============================================================
// LOG METADATA
// ============================================================

export async function getLogMetadata() {
    const response = await api.get(
        `${BAIDU_VIDEO_URL}/logs/metadata`
    );

    return response.data;
}

// ============================================================
// LOG ENTRIES
// ============================================================

export async function getLogs(
    params: BaiduVideoLogParams = {}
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
        `${BAIDU_VIDEO_URL}/logs`,
        { params: cleanParams }
    );

    return response.data;
}

// Backward-compatible alias.
export const getBaiduVideoLogs = getLogs;

// ============================================================
// DEFAULT EXPORT
// ============================================================

const baiduVideoService = {
    getBaiduVideoOverview,
    getBaiduVideoPipelineRuns,
    getBaiduVideoStatistics,
    getBaiduVideoKeywords,
    getBaiduVideoLogs,
    getLogs,
    getLogMetadata,
    addBaiduVideoKeyword,
    updateBaiduVideoKeyword,
    deleteBaiduVideoKeyword,
    toggleBaiduVideoKeyword,
};

export default baiduVideoService;