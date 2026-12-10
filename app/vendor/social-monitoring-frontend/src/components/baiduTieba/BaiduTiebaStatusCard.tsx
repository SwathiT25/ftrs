import { formatDateTime as formatIst } from "../../utils/dateTime";
import {
    Box,
    Card,
    CardContent,
    Divider,
    Stack,
    Typography,
} from "@mui/material";

import {
    CheckCircleRounded as CheckCircleRoundedIcon,
    ErrorRounded as ErrorRoundedIcon,
    PlayCircleRounded as PlayCircleRoundedIcon,
    WarningRounded as WarningRoundedIcon,
} from "@mui/icons-material";

import { DashboardTheme } from "../../theme/dashboard";


type BaiduTiebaPipeline = {
    pipeline_name?: string;
    pipeline?: string;
    scraper_name?: string;
    scraper?: string;

    status?: string;
    run_status?: string;
    pipeline_status?: string;

    started_at?: string | null;
    start_time?: string | null;
    run_started_at?: string | null;

    finished_at?: string | null;
    completed_at?: string | null;
    ended_at?: string | null;
    end_time?: string | null;

    duration?: number | string | null;
    duration_seconds?: number | string | null;
    run_duration_seconds?: number | string | null;

    items_processed?: number | null;
    processed?: number | null;
    records_processed?: number | null;

    rows_collected?: number | null;
    items_found?: number | null;
    items_loaded?: number | null;
    records_collected?: number | null;

    duplicates_skipped?: number | null;
    duplicates?: number | null;
    duplicate_count?: number | null;

    warnings?: number | null;
    warning_count?: number | null;

    errors?: number | null;
    error_count?: number | null;

    rows_inserted?: number | null;
    saved?: number | null;
    items_saved?: number | null;
    inserted?: number | null;

    error_message?: string | null;
    error?: string | null;
    last_error?: string | null;
    failure_reason?: string | null;
    status_message?: string | null;
    message?: string | null;
    debug_message?: string | null;

    error_details?: string | null;
    debug_info?: string | null;

    [key: string]: unknown;
};


interface Props {
    pipeline: BaiduTiebaPipeline;
}


const STATUS = {
    SUCCESS: "SUCCESS",
    PARTIAL: "PARTIAL",
    FAILED: "FAILED",
    RUNNING: "RUNNING",
    NO_RUN: "NO_RUN",
} as const;


function normalizeStatus(value: unknown): string {
    const status = String(value ?? "")
        .trim()
        .toUpperCase()
        .replace(/[\s-]+/g, "_");

    if (status === "PARTIAL_SUCCESS") {
        return STATUS.PARTIAL;
    }

    if (status === "SUCCESS") {
        return STATUS.SUCCESS;
    }

    if (status === "RUNNING") {
        return STATUS.RUNNING;
    }

    if (
        status === "FAILED" ||
        status === "FAILURE" ||
        status === "ERROR"
    ) {
        return STATUS.FAILED;
    }

    return status || STATUS.NO_RUN;
}


function getStatusLabel(status: string): string {
    switch (status) {
        case STATUS.SUCCESS:
            return "SUCCESS";

        case STATUS.PARTIAL:
            return "PARTIAL";

        case STATUS.FAILED:
            return "FAILED";

        case STATUS.RUNNING:
            return "RUNNING";

        default:
            return "NO RUN";
    }
}


function getStatusColor(status: string): string {
    switch (status) {
        case STATUS.SUCCESS:
            return "#16a34a";

        case STATUS.PARTIAL:
            return "#f59e0b";

        case STATUS.FAILED:
            return "#dc2626";

        case STATUS.RUNNING:
            return "#2563eb";

        default:
            return "#64748b";
    }
}


function getStatusBackground(status: string): string {
    switch (status) {
        case STATUS.SUCCESS:
            return "rgba(22, 163, 74, 0.12)";

        case STATUS.PARTIAL:
            return "rgba(245, 158, 11, 0.14)";

        case STATUS.FAILED:
            return "rgba(220, 38, 38, 0.12)";

        case STATUS.RUNNING:
            return "rgba(37, 99, 235, 0.12)";

        default:
            return "rgba(100, 116, 139, 0.12)";
    }
}


function getStatusIcon(status: string) {
    switch (status) {
        case STATUS.SUCCESS:
            return (
                <CheckCircleRoundedIcon
                    sx={{ fontSize: 20 }}
                />
            );

        case STATUS.PARTIAL:
            return (
                <WarningRoundedIcon
                    sx={{ fontSize: 20 }}
                />
            );

        case STATUS.FAILED:
            return (
                <ErrorRoundedIcon
                    sx={{ fontSize: 20 }}
                />
            );

        case STATUS.RUNNING:
            return (
                <PlayCircleRoundedIcon
                    sx={{ fontSize: 20 }}
                />
            );

        default:
            return (
                <WarningRoundedIcon
                    sx={{ fontSize: 20 }}
                />
            );
    }
}


function firstValue(
    pipeline: BaiduTiebaPipeline,
    ...keys: string[]
): unknown {
    for (const key of keys) {
        const value = pipeline[key];

        if (
            value !== undefined &&
            value !== null &&
            value !== ""
        ) {
            return value;
        }
    }

    return undefined;
}


function toNumber(
    pipeline: BaiduTiebaPipeline,
    ...keys: string[]
): number {
    const value = firstValue(
        pipeline,
        ...keys,
    );

    if (
        typeof value === "number" &&
        Number.isFinite(value)
    ) {
        return value;
    }

    if (
        typeof value === "string" &&
        value.trim() !== ""
    ) {
        const parsed = Number(value);

        if (Number.isFinite(parsed)) {
            return parsed;
        }
    }

    return 0;
}


function formatDate(value: unknown): string {
    return formatIst(value as string, "ist", "—");
}


function formatDuration(
    pipeline: BaiduTiebaPipeline,
): string {
    const directDuration = firstValue(
        pipeline,
        "duration_seconds",
        "run_duration_seconds",
        "duration",
    );

    if (
        typeof directDuration === "number" &&
        Number.isFinite(directDuration)
    ) {
        return formatSeconds(directDuration);
    }

    if (
        typeof directDuration === "string" &&
        directDuration.trim() !== ""
    ) {
        const numericDuration = Number(
            directDuration,
        );

        if (Number.isFinite(numericDuration)) {
            return formatSeconds(
                numericDuration,
            );
        }
    }

    const startedAt = firstValue(
        pipeline,
        "started_at",
        "start_time",
        "run_started_at",
    );

    const finishedAt = firstValue(
        pipeline,
        "finished_at",
        "completed_at",
        "ended_at",
        "end_time",
    );

    if (!startedAt || !finishedAt) {
        return "—";
    }

    const start = new Date(
        String(startedAt),
    ).getTime();

    const finish = new Date(
        String(finishedAt),
    ).getTime();

    if (
        !Number.isFinite(start) ||
        !Number.isFinite(finish)
    ) {
        return "—";
    }

    const seconds = Math.max(
        0,
        (finish - start) / 1000,
    );

    return formatSeconds(seconds);
}


function formatSeconds(
    seconds: number,
): string {
    if (seconds < 60) {
        return `${seconds.toFixed(1)}s`;
    }

    const minutes = Math.floor(
        seconds / 60,
    );

    const remainingSeconds = Math.round(
        seconds % 60,
    );

    if (minutes < 60) {
        return `${minutes}m ${remainingSeconds}s`;
    }

    const hours = Math.floor(
        minutes / 60,
    );

    const remainingMinutes =
        minutes % 60;

    return `${hours}h ${remainingMinutes}m`;
}


function getErrorDetails(
    pipeline: BaiduTiebaPipeline,
): string {
    const values = [
        pipeline.error_message,
        pipeline.error,
        pipeline.last_error,
        pipeline.failure_reason,
        pipeline.status_message,
        pipeline.debug_message,
        pipeline.error_details,
        pipeline.debug_info,
    ];

    const messages = values
        .filter(
            (value) =>
                value !== undefined &&
                value !== null &&
                String(value).trim() !== "",
        )
        .map(
            (value) =>
                String(value).trim(),
        );

    return [
        ...new Set(messages),
    ].join("\n");
}


function Metric({
    label,
    value,
    warning = false,
    error = false,
}: {
    label: string;
    value: string | number;
    warning?: boolean;
    error?: boolean;
}) {
    return (
        <Box
            sx={{
                display: "flex",
                justifyContent:
                    "space-between",
                alignItems: "center",
                gap: 2,
            }}
        >
            <Typography
                variant="body2"
                color="text.secondary"
            >
                {label}
            </Typography>

            <Typography
                variant="body2"
                sx={{
                    fontWeight: 700,
                    color: error
                        ? "error.main"
                        : warning
                            ? "#f59e0b"
                            : "text.primary",
                    textAlign: "right",
                }}
            >
                {value}
            </Typography>
        </Box>
    );
}


export default function BaiduTiebaStatusCard({
    pipeline,
}: Props) {
    const status = normalizeStatus(
        firstValue(
            pipeline,
            "status",
            "run_status",
            "pipeline_status",
        ),
    );

    const statusLabel =
        getStatusLabel(status);

    const statusColor =
        getStatusColor(status);

    const statusBackground =
        getStatusBackground(status);

    const rawPipelineName =
        String(
            firstValue(
                pipeline,
                "pipeline_name",
                "pipeline",
                "scraper_name",
                "scraper",
            ) ??
                "Baidu Tieba Keyword Monitor",
        );

    // "baidu_tieba_keyword_scraper" -> "Baidu Tieba Keyword Scraper" (as on
    // the other platforms' cards).
    const pipelineName = rawPipelineName
        .replaceAll("_", " ")
        .replace(/\b\w/g, (c) => c.toUpperCase());

    const startedAt =
        firstValue(
            pipeline,
            "started_at",
            "start_time",
            "run_started_at",
        );

    const finishedAt =
        firstValue(
            pipeline,
            "finished_at",
            "completed_at",
            "ended_at",
            "end_time",
        );

    const itemsProcessed =
        toNumber(
            pipeline,
            "items_processed",
            "processed",
            "records_processed",
        );

    const rowsCollected =
        toNumber(
            pipeline,
            "rows_collected",
            "items_found",
            "items_loaded",
            "records_collected",
        );

    const duplicates =
        toNumber(
            pipeline,
            "duplicates_skipped",
            "duplicates",
            "duplicate_count",
        );

    const warnings =
        toNumber(
            pipeline,
            "warnings",
            "warning_count",
        );

    const errors =
        toNumber(
            pipeline,
            "errors",
            "error_count",
        );

    const rowsInserted =
        toNumber(
            pipeline,
            "rows_inserted",
            "saved",
            "items_saved",
            "inserted",
        );

    const duration =
        formatDuration(pipeline);

    const errorDetails =
        getErrorDetails(pipeline);

    return (
        <Card
            elevation={0}
            sx={{
                border: 1,
                borderColor:
                    status === STATUS.FAILED
                        ? "error.main"
                        : status === STATUS.PARTIAL
                            ? "#f59e0b"
                            : "divider",
                borderRadius:
                    DashboardTheme.borderRadius,
                height: "100%",
                overflow: "hidden",
            }}
        >
            <CardContent
                sx={{
                    p: 3,
                }}
            >
                <Stack spacing={2.5}>
                    {/* HEADER */}

                    <Box
                        sx={{
                            display: "flex",
                            alignItems: "center",
                            justifyContent:
                                "space-between",
                            gap: 2,
                        }}
                    >
                        <Box
                            sx={{
                                minWidth: 0,
                            }}
                        >
                            <Typography
                                variant="h6"
                                sx={{
                                    fontWeight: 800,
                                    overflow:
                                        "hidden",
                                    textOverflow:
                                        "ellipsis",
                                    whiteSpace:
                                        "nowrap",
                                }}
                            >
                                {pipelineName}
                            </Typography>

                            <Typography
                                variant="caption"
                                color="text.secondary"
                            >
                                Latest pipeline run
                            </Typography>
                        </Box>

                        {/* STATUS */}

                        <Box
                            sx={{
                                display: "inline-flex",
                                alignItems: "center",
                                gap: 0.75,
                                px: 1.5,
                                py: 0.75,
                                borderRadius: 10,
                                backgroundColor:
                                    statusBackground,
                                color:
                                    statusColor,
                                fontSize: 12,
                                fontWeight: 800,
                                flexShrink: 0,
                            }}
                        >
                            {getStatusIcon(
                                status,
                            )}

                            {statusLabel}
                        </Box>
                    </Box>

                    <Divider />

                    {/* TIME */}

                    <Stack spacing={1.75}>
                        <Metric
                            label="Started At"
                            value={formatDate(
                                startedAt,
                            )}
                        />

                        <Metric
                            label="Finished At"
                            value={formatDate(
                                finishedAt,
                            )}
                        />

                        <Metric
                            label="Total Run Time"
                            value={duration}
                        />
                    </Stack>

                    <Divider />

                    {/* COUNTERS */}

                    <Stack spacing={1.75}>
                        <Metric
                            label="Items Processed"
                            value={
                                itemsProcessed
                            }
                        />

                        <Metric
                            label="Rows Collected"
                            value={
                                rowsCollected
                            }
                        />

                        <Metric
                            label="Duplicates Skipped"
                            value={duplicates}
                        />

                        <Metric
                            label="Warnings"
                            value={warnings}
                            warning={
                                warnings > 0
                            }
                        />

                        <Metric
                            label="Errors"
                            value={errors}
                            error={
                                errors > 0
                            }
                        />

                        <Metric
                            label="Rows Inserted"
                            value={
                                rowsInserted
                            }
                        />
                    </Stack>

                    {/* DEBUG / ERROR DETAILS */}

                    {errorDetails && (
                        <>
                            <Divider />

                            <Box
                                sx={{
                                    p: 2,
                                    borderRadius: 1,
                                    backgroundColor:
                                        status ===
                                        STATUS.FAILED
                                            ? "rgba(220, 38, 38, 0.08)"
                                            : "rgba(245, 158, 11, 0.08)",
                                    border: 1,
                                    borderColor:
                                        status ===
                                        STATUS.FAILED
                                            ? "rgba(220, 38, 38, 0.35)"
                                            : "rgba(245, 158, 11, 0.35)",
                                }}
                            >
                                <Stack
                                    spacing={1}
                                >
                                    <Typography
                                        variant="subtitle2"
                                        sx={{
                                            fontWeight: 800,
                                            color:
                                                status ===
                                                STATUS.FAILED
                                                    ? "error.main"
                                                    : "#f59e0b",
                                        }}
                                    >
                                        {status ===
                                        STATUS.FAILED
                                            ? "Error / Debug Details"
                                            : "Warning / Debug Details"}
                                    </Typography>

                                    <Typography
                                        variant="body2"
                                        sx={{
                                            whiteSpace:
                                                "pre-wrap",
                                            wordBreak:
                                                "break-word",
                                            fontFamily:
                                                "monospace",
                                            fontSize: 12,
                                            lineHeight: 1.6,
                                        }}
                                    >
                                        {
                                            errorDetails
                                        }
                                    </Typography>
                                </Stack>
                            </Box>
                        </>
                    )}
                </Stack>
            </CardContent>
        </Card>
    );
}