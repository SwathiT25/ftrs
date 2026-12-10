import CheckCircleRoundedIcon from "@mui/icons-material/CheckCircleRounded";
import ErrorRoundedIcon from "@mui/icons-material/ErrorRounded";
import WarningAmberRoundedIcon from "@mui/icons-material/WarningAmberRounded";

import {
    Alert,
    AlertTitle,
} from "@mui/material";

interface Props {
    healthy: boolean;
    running: boolean;
    failed: boolean;
    partial?: boolean;
}

export default function SystemHealthBanner({
    healthy,
    running,
    failed,
    partial = false,
}: Props) {
    const severity = failed
        ? "error"
        : running
            ? "info"
            : partial
                ? "warning"
                : "success";

    const icon = failed ? (
        <ErrorRoundedIcon />
    ) : partial ? (
        <WarningAmberRoundedIcon />
    ) : healthy || !running ? (
        <CheckCircleRoundedIcon />
    ) : undefined;

    return (
        <Alert
            severity={severity}
            icon={icon}
            sx={{
                mb: 4,
                borderRadius: 1.25,
            }}
        >
            <AlertTitle>
                {running
                    ? "Pipeline Running"
                    : failed
                        ? "System Warning"
                        : partial
                            ? "System Operational (Partial Success)"
                            : "System Healthy"}
            </AlertTitle>

            {running
                ? "One or more monitoring pipelines are currently executing."
                : failed
                    ? "One or more recent pipeline runs failed."
                    : partial
                        ? "Latest pipeline run completed with partial success (some targets skipped or had minor warnings)."
                        : "All recent monitoring pipelines completed successfully."}
        </Alert>
    );
}
