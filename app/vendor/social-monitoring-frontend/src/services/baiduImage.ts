import { recordTargetAdded } from "./targetMetadata";
import api from "./api";
import { getCentralPipelineRuns } from "./centralPipelineRuns";

// Shared authenticated axios instance (adds the Bearer token); paths are /api/...
const BAIDU_IMAGE_URL = "/api/platforms/baidu-image";

// ============================================================
// TYPES
// ============================================================

export interface BaiduImageKeywordPayload {
    keyword: string;
    group?: string;
}

export interface BaiduImageLogParams {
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

export interface BaiduImageStatisticsParams {
    dateRange?: string;
    pipeline?: string;
    groupBy?: string;
}

// ============================================================
// OVERVIEW
// ============================================================

export async function getBaiduImageOverview() {
    const response = await api.get(
        `${BAIDU_IMAGE_URL}/overview`
    );

    return response.data;
}

// ============================================================
// PIPELINE RUNS
// ============================================================

export async function getBaiduImagePipelineRuns() {
    // Central scraper_runs (written by every scraper, wherever it runs) merged with the legacy table.
    return getCentralPipelineRuns("baidu-image", `${BAIDU_IMAGE_URL}/pipeline-runs`);
}

// ============================================================
// STATISTICS
// ============================================================

export async function getBaiduImageStatistics(
    params: BaiduImageStatisticsParams = {}
) {
    const response = await api.get(
        `${BAIDU_IMAGE_URL}/statistics`,
        { params }
    );

    return response.data;
}

// ============================================================
// KEYWORDS
// ============================================================

export async function getBaiduImageKeywords() {
    const response = await api.get(
        `${BAIDU_IMAGE_URL}/keywords`
    );

    return response.data;
}

export async function addBaiduImageKeyword(
    payload: BaiduImageKeywordPayload
) {
    const response = await api.post(
        `${BAIDU_IMAGE_URL}/keywords`,
        {
            keyword: payload.keyword,
            group: payload.group ?? "general",
        }
    );

        if (response.data?.success !== false) {
        await recordTargetAdded("baidu_image", "keyword", payload.keyword).catch(() => {});
    }
    return response.data;
}

export async function updateBaiduImageKeyword(
    keywordId: number | string,
    payload: BaiduImageKeywordPayload
) {
    const response = await api.put(
        `${BAIDU_IMAGE_URL}/keywords/${encodeURIComponent(String(keywordId))}`,
        {
            keyword: payload.keyword,
            group: payload.group ?? "general",
        }
    );

    return response.data;
}

export async function deleteBaiduImageKeyword(
    keywordId: number | string
) {
    const response = await api.delete(
        `${BAIDU_IMAGE_URL}/keywords/${encodeURIComponent(String(keywordId))}`
    );

    return response.data;
}

// Backend route:
// PATCH /platforms/baidu-image/keywords/{keyword_id}/toggle
export async function toggleBaiduImageKeyword(
    keywordId: number | string
) {
    const response = await api.patch(
        `${BAIDU_IMAGE_URL}/keywords/${encodeURIComponent(String(keywordId))}/toggle`
    );

    return response.data;
}

// ============================================================
// LOG METADATA
// ============================================================

export async function getLogMetadata() {
    const response = await api.get(
        `${BAIDU_IMAGE_URL}/logs/metadata`
    );

    return response.data;
}

// ============================================================
// LOG ENTRIES
// ============================================================

export async function getLogs(
    params: BaiduImageLogParams = {}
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
        `${BAIDU_IMAGE_URL}/logs`,
        { params: cleanParams }
    );

    return response.data;
}

// Backward-compatible alias.
export const getBaiduImageLogs = getLogs;

// ============================================================
// DEFAULT EXPORT
// ============================================================

const baiduImageService = {
    getBaiduImageOverview,
    getBaiduImagePipelineRuns,
    getBaiduImageStatistics,
    getBaiduImageKeywords,
    getBaiduImageLogs,
    getLogs,
    getLogMetadata,
    addBaiduImageKeyword,
    updateBaiduImageKeyword,
    deleteBaiduImageKeyword,
    toggleBaiduImageKeyword,
};

export default baiduImageService;