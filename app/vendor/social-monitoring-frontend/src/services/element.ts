import { recordTargetAdded } from "./targetMetadata";
import api from "./api";
import { getCentralPipelineRuns } from "./centralPipelineRuns";

const BASE = "/api/platforms/element";

/* =========================================================
   HELPERS
   ========================================================= */

const pad2 = (n: number) => String(n).padStart(2, "0");

function toErrorSummary(value: unknown): string {
    if (value === null || value === undefined) return "";
    if (typeof value === "string") return value.trim();
    try {
        return JSON.stringify(value, null, 2);
    } catch {
        return String(value);
    }
}

/* =========================================================
   SYNC  (rooms.json -> SQLite, SQLite runs -> Postgres)
   ========================================================= */

export async function syncElementNow() {
    const response = await api.post(`${BASE}/sync`);
    return response.data;
}

/** What folder / DB / run.log / rooms.json the backend is really reading. */
export async function getElementDebug() {
    const response = await api.get(`${BASE}/debug`);
    return response.data;
}

/* =========================================================
   OVERVIEW
   ========================================================= */

export async function getElementOverview() {
    const response = await api.get(`${BASE}/overview`);
    return response.data;
}

export async function getOverview() {
    return getElementOverview();
}

/* =========================================================
   PIPELINE RUNS
   ========================================================= */

export async function getElementPipelineRuns(): Promise<any[]> {
    return (await getCentralPipelineRuns("element", `${BASE}/pipeline-runs`)) as any[];
}

/* =========================================================
   LOG METADATA
   ========================================================= */

export async function getLogMetadata() {
    const response = await api.get(`${BASE}/logs/metadata`);
    return response.data;
}

/* =========================================================
   LOGS

   FIX: the old version forced year/month/DAY = today on every request,
   so the Logs page could only ever show today's lines and hid everything
   in run.log from earlier days. Now only filters the user actually picked
   are sent; with none, the backend returns the latest month in run.log.
   ========================================================= */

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

    const params: Record<string, any> = { pipeline, page: page || 1 };
    if (year) params.year = year;
    if (month) params.month = pad2(Number(month));
    if (day) params.day = pad2(Number(day));
    if (hour !== undefined && hour !== "") params.hour = Number(hour);
    if (level && level !== "ALL") params.level = level;
    if (search && search.trim()) params.search = search.trim();

    const response = await api.get(`${BASE}/logs`, { params });
    const data = response.data ?? {};
    const existingEvents: any[] = Array.isArray(data.events) ? data.events : [];

    /*
     * Failed scraper runs are also shown as ERROR events (they come from the
     * pipeline_runs table). Only runs matching the selected filters are added.
     */
    try {
        const runs = await getElementPipelineRuns();

        // when no year/month is picked the backend shows the latest month
        let effYear = params.year as string | undefined;
        let effMonth = params.month as string | undefined;
        if (!effYear && !effMonth && existingEvents.length) {
            const latest = String(existingEvents[0]?.timestamp ?? "").slice(0, 7);
            if (/^\d{4}-\d{2}$/.test(latest)) {
                effYear = latest.slice(0, 4);
                effMonth = latest.slice(5, 7);
            }
        }

        const wantedLevel = params.level as string | undefined;
        const query = (params.search as string | undefined)?.toLowerCase();

        const structured = runs
            .filter((run: any) => {
                const status = String(run?.status ?? "").trim().toUpperCase();
                return (
                    ["FAILED", "FAILURE", "ERROR"].includes(status) ||
                    Number(run?.errors ?? 0) > 0
                );
            })
            .map((run: any) => {
                const errorSummary = toErrorSummary(run?.error_summary);
                const message =
                    String(run?.status_message ?? run?.error_message ?? "").trim() ||
                    errorSummary ||
                    "Element pipeline failed.";
                const timestamp =
                    run?.finished_at ?? run?.started_at ?? new Date().toISOString();

                return {
                    level: "ERROR",
                    timestamp,
                    run_id: String(run?.run_id ?? ""),
                    error_type: "Element Pipeline Error",
                    friendly_message: message,
                    message,
                    traceback: [
                        `Run ID: ${run?.run_id ?? "N/A"}`,
                        `Scraper: ${run?.scraper_name ?? "Element"}`,
                        `Status: ${run?.status ?? "FAILED"}`,
                        `Items Processed: ${run?.items_processed ?? 0}`,
                        `Items Saved: ${run?.rows_inserted ?? 0}`,
                        `Errors: ${run?.errors ?? 0}`,
                        "",
                        message,
                        errorSummary && errorSummary !== message
                            ? `\nError Summary:\n${errorSummary}`
                            : "",
                    ]
                        .filter((line, i) => i === 6 || Boolean(line))
                        .join("\n"),
                };
            })
            .filter((event: any) => {
                const iso = String(event.timestamp).replace(" ", "T");
                const d = new Date(iso);
                if (Number.isNaN(d.getTime())) return false;
                // run timestamps are stored as local 'YYYY-MM-DDTHH:MM:SS'
                const y = iso.slice(0, 4);
                const m = iso.slice(5, 7);
                const dd = iso.slice(8, 10);
                const hh = Number(iso.slice(11, 13));

                if (effYear && y !== effYear) return false;
                if (effMonth && m !== effMonth) return false;
                if (params.day && dd !== params.day) return false;
                if (params.hour !== undefined && hh !== params.hour) return false;
                if (wantedLevel && wantedLevel.toUpperCase() !== "ERROR") return false;
                if (query) {
                    const text = [event.message, event.error_type, event.traceback]
                        .filter(Boolean)
                        .join(" ")
                        .toLowerCase();
                    if (!text.includes(query)) return false;
                }
                return true;
            });

        const merged = [...structured, ...existingEvents];
        merged.sort(
            (a: any, b: any) =>
                new Date(b?.timestamp ?? 0).getTime() -
                new Date(a?.timestamp ?? 0).getTime(),
        );

        // de-duplicate (same level + second + text)
        const seen = new Set<string>();
        const events: any[] = [];
        for (const e of merged) {
            const key = [
                e?.level ?? "",
                String(e?.timestamp ?? "").slice(0, 19),
                e?.message ?? e?.friendly_message ?? "",
            ].join("|");
            if (seen.has(key)) continue;
            seen.add(key);
            events.push(e);
        }

        const added = events.length - existingEvents.length;

        return {
            ...data,
            events,
            returned_events: events.length,
            total_events: Number(data?.total_events ?? 0) + Math.max(0, added),
            is_truncated: data?.is_truncated ?? false,
            total_pages: data?.total_pages ?? 1,
        };
    } catch (error) {
        console.warn("Could not load structured Element pipeline errors:", error);
        return data;
    }
}

/* =========================================================
   ROOMS
   ========================================================= */

export async function getElementRooms() {
    const response = await api.get(`${BASE}/rooms`);
    return Array.isArray(response.data) ? response.data : [];
}

export async function addElementRoom(
    roomName: string,
    matrixRoomId: string,
    roomAlias?: string,
) {
    const response = await api.post(`${BASE}/rooms`, {
        room_name: roomName,
        matrix_room_id: matrixRoomId,
        room_alias: roomAlias || null,
    });
        if (response.data?.success !== false) {
        await recordTargetAdded("element", "room", roomName).catch(() => {});
    }
    return response.data;
}

export async function updateElementRoom(
    targetId: string | number,
    roomName: string,
    matrixRoomId: string,
    roomAlias?: string,
) {
    const response = await api.put(`${BASE}/rooms/${targetId}`, {
        room_name: roomName,
        matrix_room_id: matrixRoomId,
        room_alias: roomAlias || null,
    });
    return response.data;
}

export async function deleteElementRoom(targetId: string | number) {
    const response = await api.delete(`${BASE}/rooms/${targetId}`);
    return response.data;
}

export async function toggleElementRoom(
    targetId: string | number,
    enabled: boolean,
) {
    // the backend flips the flag itself; `enabled` is only informational
    const response = await api.patch(`${BASE}/rooms/${targetId}/toggle`, {
        enabled,
    });
    return response.data;
}

/* =========================================================
   STATISTICS
   ========================================================= */

export async function getElementStatistics(params?: Record<string, any>) {
    const response = await api.get(`${BASE}/statistics`, { params });
    return response.data;
}