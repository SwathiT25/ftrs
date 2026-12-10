import { recordTargetAdded } from "./targetMetadata";
import api from "./api";

import type {
    TruecallerNumber,
    TruecallerNumberResult,
} from "../types/truecaller";

const BASE = "/api/platforms/truecaller";

/* =========================================================
   OVERVIEW
   ========================================================= */

export async function getTruecallerOverview() {
    const response = await api.get(
        `${BASE}/overview`,
    );

    return response.data;
}

export async function getOverview() {
    return getTruecallerOverview();
}


/* =========================================================
   PIPELINE RUNS
   ========================================================= */

export async function getTruecallerPipelineRuns(): Promise<any[]> {
    const response = await api.get<any[]>(
        `${BASE}/pipeline-runs`,
    );

    return Array.isArray(response.data)
        ? response.data
        : [];
}


/* =========================================================
   LOG METADATA
   ========================================================= */

export async function getLogMetadata() {
    const response = await api.get(
        `${BASE}/logs/metadata`,
    );

    return response.data;
}


/* =========================================================
   LOGS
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
    /*
     * Build params without empty strings.
     * Do NOT force today's date when no date filter is chosen — let the
     * backend db_log_reader return the latest month that has log events.
     */
    const params: Record<string, any> = {
        pipeline: pipeline || "all",
        page: page || 1,
    };

    if (year) {
        params.year = year;
    }

    if (month) {
        params.month = month;
    }

    if (day) {
        params.day = day;
    }

    if (hour) {
        params.hour = hour;
    }

    if (
        level &&
        level !== "ALL"
    ) {
        params.level = level;
    }

    if (
        search &&
        search.trim()
    ) {
        params.search =
            search.trim();
    }

    /*
     * Get normal file logs.
     */
    const response = await api.get(
        `${BASE}/logs`,
        {
            params,
        },
    );

    const data =
        response.data ?? {};

    try {
        /*
         * Get structured scraper runs.
         */
        const runsResponse =
            await api.get<any[]>(
                `${BASE}/pipeline-runs`,
            );

        const runs =
            Array.isArray(
                runsResponse.data,
            )
                ? runsResponse.data
                : [];

        /*
         * Convert failed scraper runs
         * into LogViewer ERROR events.
         */
        const errorEvents =
            runs
                .filter(
                    (run: any) => {
                        const status =
                            String(
                                run?.status ??
                                    "",
                            )
                                .trim()
                                .toUpperCase();

                        const errors =
                            Number(
                                run?.errors ??
                                    0,
                            );

                        return (
                            status ===
                                "FAILED" ||
                            status ===
                                "FAILURE" ||
                            status ===
                                "ERROR" ||
                            errors > 0
                        );
                    },
                )
                .map(
                    (run: any) => {
                        /*
                         * Error summary.
                         */
                        let errorSummary =
                            "";

                        if (
                            run?.error_summary !==
                                null &&
                            run?.error_summary !==
                                undefined
                        ) {
                            if (
                                typeof run.error_summary ===
                                "string"
                            ) {
                                errorSummary =
                                    run.error_summary.trim();
                            } else {
                                try {
                                    errorSummary =
                                        JSON.stringify(
                                            run.error_summary,
                                            null,
                                            2,
                                        );
                                } catch {
                                    errorSummary =
                                        String(
                                            run.error_summary,
                                        );
                                }
                            }
                        }

                        /*
                         * Main error message.
                         */
                        const statusMessage =
                            String(
                                run?.status_message ??
                                    run?.error_message ??
                                    run?.failure_reason ??
                                    "",
                            ).trim();

                        const message =
                            statusMessage ||
                            errorSummary ||
                            "Truecaller pipeline failed.";

                        /*
                         * Timestamp.
                         */
                        const timestamp =
                            run?.finished_at ??
                            run?.started_at ??
                            new Date().toISOString();

                        return {
                            level: "ERROR",

                            timestamp,

                            error_type:
                                "Truecaller Pipeline Error",

                            friendly_message:
                                message,

                            traceback: [
                                `Run ID: ${
                                    run?.run_id ??
                                    "N/A"
                                }`,

                                `Scraper: ${
                                    run?.scraper_name ??
                                    "Truecaller"
                                }`,

                                `Status: ${
                                    run?.status ??
                                    "FAILED"
                                }`,

                                `Targets Loaded: ${
                                    run?.targets_loaded ??
                                    0
                                }`,

                                `Items Processed: ${
                                    run?.items_processed ??
                                    0
                                }`,

                                `Items Saved: ${
                                    run?.items_saved ??
                                    0
                                }`,

                                `Duplicates: ${
                                    run?.duplicates ??
                                    0
                                }`,

                                `Errors: ${
                                    run?.errors ??
                                    0
                                }`,

                                "",

                                message,

                                errorSummary &&
                                errorSummary !==
                                    message
                                    ? `\nError Summary:\n${errorSummary}`
                                    : "",
                            ]
                                .filter(Boolean)
                                .join("\n"),

                            message,
                        };
                    },
                );

        /*
         * Only keep structured errors
         * matching selected date.
         */
        const filteredErrors =
            errorEvents.filter(
                (event: any) => {
                    const eventDate =
                        new Date(
                            event.timestamp,
                        );

                    if (
                        Number.isNaN(
                            eventDate.getTime(),
                        )
                    ) {
                        return false;
                    }

                    const eventYear =
                        String(
                            eventDate.getFullYear(),
                        );

                    const eventMonth =
                        String(
                            eventDate.getMonth() +
                                1,
                        ).padStart(
                            2,
                            "0",
                        );

                    const eventDay =
                        String(
                            eventDate.getDate(),
                        ).padStart(
                            2,
                            "0",
                        );

                    if (
                        year &&
                        eventYear !==
                        String(year)
                    ) {
                        return false;
                    }

                    if (
                        month &&
                        eventMonth !==
                        String(month).padStart(2, "0")
                    ) {
                        return false;
                    }

                    if (
                        day &&
                        eventDay !==
                        String(day).padStart(2, "0")
                    ) {
                        return false;
                    }

                    /*
                     * Level filter.
                     */
                    if (
                        level &&
                        level !== "ALL" &&
                        event.level !==
                            level
                    ) {
                        return false;
                    }

                    /*
                     * Search filter.
                     */
                    if (
                        search &&
                        search.trim()
                    ) {
                        const query =
                            search
                                .trim()
                                .toLowerCase();

                        const searchableText =
                            [
                                event.message,
                                event.error_type,
                                event.friendly_message,
                                event.traceback,
                            ]
                                .filter(
                                    Boolean,
                                )
                                .join(" ")
                                .toLowerCase();

                        if (
                            !searchableText.includes(
                                query,
                            )
                        ) {
                            return false;
                        }
                    }

                    /*
                     * Hour filter.
                     */
                    if (hour) {
                        const eventHour =
                            String(
                                eventDate.getHours(),
                            ).padStart(
                                2,
                                "0",
                            );

                        if (
                            eventHour !==
                            hour
                        ) {
                            return false;
                        }
                    }

                    return true;
                },
            );

        /*
         * Existing file-log events.
         */
        const existingEvents =
            Array.isArray(
                data?.events,
            )
                ? data.events
                : [];

        /*
         * Merge database errors and
         * normal log-file events.
         */
        const events = [
            ...filteredErrors,
            ...existingEvents,
        ];

        /*
         * Newest first.
         */
        events.sort(
            (
                a: any,
                b: any,
            ) => {
                const aTime =
                    new Date(
                        a?.timestamp ??
                            0,
                    ).getTime();

                const bTime =
                    new Date(
                        b?.timestamp ??
                            0,
                    ).getTime();

                return (
                    bTime -
                    aTime
                );
            },
        );

        /*
         * Remove duplicates.
         */
        const uniqueEvents: any[] =
            [];

        const seen =
            new Set<string>();

        for (
            const event of events
        ) {
            const key = [
                event?.level ??
                    "",
                event?.timestamp ??
                    "",
                event?.message ??
                    "",
                event?.friendly_message ??
                    "",
            ].join("|");

            if (
                seen.has(key)
            ) {
                continue;
            }

            seen.add(key);
            uniqueEvents.push(
                event,
            );
        }

        /*
         * Return the structure expected
         * by LogViewer.
         */
        return {
            ...data,

            events:
                uniqueEvents,

            returned_events:
                uniqueEvents.length,

            total_events:
                Math.max(
                    Number(
                        data?.total_events ??
                            0,
                    ),
                    uniqueEvents.length,
                ),

            is_truncated:
                data?.is_truncated ??
                false,

            total_pages:
                data?.total_pages ??
                1,
        };
    } catch (error) {
        /*
         * If pipeline-runs fails,
         * normal logs still work.
         */
        console.warn(
            "Could not load structured Truecaller pipeline errors:",
            error,
        );

        return data;
    }
}


/* =========================================================
   PHONE NUMBERS
   ========================================================= */

export async function getTruecallerNumbers(): Promise<TruecallerNumber[]> {
    const response = await api.get(
        `${BASE}/numbers`,
    );

    return Array.isArray(response.data)
        ? response.data
        : [];
}


/* =========================================================
   ADD PHONE NUMBER
   ========================================================= */

export async function addTruecallerNumber(
    number: string,
    group: string = "general",
): Promise<TruecallerNumberResult> {
    const response = await api.post(
        `${BASE}/numbers`,
        {
            number,
            group,
        },
    );

        if (response.data?.success !== false) {
        await recordTargetAdded("truecaller", "number", response.data?.number || number).catch(() => {});
    }
    return response.data;
}


/* =========================================================
   UPDATE PHONE NUMBER
   ========================================================= */

export async function updateTruecallerNumber(
    numberId: string | number,
    number: string,
    group?: string,
): Promise<TruecallerNumberResult> {
    const response = await api.put(
        `${BASE}/numbers/${numberId}`,
        {
            number,
            group: group ?? "general",
        },
    );

    return response.data;
}


/* =========================================================
   DELETE PHONE NUMBER
   ========================================================= */

export async function deleteTruecallerNumber(
    numberId: string | number,
): Promise<TruecallerNumberResult> {
    const response = await api.delete(
        `${BASE}/numbers/${numberId}`,
    );

    return response.data;
}


/* =========================================================
   TOGGLE PHONE NUMBER
   ========================================================= */

export async function toggleTruecallerNumber(
    numberId: string | number,
): Promise<TruecallerNumberResult> {
    const response = await api.patch(
        `${BASE}/numbers/${numberId}/toggle`,
    );

    return response.data;
}


/* =========================================================
   STATISTICS
   ========================================================= */

export async function getTruecallerStatistics(
    params?: Record<string, any>,
) {
    const response = await api.get(
        `${BASE}/statistics`,
        {
            params,
        },
    );

    return response.data;
}