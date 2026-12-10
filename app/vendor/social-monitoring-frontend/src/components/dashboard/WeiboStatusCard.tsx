import {
    Box,
    Card,
    CardContent,
    Chip,
    Stack,
    Typography,
} from "@mui/material";

import type {

    WeiboPipelineSummary,

} from "../../types/weiboPipeline";
import { DashboardTheme } from "../../theme/dashboard";
import { formatDateTime, parseTimestamp } from "../../utils/dateTime";




interface Props {

    pipeline: WeiboPipelineSummary;

}

export default function WeiboStatusCard({

    pipeline,

}: Props) {

    // weibo_pipeline_runs' status is a 3-value set, not the 5-value one
    // most other platforms use (README.md: "success (no failed
    // keywords), partial (some keywords failed, or the daily budget cut
    // the run short), or failure"). There is no "running" or "skipped"
    // state: the summary row is written once, at the end of the run, so
    // a crash mid-run just never produces a row at all.
    const status = pipeline.status.toLowerCase();

    const statusLabel = status
        .replaceAll("_", " ")
        .replace(/\b\w/g, c => c.toUpperCase());

    const startedAt = pipeline.started_at
        ? parseTimestamp(pipeline.started_at, "ist_as_utc")
        : null;

    const finishedAt = pipeline.finished_at
        ? parseTimestamp(pipeline.finished_at, "ist_as_utc")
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
                                    : status === "partial"
                                    ? "warning"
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
                                Keywords Loaded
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
                                Rows Collected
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
                                Warnings
                            </Typography>

                            <Typography
                                sx={{
                                    fontWeight: 600,
                                }}
                            >
                                {pipeline.warnings}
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
