import { parseTimestamp } from "../../utils/dateTime";
import {
    Card,
    CardContent,
    Chip,
    Stack,
    Typography,
} from "@mui/material";
import { formatDistanceToNow } from "date-fns";
import AccessTimeRoundedIcon from "@mui/icons-material/AccessTimeRounded";
import type { PipelineRun } from "../../types/pipelineRun";



interface Props {
    activities: PipelineRun[];
}

export default function RecentActivity({
    activities,
}: Props) {
    return (
        <Card elevation={0}>
            <CardContent>

                <Typography
                    variant="h6"
                    sx={{ mb: 3, fontWeight: 700 }}
                >
                    Recent Activity
                </Typography>

                <Stack spacing={2}>

                    {activities.map((activity) => {

                        const status = activity.status.toUpperCase();

                        return (

                        <Stack
                            key={`${activity.pipeline_name}-${activity.started_at}`}
                            direction="row"
                            sx={{
                                justifyContent: "space-between",
                                alignItems: "center",
                            }}
                        >

                            <Stack
                                direction="row"
                                spacing={2}
                                sx={{
                                    alignItems: "center",
                                }}
                            >

                                <AccessTimeRoundedIcon color="action"/>

                                <Stack>

                                    <Typography
                                        sx={{
                                            fontWeight: 600,
                                        }}
                                    >
                                        {activity.pipeline_name}
                                    </Typography>

                                    <Typography
                                        variant="body2"
                                        color="text.secondary"
                                    >
                                        {formatDistanceToNow(
                                            parseTimestamp(activity.started_at, "ist") ?? new Date(),
                                            { addSuffix: true }
                                        )}
                                    </Typography>

                                </Stack>

                            </Stack>

                            <Chip
                                label={activity.status}
                                color={
                                    status === "RUNNING"
                                        ? "warning"
                                        : status === "SUCCESS"
                                        ? "success"
                                        : status === "PARTIAL_SUCCESS"
                                        ? "warning"
                                        : "error"
                                }
                            />

                        </Stack>

                    );
                })}

                </Stack>

            </CardContent>

        </Card>
    );
}