import { formatDateTime } from "../../utils/dateTime";
import {
    Box,
    Card,
    CardContent,
    Grid,
    Stack,
    Table,
    TableBody,
    TableCell,
    TableHead,
    TableRow,
    Typography,
} from "@mui/material";

import {
    CheckCircleRounded as CheckCircleRoundedIcon,
    ErrorRounded as ErrorRoundedIcon,
    HubRounded as HubRoundedIcon,
    PlayCircleRounded as PlayCircleRoundedIcon,
    PublicRounded as PublicRoundedIcon,
    PhoneRounded as PhoneRoundedIcon,
    VerifiedRounded as VerifiedRoundedIcon,
    CalendarMonthRounded as CalendarMonthRoundedIcon,
    WarningRounded as WarningRoundedIcon,
} from "@mui/icons-material";

import { useQuery } from "@tanstack/react-query";
import axios from "axios";

import { getTruecallerOverview } from "../../services/truecaller";
import type {
    TruecallerContentCollected,
    TruecallerOverviewResponse,
    TruecallerRecentNumber,
} from "../../types/truecaller";

import MetricCard from "../../components/dashboard/MetricCard";
import SystemHealthBanner from "../../components/dashboard/SystemHealthBanner";
import { DashboardTheme } from "../../theme/dashboard";

type AnyPipeline = Record<string, any>;

const STATUS = {
    SUCCESS: "SUCCESS",
    PARTIAL: "PARTIAL",
    PARTIAL_SUCCESS: "PARTIAL_SUCCESS",
    FAILED: "FAILED",
    FAILURE: "FAILURE",
    RUNNING: "RUNNING",
} as const;

function normalizeStatus(value: unknown): string {
    const status = String(value ?? "")
        .trim()
        .toUpperCase()
        .replace(/[\s-]+/g, "_");

    if (status === "PARTIAL_SUCCESS") return STATUS.PARTIAL;
    if (status === "SUCCESS") return STATUS.SUCCESS;
    if (status === "RUNNING") return STATUS.RUNNING;
    if (status === "FAILED" || status === "FAILURE") return STATUS.FAILED;

    return status || "NO_RUN";
}

function statusLabel(status: string): string {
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

function statusColor(status: string): string {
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

function toNumber(...values: unknown[]): number {
    for (const value of values) {
        if (typeof value === "number" && Number.isFinite(value)) {
            return value;
        }

        if (
            typeof value === "string" &&
            value.trim() !== "" &&
            Number.isFinite(Number(value))
        ) {
            return Number(value);
        }
    }

    return 0;
}

function firstValue(
    obj: AnyPipeline,
    ...keys: string[]
): unknown {
    for (const key of keys) {
        if (
            obj[key] !== undefined &&
            obj[key] !== null
        ) {
            return obj[key];
        }
    }

    return undefined;
}

function formatDate(value: unknown): string {
    if (!value) return "—";

    const date = new Date(String(value));

    if (Number.isNaN(date.getTime())) {
        return String(value);
    }

    return formatDateTime(date, "utc");
}

function formatDuration(
    startedAt: unknown,
    finishedAt: unknown,
    durationValue?: unknown,
): string {
    const directDuration = toNumber(durationValue);

    if (directDuration > 0) {
        if (directDuration < 60) {
            return `${directDuration.toFixed(1)}s`;
        }

        const minutes = Math.floor(directDuration / 60);
        const seconds = Math.round(directDuration % 60);

        return `${minutes}m ${seconds}s`;
    }

    if (!startedAt || !finishedAt) {
        return "—";
    }

    const start = new Date(String(startedAt)).getTime();
    const finish = new Date(String(finishedAt)).getTime();

    if (!Number.isFinite(start) || !Number.isFinite(finish)) {
        return "—";
    }

    const seconds = Math.max(0, (finish - start) / 1000);

    if (seconds < 60) {
        return `${seconds.toFixed(1)}s`;
    }

    const minutes = Math.floor(seconds / 60);
    const remainingSeconds = Math.round(seconds % 60);

    return `${minutes}m ${remainingSeconds}s`;
}

function extractErrorText(pipeline: AnyPipeline): string {
    const candidates = [
        pipeline.error_message,
        pipeline.error,
        pipeline.last_error,
        pipeline.failure_reason,
        pipeline.status_message,
        pipeline.message,
        pipeline.debug_message,
    ];

    const messages = candidates
        .filter(
            (value) =>
                value !== undefined &&
                value !== null &&
                String(value).trim() !== "",
        )
        .map((value) => String(value).trim());

    return [...new Set(messages)].join("\n");
}

function getLatestPipeline(
    pipelines: AnyPipeline[],
): AnyPipeline | null {
    if (!pipelines.length) {
        return null;
    }

    return [...pipelines].sort((a, b) => {
        const aTime = new Date(
            String(
                firstValue(
                    a,
                    "finished_at",
                    "completed_at",
                    "ended_at",
                    "started_at",
                    "created_at",
                ) ?? "",
            ),
        ).getTime();

        const bTime = new Date(
            String(
                firstValue(
                    b,
                    "finished_at",
                    "completed_at",
                    "ended_at",
                    "started_at",
                    "created_at",
                ) ?? "",
            ),
        ).getTime();

        return bTime - aTime;
    })[0];
}

function getErrorMessage(error: unknown): string {
    if (axios.isAxiosError(error)) {
        const status = error.response?.status;

        const backendDetail =
            error.response?.data?.detail ??
            error.response?.data?.message ??
            error.response?.data?.error;

        if (backendDetail) {
            return status
                ? `API error ${status}: ${String(backendDetail)}`
                : String(backendDetail);
        }

        if (status) {
            return `API request failed with HTTP ${status}.`;
        }

        if (error.request) {
            return "Cannot connect to the Truecaller backend.";
        }

        return error.message || "Truecaller API request failed.";
    }

    if (error instanceof Error) {
        return error.message;
    }

    return "Unknown Truecaller API error.";
}

function RunMetric({
    label,
    value,
    error = false,
    warning = false,
}: {
    label: string;
    value: string | number;
    error?: boolean;
    warning?: boolean;
}) {
    return (
        <Box>
            <Typography
                variant="caption"
                color="text.secondary"
            >
                {label}
            </Typography>

            <Typography
                sx={{
                    fontWeight: 700,
                    color: error
                        ? "error.main"
                        : warning
                            ? "#f59e0b"
                            : "text.primary",
                }}
            >
                {value}
            </Typography>
        </Box>
    );
}

function LatestRunCard({
    pipeline,
}: {
    pipeline: AnyPipeline | null;
}) {
    const status = normalizeStatus(
        pipeline
            ? firstValue(
                pipeline,
                "status",
                "run_status",
                "pipeline_status",
            )
            : "",
    );

    const startedAt = pipeline
        ? firstValue(
            pipeline,
            "started_at",
            "start_time",
            "run_started_at",
        )
        : undefined;

    const finishedAt = pipeline
        ? firstValue(
            pipeline,
            "finished_at",
            "completed_at",
            "ended_at",
            "end_time",
        )
        : undefined;

    const itemsProcessed = toNumber(
        pipeline?.items_processed,
        pipeline?.processed,
        pipeline?.records_processed,
    );

    const rowsCollected = toNumber(
        pipeline?.rows_collected,
        pipeline?.items_found,
        pipeline?.items_loaded,
        pipeline?.records_collected,
    );

    const duplicates = toNumber(
        pipeline?.duplicates_skipped,
        pipeline?.duplicates,
        pipeline?.duplicate_count,
    );

    const warnings = toNumber(
        pipeline?.warnings,
        pipeline?.warning_count,
    );

    const errors = toNumber(
        pipeline?.errors,
        pipeline?.error_count,
    );

    const rowsInserted = toNumber(
        pipeline?.rows_inserted,
        pipeline?.saved,
        pipeline?.items_saved,
        pipeline?.inserted,
    );

    const duration = formatDuration(
        startedAt,
        finishedAt,
        firstValue(
            pipeline ?? {},
            "duration_seconds",
            "duration",
            "run_duration_seconds",
        ),
    );

    const errorText = pipeline
        ? extractErrorText(pipeline)
        : "";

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
                borderRadius: DashboardTheme.borderRadius,
                height: "100%",
            }}
        >
            <CardContent sx={{ p: 3 }}>
                <Stack spacing={3}>
                    <Box
                        sx={{
                            display: "flex",
                            alignItems: "center",
                            justifyContent: "space-between",
                            gap: 2,
                        }}
                    >
                        <Typography
                            variant="h5"
                            sx={{ fontWeight: 800 }}
                        >
                            Truecaller Phone Number Collector
                        </Typography>

                        <Box
                            sx={{
                                px: 1.5,
                                py: 0.75,
                                borderRadius: 10,
                                backgroundColor: `${statusColor(status)}22`,
                                color: statusColor(status),
                                fontSize: 13,
                                fontWeight: 800,
                                whiteSpace: "nowrap",
                            }}
                        >
                            {statusLabel(status)}
                        </Box>
                    </Box>

                    {!pipeline ? (
                        <Typography color="text.secondary">
                            No pipeline run has been recorded yet.
                        </Typography>
                    ) : (
                        <>
                            <Grid container spacing={3}>
                                <Grid size={{ xs: 12, md: 6 }}>
                                    <RunMetric
                                        label="Started At"
                                        value={formatDate(startedAt)}
                                    />
                                </Grid>

                                <Grid size={{ xs: 12, md: 6 }}>
                                    <RunMetric
                                        label="Finished At"
                                        value={formatDate(finishedAt)}
                                    />
                                </Grid>

                                <Grid size={{ xs: 12, md: 6 }}>
                                    <RunMetric
                                        label="Total Run Time"
                                        value={duration}
                                    />
                                </Grid>

                                <Grid size={{ xs: 12, md: 6 }}>
                                    <RunMetric
                                        label="Items Processed"
                                        value={itemsProcessed}
                                    />
                                </Grid>

                                <Grid size={{ xs: 12, md: 6 }}>
                                    <RunMetric
                                        label="Rows Collected"
                                        value={rowsCollected}
                                    />
                                </Grid>

                                <Grid size={{ xs: 12, md: 6 }}>
                                    <RunMetric
                                        label="Duplicates Skipped"
                                        value={duplicates}
                                    />
                                </Grid>

                                <Grid size={{ xs: 12, md: 6 }}>
                                    <RunMetric
                                        label="Warnings"
                                        value={warnings}
                                        warning={warnings > 0}
                                    />
                                </Grid>

                                <Grid size={{ xs: 12, md: 6 }}>
                                    <RunMetric
                                        label="Errors"
                                        value={errors}
                                        error={errors > 0}
                                    />
                                </Grid>

                                <Grid size={{ xs: 12 }}>
                                    <RunMetric
                                        label="Rows Inserted"
                                        value={rowsInserted}
                                    />
                                </Grid>
                            </Grid>

                            {errorText && (
                                <Box
                                    sx={{
                                        p: 2,
                                        borderRadius: 2,
                                        backgroundColor:
                                            "rgba(211, 47, 47, 0.08)",
                                        border: 1,
                                        borderColor:
                                            "rgba(211, 47, 47, 0.35)",
                                    }}
                                >
                                    <Stack spacing={1}>
                                        <Typography
                                            variant="subtitle2"
                                            sx={{
                                                fontWeight: 800,
                                                color: "error.main",
                                            }}
                                        >
                                            Error / Debug Details
                                        </Typography>

                                        <Typography
                                            variant="body2"
                                            sx={{
                                                whiteSpace: "pre-wrap",
                                                wordBreak: "break-word",
                                                fontFamily: "monospace",
                                            }}
                                        >
                                            {errorText}
                                        </Typography>
                                    </Stack>
                                </Box>
                            )}
                        </>
                    )}
                </Stack>
            </CardContent>
        </Card>
    );
}

function formatCollected(value: unknown): string {
    if (!value) return "—";
    const d = new Date(String(value));
    return Number.isNaN(d.getTime()) ? String(value) : formatDateTime(d, "utc");
}

function ContentCollectedSection({
    content,
    recent,
    topCountries,
}: {
    content: TruecallerContentCollected | undefined;
    recent: TruecallerRecentNumber[];
    topCountries: { country: string; numbers: number }[];
}) {
    return (
        <>
            <Typography
                variant="h5"
                sx={{ fontWeight: 700, mb: 1, mt: 4 }}
            >
                Content Collected
            </Typography>

            <Typography
                variant="body2"
                color="text.secondary"
                sx={{ mb: 3 }}
            >
                Unique phone numbers collected (deduplicated by E.164). Last
                collection: {formatCollected(content?.last_collection)}
            </Typography>

            <Grid container spacing={3} sx={{ mb: 4 }}>
                <Grid size={{ xs: 6, md: 3 }}>
                    <MetricCard
                        title="Numbers Collected"
                        subtitle="Unique phone numbers"
                        value={content?.total_numbers ?? 0}
                        color="#2563eb"
                        icon={<PhoneRoundedIcon />}
                    />
                </Grid>

                <Grid size={{ xs: 6, md: 3 }}>
                    <MetricCard
                        title="Valid Numbers"
                        subtitle="Pass number validation"
                        value={content?.valid_numbers ?? 0}
                        color="#16a34a"
                        icon={<VerifiedRoundedIcon />}
                    />
                </Grid>

                <Grid size={{ xs: 6, md: 3 }}>
                    <MetricCard
                        title="Countries"
                        subtitle="Distinct numbering regions"
                        value={content?.countries ?? 0}
                        color="#7c3aed"
                        icon={<PublicRoundedIcon />}
                    />
                </Grid>

                <Grid size={{ xs: 6, md: 3 }}>
                    <MetricCard
                        title="This Month"
                        subtitle="New numbers collected this month"
                        value={content?.collected_this_month ?? 0}
                        color="#f59e0b"
                        icon={<CalendarMonthRoundedIcon />}
                    />
                </Grid>
            </Grid>

            <Grid container spacing={3} sx={{ mb: 4 }}>
                <Grid size={{ xs: 12, lg: 8 }}>
                    <Card
                        elevation={0}
                        sx={{
                            border: 1,
                            borderColor: "divider",
                            borderRadius: DashboardTheme.borderRadius,
                            height: "100%",
                        }}
                    >
                        <CardContent sx={{ p: 3 }}>
                            <Typography
                                variant="h6"
                                sx={{ fontWeight: 800, mb: 2 }}
                            >
                                Recently Collected
                            </Typography>

                            {recent.length === 0 ? (
                                <Typography color="text.secondary">
                                    No phone numbers collected yet.
                                </Typography>
                            ) : (
                                <Table size="small">
                                    <TableHead>
                                        <TableRow>
                                            <TableCell>Number</TableCell>
                                            <TableCell>Country</TableCell>
                                            <TableCell>Carrier</TableCell>
                                            <TableCell>Line type</TableCell>
                                            <TableCell>Collected</TableCell>
                                        </TableRow>
                                    </TableHead>
                                    <TableBody>
                                        {recent.map((r) => (
                                            <TableRow key={r.number}>
                                                <TableCell sx={{ fontWeight: 700 }}>
                                                    {r.number}
                                                </TableCell>
                                                <TableCell>
                                                    {r.country_name || r.country_iso || "—"}
                                                </TableCell>
                                                <TableCell>{r.carrier || "—"}</TableCell>
                                                <TableCell>{r.line_type || "—"}</TableCell>
                                                <TableCell>
                                                    {formatCollected(r.collected_time)}
                                                </TableCell>
                                            </TableRow>
                                        ))}
                                    </TableBody>
                                </Table>
                            )}
                        </CardContent>
                    </Card>
                </Grid>

                <Grid size={{ xs: 12, lg: 4 }}>
                    <Card
                        elevation={0}
                        sx={{
                            border: 1,
                            borderColor: "divider",
                            borderRadius: DashboardTheme.borderRadius,
                            height: "100%",
                        }}
                    >
                        <CardContent sx={{ p: 3 }}>
                            <Typography
                                variant="h6"
                                sx={{ fontWeight: 800, mb: 2 }}
                            >
                                Top Countries
                            </Typography>

                            {topCountries.length === 0 ? (
                                <Typography color="text.secondary">
                                    No data yet.
                                </Typography>
                            ) : (
                                <Stack spacing={1.5}>
                                    {topCountries.map((c) => (
                                        <Box
                                            key={c.country}
                                            sx={{
                                                display: "flex",
                                                justifyContent: "space-between",
                                            }}
                                        >
                                            <Typography variant="body2" sx={{ fontWeight: 600 }}>
                                                {c.country}
                                            </Typography>
                                            <Typography variant="body2" color="text.secondary">
                                                {Number(c.numbers).toLocaleString()}
                                            </Typography>
                                        </Box>
                                    ))}
                                </Stack>
                            )}
                        </CardContent>
                    </Card>
                </Grid>
            </Grid>
        </>
    );
}

export default function TruecallerOverviewPage() {
    const {
        data,
        isLoading,
        error,
        refetch,
    } = useQuery<TruecallerOverviewResponse>({
        queryKey: ["truecaller-overview"],
        queryFn: getTruecallerOverview,
        refetchInterval: 15_000,
    });

    if (isLoading) {
        return (
            <Box sx={{ p: 2 }}>
                <Typography
                    variant="h3"
                    sx={{ fontWeight: 800, mb: 1 }}
                >
                    Truecaller Overview
                </Typography>

                <Typography color="text.secondary">
                    Loading latest pipeline run...
                </Typography>
            </Box>
        );
    }

    if (error) {
        return (
            <Box sx={{ p: 2 }}>
                <Typography
                    variant="h3"
                    sx={{ fontWeight: 800, mb: 1 }}
                >
                    Truecaller Overview
                </Typography>

                <Card
                    elevation={0}
                    sx={{
                        border: 1,
                        borderColor: "error.main",
                        borderRadius: DashboardTheme.borderRadius,
                    }}
                >
                    <CardContent>
                        <Typography
                            variant="h6"
                            color="error"
                            sx={{ fontWeight: 800, mb: 1 }}
                        >
                            Failed to load Truecaller pipeline data
                        </Typography>

                        <Typography
                            color="error"
                            sx={{
                                whiteSpace: "pre-wrap",
                                mb: 2,
                            }}
                        >
                            {getErrorMessage(error)}
                        </Typography>

                        <Box
                            component="button"
                            onClick={() => refetch()}
                            sx={{
                                border: 0,
                                borderRadius: 1,
                                px: 2,
                                py: 1,
                                cursor: "pointer",
                                fontWeight: 700,
                                backgroundColor: "primary.main",
                                color: "primary.contrastText",
                            }}
                        >
                            Retry
                        </Box>
                    </CardContent>
                </Card>
            </Box>
        );
    }

    const rawPipelines =
        ((data as any)?.pipelines ?? []) as AnyPipeline[];

    const latestRun = getLatestPipeline(rawPipelines);

    const latestStatus = normalizeStatus(
        latestRun
            ? firstValue(
                latestRun,
                "status",
                "run_status",
                "pipeline_status",
            )
            : "",
    );

    const healthy =
        latestStatus === STATUS.SUCCESS;

    const running =
        latestStatus === STATUS.RUNNING;

    const failed =
        latestStatus === STATUS.FAILED;

    const partial =
        latestStatus === STATUS.PARTIAL;

    return (
        <Box>
            <Box sx={{ mb: 4 }}>
                <Typography
                    variant="h3"
                    sx={{
                        fontWeight: 800,
                        mb: 1,
                    }}
                >
                    Truecaller Overview
                </Typography>

                <Typography
                    variant="body1"
                    color="text.secondary"
                >
                    Content collected and latest execution status of Truecaller phone-number monitoring.
                </Typography>
            </Box>

            <SystemHealthBanner
                healthy={healthy}
                running={running}
                failed={failed || partial}
            />

            <Typography
                variant="h5"
                sx={{
                    fontWeight: 700,
                    mb: 3,
                    mt: 4,
                }}
            >
                Pipeline Status
            </Typography>

            <Grid
                container
                spacing={3}
                sx={{ mb: 4 }}
            >
                <Grid size={{ xs: 6, md: 3 }}>
                    <MetricCard
                        title="Platform"
                        subtitle="Truecaller"
                        value={1}
                        color="#2563eb"
                        icon={<PublicRoundedIcon />}
                    />
                </Grid>

                <Grid size={{ xs: 6, md: 3 }}>
                    <MetricCard
                        title="Pipelines"
                        subtitle="Configured monitoring pipelines"
                        value={rawPipelines.length || 1}
                        color="#7c3aed"
                        icon={<HubRoundedIcon />}
                    />
                </Grid>

                <Grid size={{ xs: 6, md: 3 }}>
                    <MetricCard
                        title="Latest Status"
                        subtitle="Most recent pipeline run"
                        value={
                            latestStatus === STATUS.SUCCESS
                                ? 1
                                : latestStatus === STATUS.PARTIAL
                                    ? 2
                                    : latestStatus === STATUS.FAILED
                                        ? 3
                                        : 0
                        }
                        color={statusColor(latestStatus)}
                        icon={
                            latestStatus === STATUS.SUCCESS
                                ? <CheckCircleRoundedIcon />
                                : latestStatus === STATUS.PARTIAL
                                    ? <WarningRoundedIcon />
                                    : latestStatus === STATUS.FAILED
                                        ? <ErrorRoundedIcon />
                                        : <PlayCircleRoundedIcon />
                        }
                    />
                </Grid>

                <Grid size={{ xs: 6, md: 3 }}>
                    <MetricCard
                        title="Errors"
                        subtitle="Errors recorded in latest run"
                        value={toNumber(
                            latestRun?.errors,
                            latestRun?.error_count,
                        )}
                        color="#dc2626"
                        icon={<ErrorRoundedIcon />}
                    />
                </Grid>
            </Grid>

            <ContentCollectedSection
                content={data?.content_collected ?? data?.executive}
                recent={data?.recent_numbers ?? []}
                topCountries={data?.top_countries ?? []}
            />

            <LatestRunCard pipeline={latestRun} />
        </Box>
    );
}