import { formatDateTime, parseTimestamp } from "../../utils/dateTime";
import {
    Box,
    Card,
    CardContent,
    Chip,
    Stack,
    Typography,
} from "@mui/material";

import type { WhatsappPipelineSummary } from "../../types/whatsapp";
import { DashboardTheme } from "../../theme/dashboard";

interface Props {
    pipeline: WhatsappPipelineSummary;
}

// WhatsApp scraping is channel-based only (no URL discovery/fetch step,
// unlike LinkedIn/YouTube pipelines), so this card omits "URLs Discovered" /
// "URLs Fetched" and shows "Duplicates Skipped" instead.
export default function WhatsAppStatusCard({ pipeline }: Props) {
    const statusLabel = (pipeline.status || "IDLE")
        .replaceAll("_", " ")
        .toLowerCase()
        .replace(/\b\w/g, (c) => c.toUpperCase());

    const startedAt = pipeline.started_at ? parseTimestamp(pipeline.started_at, "utc") : null;
    const finishedAt = pipeline.finished_at ? parseTimestamp(pipeline.finished_at, "utc") : null;

    function formatDuration(seconds: number | null) {
        if (seconds == null) return "-";
        const hours = Math.floor(seconds / 3600);
        const minutes = Math.floor((seconds % 3600) / 60);
        const secs = Math.floor(seconds % 60);
        if (hours > 0) return `${hours}h ${minutes}m ${secs}s`;
        if (minutes > 0) return `${minutes}m ${secs}s`;
        return `${secs}s`;
    }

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
                    <Stack direction="row" sx={{ justifyContent: "space-between", alignItems: "center" }}>
                        <Typography variant="h6" sx={{ fontWeight: 700 }}>
                            {(pipeline.pipeline_name || "whatsapp_channel_monitor")
                                .replaceAll("_", " ")
                                .replace(/\b\w/g, (c) => c.toUpperCase())}
                        </Typography>

                        <Chip
                            label={statusLabel}
                            color={
                                pipeline.status === "SUCCESS"
                                    ? "success"
                                    : pipeline.status === "PARTIAL_SUCCESS"
                                    ? "warning"
                                    : pipeline.status === "RUNNING"
                                    ? "info"
                                    : "error"
                            }
                            size="small"
                            sx={{ borderRadius: DashboardTheme.chipRadius, fontWeight: 600 }}
                        />
                    </Stack>

                    <Box sx={{ height: 1, bgcolor: "divider" }} />

                    <Box>
                        <Typography variant="caption" color="text.secondary">
                            Started At
                        </Typography>
                        <Typography sx={{ fontWeight: 600 }}>
                            {startedAt ? formatDateTime(startedAt) : "-"}
                        </Typography>
                    </Box>

                    <Box sx={{ height: 1, bgcolor: "divider" }} />

                    <Box>
                        <Typography variant="caption" color="text.secondary">
                            Finished At
                        </Typography>
                        <Typography sx={{ fontWeight: 600 }}>
                            {finishedAt ? formatDateTime(finishedAt) : String(pipeline.status).toLowerCase() === "timeout"
                                ? "Timed out"
                                : "Running"}
                        </Typography>
                    </Box>

                    <Box sx={{ height: 1, bgcolor: "divider" }} />

                    <Stack spacing={1.5}>
                        <Stack direction="row" sx={{ justifyContent: "space-between" }}>
                            <Typography variant="body2">Total Run Time</Typography>
                            <Typography sx={{ fontWeight: 600 }}>
                                {formatDuration(pipeline.duration_seconds)}
                            </Typography>
                        </Stack>

                        <Stack direction="row" sx={{ justifyContent: "space-between" }}>
                            <Typography variant="body2">Channels Processed</Typography>
                            <Typography sx={{ fontWeight: 600 }}>
                                {pipeline.items_processed ?? pipeline.items_loaded ?? 0}
                            </Typography>
                        </Stack>

                        <Stack direction="row" sx={{ justifyContent: "space-between" }}>
                            <Typography variant="body2">Duplicates Skipped</Typography>
                            <Typography sx={{ fontWeight: 600 }}>
                                {pipeline.duplicates_skipped ?? 0}
                            </Typography>
                        </Stack>

                        <Stack direction="row" sx={{ justifyContent: "space-between" }}>
                            <Typography variant="body2">Warnings</Typography>
                            <Typography sx={{ fontWeight: 600 }}>
                                {pipeline.warnings ?? 0}
                            </Typography>
                        </Stack>

                        <Stack direction="row" sx={{ justifyContent: "space-between" }}>
                            <Typography variant="body2">Errors</Typography>
                            <Typography
                                color={(pipeline.errors ?? 0) > 0 ? "error.main" : "text.primary"}
                                sx={{ fontWeight: 700 }}
                            >
                                {pipeline.errors ?? 0}
                            </Typography>
                        </Stack>

                        <Stack direction="row" sx={{ justifyContent: "space-between" }}>
                            <Typography variant="body2">Rows Inserted</Typography>
                            <Typography sx={{ fontWeight: 600 }}>
                                {pipeline.rows_inserted ?? 0}
                            </Typography>
                        </Stack>
                    </Stack>
                </Stack>
            </CardContent>
        </Card>
    );
}
