import { formatDateTime as formatIst } from "../../utils/dateTime";
import {
    Box,
    Card,
    CardContent,
    Typography,
    Chip,
    Skeleton,
    Tooltip,
    Grid,
} from "@mui/material";
import {
    StorageRounded as ScrapingIcon,
    TranslateRounded as TranslationIcon,
    HubRounded as EmbeddingIcon,
    AccessTimeRounded as ClockIcon,
    CheckCircleRounded as DoneIcon,
    HourglassTopRounded as RunningIcon,
    ErrorRounded as ErrorIcon,
    RadioButtonUncheckedRounded as PendingIcon,
} from "@mui/icons-material";
import { DashboardTheme } from "../../theme/dashboard";

// ── Types ────────────────────────────────────────────────────────────────────

interface ProcessStage {
    status: string;
    duration_seconds: number | null;
    duration_label: string;
    pct_of_total: number;
    started_at: string | null;
    finished_at: string | null;
    items_collected?: number;
    items_processed?: number;
    vectors_generated?: number;
}

interface ProcessPipelineSummary {
    run_id: string | null;
    platform: string;
    overall_status: string;
    started_at: string | null;
    finished_at: string | null;
    total_duration_seconds: number | null;
    total_duration_label: string;
    scraping: ProcessStage;
    translation: ProcessStage;
    embedding: ProcessStage;
    /** Set when the newest run timed out and this summary is the last finished run instead. */
    latest_attempt?: { run_id: string | null; started_at: string | null; status: string } | null;
}

interface Props {
    data: ProcessPipelineSummary | null;
    isLoading?: boolean;
}

// ── Helpers ───────────────────────────────────────────────────────────────────

const STATUS_META: Record<string, { color: string; bgColor: string; icon: React.ReactNode; label: string }> = {
    SUCCESS: { color: "#16a34a", bgColor: "#f0fdf4", icon: <DoneIcon sx={{ fontSize: 16 }} />, label: "Completed" },
    DONE: { color: "#16a34a", bgColor: "#f0fdf4", icon: <DoneIcon sx={{ fontSize: 16 }} />, label: "Completed" },
    COMPLETED: { color: "#16a34a", bgColor: "#f0fdf4", icon: <DoneIcon sx={{ fontSize: 16 }} />, label: "Completed" },
    RUNNING: { color: "#ea580c", bgColor: "#fff7ed", icon: <RunningIcon sx={{ fontSize: 16 }} />, label: "Running" },
    FAILED: { color: "#dc2626", bgColor: "#fef2f2", icon: <ErrorIcon sx={{ fontSize: 16 }} />, label: "Failed" },
    ERROR: { color: "#dc2626", bgColor: "#fef2f2", icon: <ErrorIcon sx={{ fontSize: 16 }} />, label: "Error" },
    TIMEOUT: { color: "#dc2626", bgColor: "#fef2f2", icon: <ErrorIcon sx={{ fontSize: 16 }} />, label: "Timeout" },
    PENDING: { color: "#6b7280", bgColor: "#f9fafb", icon: <PendingIcon sx={{ fontSize: 16 }} />, label: "Pending" },
    NO_DATA: { color: "#6b7280", bgColor: "#f9fafb", icon: <PendingIcon sx={{ fontSize: 16 }} />, label: "No Data" },
};

const STAGE_COLORS = {
    scraping: "#2563eb",
    translation: "#7c3aed",
    embedding: "#0891b2",
};

function getStatusMeta(status: string) {
    return STATUS_META[status?.toUpperCase()] ?? STATUS_META["PENDING"];
}

function formatDateTime(iso: string | null): string {
    return formatIst(iso, "utc");
}

// ── Stage Box Component (Side-by-Side Card) ───────────────────────────────────

interface StageCardProps {
    stepNumber: number;
    label: string;
    icon: React.ReactNode;
    color: string;
    stage: ProcessStage;
    itemsLabel: string;
    itemCount: number;
}

// itemsLabel / itemCount are still accepted (see StageCardProps) but not rendered while the item-count line is hidden.
function StageCard({ stepNumber, label, icon, color, stage }: StageCardProps) {
    const meta = getStatusMeta(stage.status);

    return (
        <Card
            variant="outlined"
            sx={{
                p: 2.5,
                height: "100%",
                borderRadius: DashboardTheme.borderRadius,
                borderColor: "divider",
                bgcolor: "background.paper",
                display: "flex",
                flexDirection: "column",
                justifyContent: "space-between",
                transition: "all 0.2s ease-in-out",
                "&:hover": {
                    borderColor: `${color}80`,
                    boxShadow: `0 4px 16px ${color}20`,
                },
            }}
        >
            <Box sx={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", mb: 2 }}>
                <Box sx={{ display: "flex", alignItems: "center", gap: 1.5 }}>
                    <Box sx={{
                        width: 40, height: 40, borderRadius: "50%",
                        bgcolor: color,
                        color: "white",
                        display: "flex", alignItems: "center", justifyContent: "center",
                        flexShrink: 0,
                        boxShadow: `0 3px 10px ${color}50`,
                    }}>
                        {icon}
                    </Box>
                    <Box>
                        <Typography variant="caption" color="text.secondary" sx={{ fontWeight: 700, fontSize: 10, letterSpacing: 0.5, textTransform: "uppercase" }}>
                            PROCESSING STAGE {stepNumber}
                        </Typography>
                        <Typography variant="subtitle2" sx={{ fontWeight: 800, lineHeight: 1.2 }}>
                            {label}
                        </Typography>
                    </Box>
                </Box>

                <Chip
                    icon={<Box sx={{ color: meta.color, display: "flex" }}>{meta.icon}</Box>}
                    label={meta.label}
                    size="small"
                    sx={{
                        bgcolor: meta.bgColor,
                        color: meta.color,
                        fontWeight: 700,
                        fontSize: 11,
                        border: `1px solid ${meta.color}30`,
                        "& .MuiChip-icon": { ml: 0.5 },
                    }}
                />
            </Box>

            <Box sx={{ mt: 1 }}>
                <Box sx={{ display: "flex", alignItems: "center", gap: 0.8, mb: 1 }}>
                    <ClockIcon sx={{ fontSize: 16, color: "text.secondary" }} />
                    <Typography variant="body2" color="text.secondary" sx={{ fontWeight: 600 }}>
                        Time Taken:
                    </Typography>
                    <Typography variant="subtitle1" sx={{ fontWeight: 800, color }}>
                        {stage.duration_label !== "-"
                            ? stage.duration_label
                            : stage.status?.toUpperCase() === "RUNNING"
                                ? "In progress..."
                                : stage.status?.toUpperCase() === "TIMEOUT"
                                    ? "No result"
                                    : "—"}
                    </Typography>
                    {stage.pct_of_total > 0 && (
                        <Typography variant="caption" color="text.secondary" sx={{ fontWeight: 600 }}>
                            ({stage.pct_of_total}%)
                        </Typography>
                    )}
                </Box>

                {/* Percentage bar */}
                {stage.pct_of_total > 0 && (
                    <Box sx={{
                        width: "100%", height: 6, borderRadius: 1.25,
                        bgcolor: "action.hover",
                        overflow: "hidden", mb: 1.5,
                    }}>
                        <Box sx={{
                            width: `${Math.min(stage.pct_of_total, 100)}%`,
                            height: "100%",
                            bgcolor: color,
                            borderRadius: 1.25,
                            transition: "width 0.5s ease",
                        }} />
                    </Box>
                )}

                {/* Hidden for now (Items Collected / Rows Translated / Vectors Generated) — uncomment to restore.
                <Typography variant="body2" color="text.secondary" sx={{ fontSize: 13, mb: 0.5 }}>
                    {itemsLabel}: <strong style={{ color: "inherit" }}>{itemCount.toLocaleString()}</strong>
                </Typography>
                */}

                {(stage.started_at || stage.finished_at) && (
                    <Typography variant="caption" color="text.disabled" sx={{ display: "block", fontSize: 11, mt: 1 }}>
                        {stage.started_at && `Started: ${formatDateTime(stage.started_at)}`}
                        {stage.finished_at && ` · Ended: ${formatDateTime(stage.finished_at)}`}
                    </Typography>
                )}
            </Box>
        </Card>
    );
}

// ── Main Component ────────────────────────────────────────────────────────────

export default function ProcessPipelineMetricsCard({ data, isLoading }: Props) {

    if (isLoading) {
        return (
            <Card elevation={0} sx={{ border: 1, borderColor: "divider", borderRadius: DashboardTheme.borderRadius }}>
                <CardContent sx={{ p: 3 }}>
                    <Skeleton variant="text" width={220} height={28} sx={{ mb: 1 }} />
                    <Skeleton variant="text" width={140} height={20} sx={{ mb: 3 }} />
                    <Grid container spacing={2}>
                        {[1, 2, 3].map((i) => (
                            <Grid key={i} size={{ xs: 12, md: 4 }}>
                                <Skeleton variant="rounded" height={160} />
                            </Grid>
                        ))}
                    </Grid>
                </CardContent>
            </Card>
        );
    }

    const noData = !data || data.overall_status === "NO_DATA" || !data.run_id;
    const overallMeta = getStatusMeta(data?.overall_status ?? "NO_DATA");

    return (
        <Card
            elevation={0}
            sx={{ border: 1, borderColor: "divider", borderRadius: DashboardTheme.borderRadius }}
        >
            <CardContent sx={{ p: 3 }}>

                {/* ── Header ──────────────────────────────────────────────── */}
                <Box sx={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", mb: 3, flexWrap: "wrap", gap: 2 }}>
                    <Box>
                        <Typography variant="h6" sx={{ fontWeight: 800, mb: 0.5 }}>
                            Pipeline Execution Log
                        </Typography>
                        <Typography variant="body2" color="text.secondary">
                            End-to-end process timing across all platforms
                        </Typography>
                    </Box>

                    {/* Total time KPI */}
                    {!noData && (
                        <Box sx={{ textAlign: "right" }}>
                            <Box sx={{ display: "flex", alignItems: "center", gap: 1, justifyContent: "flex-end" }}>
                                <ClockIcon sx={{ color: "text.secondary", fontSize: 18 }} />
                                <Typography variant="h5" sx={{ fontWeight: 800 }}>
                                    {data!.total_duration_label}
                                </Typography>
                            </Box>
                            <Typography variant="caption" color="text.secondary" sx={{ fontWeight: 600 }}>
                                Total Processing Time
                            </Typography>
                            <Box sx={{ mt: 0.5 }}>
                                <Chip
                                    icon={<Box sx={{ color: overallMeta.color, display: "flex" }}>{overallMeta.icon}</Box>}
                                    label={overallMeta.label}
                                    size="small"
                                    sx={{
                                        bgcolor: overallMeta.bgColor,
                                        color: overallMeta.color,
                                        fontWeight: 700,
                                        fontSize: 11,
                                        border: `1px solid ${overallMeta.color}30`,
                                    }}
                                />
                            </Box>
                        </Box>
                    )}
                </Box>

                {/* ── Newest run timed out: this card shows the last finished run ── */}
                {!noData && data!.latest_attempt && (
                    <Box sx={{ mb: 2, px: 1.5, py: 1, borderRadius: 1, bgcolor: "#fef2f2", border: "1px solid #dc262630" }}>
                        <Typography variant="caption" sx={{ color: "#dc2626", fontWeight: 700 }}>
                            Showing the last finished run. The latest run (started {formatDateTime(data!.latest_attempt.started_at)}) has no result and is not running.
                        </Typography>
                    </Box>
                )}

                {/* ── Proportional time bar ───────────────────────────────── */}
                {!noData && data!.total_duration_seconds && (
                    <Tooltip
                        title={`Scraping ${data!.scraping.pct_of_total}% · Translation ${data!.translation.pct_of_total}% · Embedding ${data!.embedding.pct_of_total}%`}
                        arrow
                    >
                        <Box sx={{ mb: 3, cursor: "default" }}>
                            <Box sx={{ display: "flex", height: 10, borderRadius: 5, overflow: "hidden", bgcolor: "action.hover" }}>
                                <Box sx={{ width: `${data!.scraping.pct_of_total}%`, bgcolor: STAGE_COLORS.scraping, transition: "width 0.5s" }} />
                                <Box sx={{ width: `${data!.translation.pct_of_total}%`, bgcolor: STAGE_COLORS.translation, transition: "width 0.5s" }} />
                                <Box sx={{ width: `${data!.embedding.pct_of_total}%`, bgcolor: STAGE_COLORS.embedding, transition: "width 0.5s" }} />
                            </Box>
                            <Box sx={{ display: "flex", gap: 2, mt: 0.5, flexWrap: "wrap" }}>
                                {[
                                    { color: STAGE_COLORS.scraping, label: "Scraping" },
                                    { color: STAGE_COLORS.translation, label: "Translation" },
                                    { color: STAGE_COLORS.embedding, label: "Embedding" },
                                ].map(({ color, label }) => (
                                    <Box key={label} sx={{ display: "flex", alignItems: "center", gap: 0.5 }}>
                                        <Box sx={{ width: 8, height: 8, borderRadius: "50%", bgcolor: color }} />
                                        <Typography variant="caption" color="text.secondary">{label}</Typography>
                                    </Box>
                                ))}
                            </Box>
                        </Box>
                    </Tooltip>
                )}

                {/* ── No data state ───────────────────────────────────────── */}
                {noData && (
                    <Box sx={{ textAlign: "center", py: 4, color: "text.secondary" }}>
                        <ClockIcon sx={{ fontSize: 48, mb: 1, opacity: 0.3 }} />
                        <Typography variant="body2">No pipeline execution data yet.</Typography>
                        <Typography variant="caption">
                            Data will appear here once the pipeline server starts logging process timings.
                        </Typography>
                    </Box>
                )}

                {/* ── Side-by-Side Stage Boxes ─────────────────────────────── */}
                {!noData && (
                    <Grid container spacing={2}>
                        <Grid size={{ xs: 12, md: 4 }}>
                            <StageCard
                                stepNumber={1}
                                label="Data Scraping"
                                icon={<ScrapingIcon sx={{ fontSize: 20 }} />}
                                color={STAGE_COLORS.scraping}
                                stage={data!.scraping}
                                itemsLabel="Items Collected"
                                itemCount={data!.scraping.items_collected ?? 0}
                            />
                        </Grid>
                        <Grid size={{ xs: 12, md: 4 }}>
                            <StageCard
                                stepNumber={2}
                                label="Translation"
                                icon={<TranslationIcon sx={{ fontSize: 20 }} />}
                                color={STAGE_COLORS.translation}
                                stage={data!.translation}
                                itemsLabel="Rows Translated"
                                itemCount={data!.translation.items_processed ?? 0}
                            />
                        </Grid>
                        <Grid size={{ xs: 12, md: 4 }}>
                            <StageCard
                                stepNumber={3}
                                label="Embedding (Final Process)"
                                icon={<EmbeddingIcon sx={{ fontSize: 20 }} />}
                                color={STAGE_COLORS.embedding}
                                stage={data!.embedding}
                                itemsLabel="Vectors Generated"
                                itemCount={data!.embedding.vectors_generated ?? 0}
                            />
                        </Grid>
                    </Grid>
                )}

                {/* ── Footer: last run ─────────────────────────────────────── */}
                {!noData && data!.started_at && (
                    <Box sx={{ mt: 2.5, pt: 2, borderTop: 1, borderColor: "divider" }}>
                        <Typography variant="caption" color="text.disabled">
                            Run started: {formatDateTime(data!.started_at)}
                            {data!.finished_at && `  ·  Completed: ${formatDateTime(data!.finished_at)}`}
                            {data!.run_id && `  ·  Run ID: ${data!.run_id}`}
                        </Typography>
                    </Box>
                )}

            </CardContent>
        </Card>
    );
}
