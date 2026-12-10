import { formatDateTime, parseTimestamp } from "../../utils/dateTime";
import {
    Box,
    Card,
    CardContent,
    Chip,
    Stack,
    Typography,
} from "@mui/material";

import type {

    TikTokPipelineSummary,

} from "../../types/tiktokPipeline";
import { DashboardTheme } from "../../theme/dashboard";




interface Props {

    pipeline: TikTokPipelineSummary;

}

export default function TikTokStatusCard({

    pipeline,

}: Props) {

    // tiktok_pipeline_run's status is the same 5-value set as Mastodon's
    // (running/success/partial_success/failed/skipped -- 'skipped' means a
    // lock conflict or nothing enabled in config), so this mirrors
    // MastodonStatusCard rather than FacebookStatusCard's 4-way one.
    const status = pipeline.status.toLowerCase();

    const statusLabel = status
        .replaceAll("_", " ")
        .replace(/\b\w/g, c => c.toUpperCase());

    const startedAt = pipeline.started_at
        ? parseTimestamp(pipeline.started_at, "ist")
        : null;

    const finishedAt = pipeline.finished_at
        ? parseTimestamp(pipeline.finished_at, "ist")
        : null;

    function formatDuration(seconds: number | null) {

        if (seconds == null) return "-";

        const hours = Math.floor(seconds / 3600);

        const minutes = Math.floor((seconds % 3600) / 60);

        const secs = seconds % 60;

        if (hours > 0) {
            return `${hours}h ${minutes}m ${secs}s`;
        }

        if (minutes > 0) {
            return `${minutes}m ${secs}s`;
        }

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

            <CardContent
                sx={{
                    p: DashboardTheme.cardPadding,
                }}
            >

                <Stack spacing={2}>

                    <Stack
                        direction="row"
                        sx={{
                            justifyContent: "space-between",
                            alignItems: "center",
                        }}
                    >

                        <Typography
                            variant="h6"
                            sx={{
                                fontWeight: 700,
                            }}
                        >

                            {pipeline.pipeline_name
                                .replaceAll("_", " ")
                                .replace(/\b\w/g, c => c.toUpperCase())}

                        </Typography>

                        <Chip

                            label={statusLabel}

                            color={
                                status === "success"
                                    ? "success"
                                    : status === "partial_success"
                                    ? "warning"
                                    : status === "running"
                                    ? "info"
                                    : status === "skipped"
                                    ? "default"
                                    : "error"
                            }

                            size="small"

                            sx={{
                                borderRadius: DashboardTheme.chipRadius,
                                fontWeight: 600,
                            }}

                        />

                    </Stack>

                    <Box
                        sx={{
                            height: 1,
                            bgcolor: "divider",
                        }}
                    />

                    <Box>

                        <Typography
                            variant="caption"
                            color="text.secondary"
                        >
                            Started At
                        </Typography>

                        <Typography
                            sx={{
                                fontWeight: 600,
                            }}
                        >
                            {startedAt
                                ? formatDateTime(startedAt)
                                : "-"}
                        </Typography>

                    </Box>

                    <Box
                        sx={{
                            height: 1,
                            bgcolor: "divider",
                        }}
                    />

                    <Box>

                        <Typography
                            variant="caption"
                            color="text.secondary"
                        >
                            Finished At
                        </Typography>

                        <Typography
                            sx={{
                                fontWeight: 600,
                            }}
                        >
                            {finishedAt
                                ? formatDateTime(finishedAt)
                                : String(pipeline.status).toLowerCase() === "timeout"
                                ? "Timed out"
                                : "Running"}
                        </Typography>

                    </Box>

                    <Box
                        sx={{
                            height: 1,
                            bgcolor: "divider",
                        }}
                    />

                    <Stack spacing={1.5}>

                        <Stack
                            direction="row"
                            sx={{
                                justifyContent: "space-between",
                            }}
                        >
                            <Typography variant="body2">
                                Total Run Time
                            </Typography>

                            <Typography
                                sx={{
                                    fontWeight: 600,
                                }}
                            >
                                {formatDuration(pipeline.duration_seconds)}
                            </Typography>
                        </Stack>

                        <Stack
                            direction="row"
                            sx={{
                                justifyContent: "space-between",
                            }}
                        >
                            <Typography variant="body2">
                                Keywords Enabled
                            </Typography>

                            <Typography
                                sx={{
                                    fontWeight: 600,
                                }}
                            >
                                {pipeline.items_enabled_total}
                            </Typography>
                        </Stack>

                        <Stack
                            direction="row"
                            sx={{
                                justifyContent: "space-between",
                            }}
                        >
                            <Typography variant="body2">
                                Keywords In Batch
                            </Typography>

                            <Typography
                                sx={{
                                    fontWeight: 600,
                                }}
                            >
                                {pipeline.items_in_batch}
                            </Typography>
                        </Stack>

                        <Stack
                            direction="row"
                            sx={{
                                justifyContent: "space-between",
                            }}
                        >
                            <Typography variant="body2">
                                Keywords Processed
                            </Typography>

                            <Typography
                                sx={{
                                    fontWeight: 600,
                                }}
                            >
                                {pipeline.items_processed}
                            </Typography>
                        </Stack>

                        <Stack
                            direction="row"
                            sx={{
                                justifyContent: "space-between",
                            }}
                        >
                            <Typography variant="body2">
                                API Requests Made
                            </Typography>

                            <Typography
                                sx={{
                                    fontWeight: 600,
                                }}
                            >
                                {pipeline.api_requests_made}
                            </Typography>
                        </Stack>

                        <Stack
                            direction="row"
                            sx={{
                                justifyContent: "space-between",
                            }}
                        >
                            <Typography variant="body2">
                                New Posts
                            </Typography>

                            <Typography
                                sx={{
                                    fontWeight: 600,
                                }}
                            >
                                {pipeline.posts_new}
                            </Typography>
                        </Stack>

                        <Stack
                            direction="row"
                            sx={{
                                justifyContent: "space-between",
                            }}
                        >
                            <Typography variant="body2">
                                Duplicates Skipped
                            </Typography>

                            <Typography
                                sx={{
                                    fontWeight: 600,
                                }}
                            >
                                {pipeline.duplicates_skipped}
                            </Typography>
                        </Stack>

                        <Stack
                            direction="row"
                            sx={{
                                justifyContent: "space-between",
                            }}
                        >
                            <Typography variant="body2">
                                Posts Stored (Total)
                            </Typography>

                            <Typography
                                sx={{
                                    fontWeight: 600,
                                }}
                            >
                                {pipeline.posts_stored_total ?? "-"}
                            </Typography>
                        </Stack>

                        <Stack
                            direction="row"
                            sx={{
                                justifyContent: "space-between",
                            }}
                        >
                            <Typography variant="body2">
                                Errors
                            </Typography>

                            <Typography
                                color={
                                    pipeline.errors > 0
                                        ? "error.main"
                                        : "text.primary"
                                }
                                sx={{
                                    fontWeight: 700,
                                }}
                            >
                                {pipeline.errors}
                            </Typography>
                        </Stack>

                    </Stack>

                </Stack>

            </CardContent>

        </Card>

    );

}
