import { formatDateTime } from "../../utils/dateTime";
import { Box, Card, CardContent, Chip, Stack, Typography } from "@mui/material";

import type { BaiduImagePipelineSummary } from "../../types/baiduImage";
import { DashboardTheme } from "../../theme/dashboard";

interface Props {
    pipeline: BaiduImagePipelineSummary;
}

function formatDuration(seconds: number | null) {
    if (seconds == null) return "-";
    const h = Math.floor(seconds / 3600);
    const m = Math.floor((seconds % 3600) / 60);
    const s = seconds % 60;
    if (h > 0) return `${h}h ${m}m ${s}s`;
    if (m > 0) return `${m}m ${s}s`;
    return `${s}s`;
}

const titleCase = (v: string) =>
    v.replaceAll("_", " ").toLowerCase().replace(/\b\w/g, (c) => c.toUpperCase());

export default function BaiduImageStatusCard({ pipeline }: Props) {
    const status = pipeline.status.toUpperCase();

    const rows: [string, string | number, boolean?][] = [
        ["Total Run Time", formatDuration(pipeline.duration_seconds)],
        ["Keywords Sent", pipeline.items_loaded],
        ["Pages Fetched", pipeline.pages_fetched],
        ["Images Collected", pipeline.images_collected],
        ["Images Inserted", pipeline.images_inserted],
        ["Duplicates Skipped", pipeline.duplicates_skipped],
        ["Blocked Requests", pipeline.blocked_hits, pipeline.blocked_hits > 0],
        ["Warnings", pipeline.warnings],
        ["Errors", pipeline.errors, pipeline.errors > 0],
    ];

    return (
        <Card
            elevation={0}
            sx={{
                border: 1,
                borderColor: "divider",
                borderRadius: DashboardTheme.borderRadius,
                minHeight: 420,
            }}
        >
            <CardContent sx={{ p: DashboardTheme.cardPadding }}>
                <Stack spacing={2}>
                    <Stack
                        direction="row"
                        sx={{ justifyContent: "space-between", alignItems: "center" }}
                    >
                        <Typography variant="h6" sx={{ fontWeight: 700 }}>
                            {pipeline.pipeline_name
                                .replaceAll("_", " ")
                                .replace(/\b\w/g, (c) => c.toUpperCase())}
                        </Typography>

                        <Chip
                            label={titleCase(status)}
                            size="small"
                            color={
                                status === "SUCCESS"
                                    ? "success"
                                    : status === "PARTIAL_SUCCESS"
                                    ? "warning"
                                    : status === "RUNNING"
                                    ? "info"
                                    : "error"
                            }
                            sx={{ borderRadius: DashboardTheme.chipRadius, fontWeight: 600 }}
                        />
                    </Stack>

                    <Box sx={{ height: 1, bgcolor: "divider" }} />

                    <Box>
                        <Typography variant="caption" color="text.secondary">
                            Started At
                        </Typography>
                        <Typography sx={{ fontWeight: 600 }}>
                            {pipeline.started_at
                                ? formatDateTime(pipeline.started_at, "utc")
                                : "-"}
                        </Typography>
                    </Box>

                    <Box sx={{ height: 1, bgcolor: "divider" }} />

                    <Box>
                        <Typography variant="caption" color="text.secondary">
                            Finished At
                        </Typography>
                        <Typography sx={{ fontWeight: 600 }}>
                            {pipeline.finished_at
                                ? formatDateTime(pipeline.finished_at, "utc")
                                : "Running"}
                        </Typography>
                    </Box>

                    <Box sx={{ height: 1, bgcolor: "divider" }} />

                    <Stack spacing={1.5}>
                        {rows.map(([label, value, isError]) => (
                            <Stack
                                key={label}
                                direction="row"
                                sx={{ justifyContent: "space-between" }}
                            >
                                <Typography variant="body2">{label}</Typography>
                                <Typography
                                    color={isError ? "error.main" : "text.primary"}
                                    sx={{ fontWeight: isError ? 700 : 600 }}
                                >
                                    {value}
                                </Typography>
                            </Stack>
                        ))}
                    </Stack>
                </Stack>
            </CardContent>
        </Card>
    );
}
