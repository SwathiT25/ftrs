import { useCallback } from "react";
import { Stack, Typography } from "@mui/material";

import LogViewer from "../../components/logs/LogViewer";
import {
    getLogs,
    getLogMetadata,
} from "../../services/baiduImage";

export default function BaiduImageLogsPage() {
    const getLogsFn = useCallback(
        (
            pipeline: string,
            year?: string,
            month?: string,
            day?: string,
            hour?: string,
            level?: string,
            search?: string,
            page?: number,
        ) =>
            getLogs({
                pipeline: pipeline || "all",
                year,
                month,
                day,
                hour,
                level: level === "ALL" ? undefined : level,
                search,
                page,
            }),
        [],
    );

    return (
        <Stack spacing={3}>
            <div>
                <Typography variant="h4" sx={{ fontWeight: 700 }}>
                    Baidu Image Logs
                </Typography>

                <Typography color="text.secondary">
                    Baidu Image pipeline logs
                </Typography>
            </div>

            <LogViewer
                platform="baidu-image"
                getMetadataFn={getLogMetadata}
                getLogsFn={getLogsFn}
            />
        </Stack>
    );
}
