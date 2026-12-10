import { recordTargetAdded } from "./targetMetadata";
import { istParts, parseTimestamp } from "../utils/dateTime";
import axios from "axios";
import api from "./api";
import { getCentralPipelineRuns } from "./centralPipelineRuns";

import type { BaiduTiebaKeyword } from "../types/baiduTieba";

const BASE = "/api/platforms/baidu-tieba";
// main.py mounts the logs router under the underscore form, so some
// endpoints may answer there instead. We try BASE first, then this one.
const ALT_BASE = "/api/platforms/baidu_tieba";

/* =========================================================
   HELPERS
   ========================================================= */

let preferredBase = BASE;

/** GET with automatic fallback between the hyphen and underscore base paths. */
async function getWithFallback<T = any>(
    suffix: string,
    params?: Record<string, any>,
) {
    const order =
        preferredBase === BASE ? [BASE, ALT_BASE] : [ALT_BASE, BASE];

    let lastError: unknown;

    for (const base of order) {
        try {
            const response = await api.get<T>(`${base}${suffix}`, { params });
            preferredBase = base;
            return response;
        } catch (error) {
            lastError = error;

            const status = axios.isAxiosError(error)
                ? error.response?.status
                : undefined;

            // Only a missing route justifies trying the other path.
            if (status !== 404) {
                throw error;
            }
        }
    }

    throw lastError;
}

function normalizeLevel(value: unknown): string {
    const level = String(value ?? "").trim().toUpperCase();

    if (level === "WARN") return "WARNING";
    if (level === "CRITICAL" || level === "FATAL") return "ERROR";

    return level || "INFO";
}

function normalizeEvent(event: any) {
    return {
        ...event,
        level: normalizeLevel(event?.level),
        message:
            typeof event?.message === "string"
                ? event.message.replace(/\r/g, "").trimEnd()
                : event?.message,
    };
}

function pad(n: number): string {
    return String(n).padStart(2, "0");
}

function dateParts(date: Date) {
    // Log files are keyed by IST calendar date.
    const p = istParts(date);

    return {
        year: String(p.year),
        month: pad(p.month),
        day: pad(p.day),
    };
}

/* =========================================================
   OVERVIEW
   ========================================================= */

export async function getBaiduTiebaOverview() {
    const response = await getWithFallback(`/overview`);
    return response.data;
}

export async function getOverview() {
    return getBaiduTiebaOverview();
}

/* =========================================================
   PIPELINE RUNS
   ========================================================= */

export async function getBaiduTiebaPipelineRuns(): Promise<any[]> {
    return (await getCentralPipelineRuns("baidu-tieba", `${BASE}/pipeline-runs`)) as any[];
}

/* =========================================================
   LOG METADATA
   ========================================================= */

export async function getLogMetadata() {
    const response = await getWithFallback(`/logs/metadata`);
    return response.data;
}

/* =========================================================
   LOGS
   ========================================================= */

async function fetchLogPage(
    pipeline: string,
    date: Date | null,
    hour: string | undefined,
    search: string | undefined,
    page: number,
) {
    const params: Record<string, any> = { pipeline, page };

    if (date) {
        Object.assign(params, dateParts(date));
    }

    if (hour) params.hour = hour;
    if (search && search.trim()) params.search = search.trim();

    // NOTE: level is deliberately NOT sent to the backend. The Baidu Tieba
    // audit log writes "WARN", while the UI uses "WARNING", so we filter by
    // the normalized level on the client instead.
    const response = await getWithFallback(`/logs`, params);

    return response.data ?? {};
}

export async function getLogs(
    pipeline: string,
    year?: string,
    month?: string,
    day?: string,
    hour?: string,
    level?: string,
    search?: string,
    page?: number,
) {
    if (!pipeline) {
        return {
            events: [],
            returned_events: 0,
            total_events: 0,
            total_pages: 1,
            is_truncated: false,
        };
    }

    const currentPage = page || 1;
    const dateSelected = Boolean(year && month && day);

    /*
     * Which dates to ask the backend for.
     *  - A date was picked: only that date.
     *  - No date picked: first with no date at all, then today and the
     *    previous 7 days, stopping at the first day that has events.
     *    (Previously only "today" was tried, so if the scraper had not
     *    logged anything today the page always said "No logs found".)
     */
    const candidates: (Date | null)[] = [];

    if (dateSelected) {
        candidates.push(
            parseTimestamp(`${year}-${month}-${day}T12:00:00`, "ist") as Date,
        );
    } else {
        candidates.push(null);

        for (let i = 0; i <= 7; i++) {
            candidates.push(new Date(Date.now() - i * 86_400_000));
        }
    }

    let data: any = {};
    let usedDate: Date | null = candidates[0];
    let lastError: unknown;
    let anySuccess = false;

    for (const candidate of candidates) {
        try {
            const result = await fetchLogPage(
                pipeline,
                candidate,
                hour,
                search,
                currentPage,
            );

            anySuccess = true;
            data = result;
            usedDate = candidate;

            if (Array.isArray(result?.events) && result.events.length > 0) {
                break;
            }
        } catch (error) {
            lastError = error;
        }
    }

    if (!anySuccess) {
        throw lastError;
    }

    let fileEvents: any[] = (Array.isArray(data?.events) ? data.events : [])
        .map(normalizeEvent);

    /*
     * Structured scraper failures from the pipeline_runs table.
     */
    let runErrorEvents: any[] = [];

    try {
        const runs = await getBaiduTiebaPipelineRuns();

        runErrorEvents = runs
            .filter((run: any) => {
                const status = String(run?.status ?? "")
                    .trim()
                    .toUpperCase();

                return (
                    status === "FAILED" ||
                    status === "FAILURE" ||
                    status === "ERROR" ||
                    Number(run?.errors ?? 0) > 0
                );
            })
            .map((run: any) => {
                let errorSummary = "";

                if (run?.error_summary != null) {
                    if (typeof run.error_summary === "string") {
                        errorSummary = run.error_summary.trim();
                    } else {
                        try {
                            errorSummary = JSON.stringify(
                                run.error_summary,
                                null,
                                2,
                            );
                        } catch {
                            errorSummary = String(run.error_summary);
                        }
                    }
                }

                const message =
                    String(
                        run?.status_message ??
                            run?.error_message ??
                            run?.failure_reason ??
                            "",
                    ).trim() ||
                    errorSummary ||
                    "Baidu Tieba pipeline failed.";

                const timestamp =
                    run?.finished_at ??
                    run?.started_at ??
                    new Date().toISOString();

                return {
                    level: "ERROR",
                    timestamp,
                    error_type: "Baidu Tieba Pipeline Error",
                    friendly_message: message,
                    message,
                    traceback: [
                        `Run ID: ${run?.run_id ?? "N/A"}`,
                        `Scraper: ${run?.scraper_name ?? "Baidu Tieba"}`,
                        `Status: ${run?.status ?? "FAILED"}`,
                        `Targets Loaded: ${run?.targets_loaded ?? 0}`,
                        `Items Processed: ${run?.items_processed ?? 0}`,
                        `Items Saved: ${run?.items_saved ?? 0}`,
                        `Duplicates: ${run?.duplicates ?? 0}`,
                        `Errors: ${run?.errors ?? 0}`,
                        "",
                        message,
                        errorSummary && errorSummary !== message
                            ? `\nError Summary:\n${errorSummary}`
                            : "",
                    ]
                        .filter(Boolean)
                        .join("\n"),
                };
            });

        // Keep only run errors that fall on the date being displayed
        // (or the dates scanned, when no date is picked).
        if (dateSelected && usedDate) {
            const wanted = dateParts(usedDate);

            runErrorEvents = runErrorEvents.filter((event) => {
                const d = parseTimestamp(event.timestamp, "ist");
                if (!d) return false;

                const p = dateParts(d);
                return (
                    p.year === wanted.year &&
                    p.month === wanted.month &&
                    p.day === wanted.day
                );
            });
        } else {
            runErrorEvents = runErrorEvents.slice(0, 20);
        }

        if (hour) {
            runErrorEvents = runErrorEvents.filter((event) => {
                const d = parseTimestamp(event.timestamp, "ist");
                return !!d && pad(istParts(d).hour) === hour.padStart(2, "0");
            });
        }

        if (search && search.trim()) {
            const q = search.trim().toLowerCase();

            runErrorEvents = runErrorEvents.filter((event) =>
                [event.message, event.error_type, event.traceback]
                    .filter(Boolean)
                    .join(" ")
                    .toLowerCase()
                    .includes(q),
            );
        }
    } catch (error) {
        console.warn(
            "Could not load structured Baidu Tieba pipeline errors:",
            error,
        );
    }

    /*
     * Merge, apply the (normalized) level filter, sort newest first,
     * and drop duplicates.
     */
    let events = [...runErrorEvents, ...fileEvents];

    if (level && level !== "ALL") {
        const wanted = normalizeLevel(level);
        events = events.filter((event) => event.level === wanted);
    }

    events.sort(
        (a: any, b: any) =>
            new Date(b?.timestamp ?? 0).getTime() -
            new Date(a?.timestamp ?? 0).getTime(),
    );

    const seen = new Set<string>();
    const uniqueEvents: any[] = [];

    for (const event of events) {
        const key = [
            event?.level ?? "",
            event?.timestamp ?? "",
            event?.message ?? "",
            event?.friendly_message ?? "",
        ].join("|");

        if (seen.has(key)) continue;

        seen.add(key);
        uniqueEvents.push(event);
    }

    return {
        ...data,
        events: uniqueEvents,
        returned_events: uniqueEvents.length,
        total_events: Math.max(
            Number(data?.total_events ?? 0),
            uniqueEvents.length,
        ),
        is_truncated: data?.is_truncated ?? false,
        total_pages: data?.total_pages ?? 1,
    };
}

/* =========================================================
   KEYWORDS
   ========================================================= */

/**
 * The keywords endpoint may return a bare array or wrap it
 * ({ keywords: [...] }, { items: [...] }, ...), and field names differ
 * between platforms. The DataGrid shows "No rows" if it does not get an
 * array of { id, keyword, group, enabled }, so normalize here.
 */
function toKeywordList(payload: any): BaiduTiebaKeyword[] {
    const list: any[] = Array.isArray(payload)
        ? payload
        : Array.isArray(payload?.keywords)
            ? payload.keywords
            : Array.isArray(payload?.items)
                ? payload.items
                : Array.isArray(payload?.data)
                    ? payload.data
                    : Array.isArray(payload?.results)
                        ? payload.results
                        : Array.isArray(payload?.rows)
                            ? payload.rows
                            : [];

    return list
        .map((item: any, index: number) => ({
            // Keep everything the API sent (total_posts, posts_last_run, ...)
            // -- the table's stats columns need it.
            ...item,
            id: item?.id ?? item?.keyword_id ?? item?.target_id ?? index + 1,
            keyword: String(
                item?.keyword ??
                    item?.target_value ??
                    item?.value ??
                    item?.name ??
                    "",
            ),
            group: String(
                item?.group ??
                    item?.category ??
                    item?.group_name ??
                    "general",
            ),
            enabled: Boolean(
                item?.enabled ??
                    item?.is_enabled ??
                    item?.is_active ??
                    item?.active ??
                    true,
            ),
        }))
        .filter((item) => item.keyword !== "");
}

export async function getBaiduTiebaKeywords(): Promise<BaiduTiebaKeyword[]> {
    const response = await getWithFallback(`/keywords`);

    return toKeywordList(response.data);
}

export async function addBaiduTiebaKeyword(
    keyword: string,
    group: string = "general",
) {
    const response = await api.post(`${BASE}/keywords`, { keyword, group });
        if (response.data?.success !== false) {
        await recordTargetAdded("baidu_tieba", "keyword", keyword).catch(() => {});
    }
    return response.data;
}

export async function updateBaiduTiebaKeyword(
    keywordId: string | number,
    keyword: string,
    group?: string,
) {
    const response = await api.put(`${BASE}/keywords/${keywordId}`, {
        keyword,
        // Only send a group when one was chosen; omitting it keeps the
        // keyword in its current category.
        ...(group ? { group } : {}),
    });
    return response.data;
}

export async function deleteBaiduTiebaKeyword(keywordId: string | number) {
    const response = await api.delete(`${BASE}/keywords/${keywordId}`);
    return response.data;
}

export async function toggleBaiduTiebaKeyword(
    keywordId: string | number,
    enabled: boolean,
) {
    const response = await api.patch(`${BASE}/keywords/${keywordId}/toggle`, {
        enabled,
    });
    return response.data;
}

/* =========================================================
   STATISTICS
   ========================================================= */

export async function getBaiduTiebaStatistics(
    params?: Record<string, any>,
) {
    // The page's filters use camelCase (dateRange, groupBy); the backend
    // expects date_range / group_by.
    const { dateRange, groupBy, ...rest } = params ?? {};

    const response = await getWithFallback(`/statistics`, {
        ...rest,
        ...(dateRange !== undefined ? { date_range: dateRange } : {}),
        ...(groupBy !== undefined ? { group_by: groupBy } : {}),
    });
    return response.data;
}