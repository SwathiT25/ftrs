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

    FacebookPipelineSummary,

} from "../../types/facebookPipeline";
import { DashboardTheme } from "../../theme/dashboard";




interface Props {

    pipeline: FacebookPipelineSummary;

}

export default function FacebookStatusCard({

    pipeline,

}: Props) {

    // facebook_pipeline_run's status is lowercase
    // ('running' / 'success' / 'partial_success' / 'failed'), same
    // constrained set as instagram_pipeline_run's.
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
                                {pipeline.item_type === "PROFILE"
                                    ? "Profiles Loaded"
                                    : "Keywords Loaded"}
                            </Typography>

                            <Typography
                                sx={{
                                    fontWeight: 600,
                                }}
                            >
                                {pipeline.items_loaded}
                            </Typography>
                        </Stack>

                        <Stack
                            direction="row"
                            sx={{
                                justifyContent: "space-between",
                            }}
                        >
                            <Typography variant="body2">
                                Items Processed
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
                                Posts Collected
                            </Typography>

                            <Typography
                                sx={{
                                    fontWeight: 600,
                                }}
                            >
                                {pipeline.rows_collected}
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
                                Rows Filtered
                            </Typography>

                            <Typography
                                sx={{
                                    fontWeight: 600,
                                }}
                            >
                                {pipeline.rows_filtered}
                            </Typography>
                        </Stack>

                        <Stack
                            direction="row"
                            sx={{
                                justifyContent: "space-between",
                                alignItems: "center",
                            }}
                        >
                            <Typography variant="body2">
                                Apify Limit Hit
                            </Typography>

                            <Chip

                                label={pipeline.api_limit_hit ? "Yes" : "No"}

                                color={pipeline.api_limit_hit ? "warning" : "default"}

                                size="small"

                            />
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

                        <Stack
                            direction="row"
                            sx={{
                                justifyContent: "space-between",
                            }}
                        >
                            <Typography variant="body2">
                                Rows Inserted
                            </Typography>

                            <Typography
                                sx={{
                                    fontWeight: 600,
                                }}
                            >
                                {pipeline.rows_inserted}
                            </Typography>
                        </Stack>

                    </Stack>

                </Stack>

            </CardContent>

        </Card>

    );

}
