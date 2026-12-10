import { formatDateTime } from "../../utils/dateTime";
import { useState } from "react";

import {
    Badge,
    Box,
    Button,
    Chip,
    Divider,
    IconButton,
    Popover,
    Stack,
    Typography,
} from "@mui/material";

import NotificationsRoundedIcon from "@mui/icons-material/NotificationsRounded";
import CloseRoundedIcon from "@mui/icons-material/CloseRounded";

import { usePipelineFailureNotifications } from "../../hooks/usePipelineFailureNotifications";
import {
    getPipelineStatusColor,
    getLimitBadgeLabel,
    isLimitError,
    formatAlertErrorMessage,
} from "../../utils/pipelineStatus";
import { getPlatformMeta } from "../../utils/platformMeta";

// Backend sends started_at as an absolute UTC instant; pin the display to IST
// so it doesn't depend on the viewer's browser timezone.
function formatIst(value: string): string {

    return `${formatDateTime(value, "utc")} IST`;

}

export default function NotificationBell() {

    const [anchorEl, setAnchorEl] = useState<HTMLElement | null>(null);

    const {
        failures,
        count,
        dismiss,
        dismissAll,
    } = usePipelineFailureNotifications();

    const open = Boolean(anchorEl);

    return (

        <>

            <IconButton
                onClick={(event) => setAnchorEl(event.currentTarget)}
            >

                <Badge
                    badgeContent={count}
                    color="error"
                >

                    <NotificationsRoundedIcon />

                </Badge>

            </IconButton>

            <Popover
                open={open}
                anchorEl={anchorEl}
                onClose={() => setAnchorEl(null)}
                anchorOrigin={{ vertical: "bottom", horizontal: "right" }}
                transformOrigin={{ vertical: "top", horizontal: "right" }}
            >

                <Box
                    sx={{
                        width: 390,
                        maxHeight: 420,
                        overflowY: "auto",
                    }}
                >

                    <Stack
                        direction="row"
                        sx={{
                            justifyContent: "space-between",
                            alignItems: "center",
                            p: 1.5,
                        }}
                    >

                        <Typography
                            variant="subtitle1"
                            sx={{ fontWeight: 700 }}
                        >

                            Pipeline Failures

                        </Typography>

                        <Button
                            size="small"
                            disabled={failures.length === 0}
                            onClick={() => dismissAll()}
                        >

                            Mark all as seen

                        </Button>

                    </Stack>

                    <Divider />

                    {failures.length === 0 ? (

                        <Typography
                            variant="body2"
                            color="text.secondary"
                            sx={{ p: 2 }}
                        >

                            No pipeline failures.

                        </Typography>

                    ) : (

                        failures.map((failure) => {

                            const meta = getPlatformMeta(failure.platform);
                            const isLimit = isLimitError(failure.status_message, failure.platform);
                            const limitBadge = isLimit ? getLimitBadgeLabel(failure.status_message) : null;
                            const statusColor = getPipelineStatusColor(failure.status, failure.status_message, failure.platform);

                            return (

                                <Box key={failure.id}>

                                    <Stack
                                        direction="row"
                                        spacing={1.5}
                                        sx={{ p: 1.5, alignItems: "flex-start" }}
                                    >

                                        <Box sx={{ mt: 0.3 }}>

                                            {meta.icon}

                                        </Box>

                                        <Box sx={{ flexGrow: 1 }}>

                                            <Stack
                                                direction="row"
                                                spacing={1}
                                                sx={{ alignItems: "center", mb: 0.5, flexWrap: "wrap" }}
                                            >

                                                <Typography
                                                    variant="body2"
                                                    sx={{ fontWeight: 600 }}
                                                >

                                                    {meta.label} - {failure.pipeline_name}

                                                </Typography>

                                                <Chip
                                                    size="small"
                                                    label={failure.status.replaceAll("_", " ")}
                                                    color={statusColor}
                                                />

                                                {limitBadge && (
                                                    <Chip
                                                        size="small"
                                                        label={limitBadge}
                                                        color="error"
                                                        variant="filled"
                                                        sx={{ fontWeight: 700 }}
                                                    />
                                                )}

                                            </Stack>

                                            <Typography
                                                variant="caption"
                                                color="text.secondary"
                                            >

                                                {formatIst(failure.started_at)}

                                            </Typography>

                                            {failure.status_message && (

                                                <Typography
                                                    variant="body2"
                                                    sx={{
                                                        mt: 0.75,
                                                        color: isLimit ? "error.main" : "text.secondary",
                                                        fontWeight: isLimit ? 600 : 400,
                                                        lineHeight: 1.4,
                                                    }}
                                                >

                                                    {formatAlertErrorMessage(failure.status_message)}

                                                </Typography>

                                            )}

                                        </Box>

                                        <IconButton
                                            size="small"
                                            onClick={() => dismiss(failure.id)}
                                        >

                                            <CloseRoundedIcon fontSize="small" />

                                        </IconButton>

                                    </Stack>

                                    <Divider />

                                </Box>

                            );

                        })

                    )}

                </Box>

            </Popover>

        </>

    );

}
