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

    PipelineSummary,

} from "../../types/pipeline";
import { DashboardTheme } from "../../theme/dashboard";




interface Props {

    pipeline: PipelineSummary;

}

export default function StatusCard({

    pipeline,

}: Props) {

    const statusLabel = pipeline.status
        .replaceAll("_", " ")
        .toLowerCase()
        .replace(/\b\w/g, c => c.toUpperCase());

    const status = pipeline.status.toUpperCase();

    const lastRun = pipeline.last_run
        ? parseTimestamp(pipeline.last_run, "ist")
        : null;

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
                                status === "SUCCESS"
                                    ? "success"
                                    : status === "PARTIAL_SUCCESS"
                                    ? "warning"
                                    : status === "RUNNING"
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
                            Last Run
                        </Typography>

                        <Typography
                            sx={{
                                fontWeight: 600,
                            }}
                        >
                            {lastRun
                                ? formatDateTime(lastRun)
                                : "-"}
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
                                Duration
                            </Typography>

                            <Typography
                                sx={{
                                    fontWeight: 600,
                                }}
                            >
                                {pipeline.duration_seconds}s
                            </Typography>
                        </Stack>

                        <Stack
                            direction="row"
                            sx={{
                                justifyContent: "space-between",
                            }}
                        >
                            <Typography variant="body2">
                                Items Loaded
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