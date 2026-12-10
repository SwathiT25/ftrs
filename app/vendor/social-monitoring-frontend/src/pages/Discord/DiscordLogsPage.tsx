import { useCallback } from "react";
import { Stack, Typography } from "@mui/material";

import LogViewer from "../../components/logs/LogViewer";
import { getLogs, getLogMetadata } from "../../services/discord";

// "", "all" and "ALL" mean "no filter" - don't send them to the backend.
function clean(value?: string): string | undefined {
    if (value === undefined || value === null) return undefined;
    const v = String(value).trim();
    return v === "" || v.toLowerCase() === "all" ? undefined : v;
}

export default function DiscordLogsPage() {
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
                pipeline,
                year: clean(year),
                month: clean(month),
                day: clean(day),
                hour: clean(hour),
                level: clean(level),
                search: clean(search),
                page: page && page > 0 ? page : 1,
            }),
        [],
    );

    return (
        <Stack spacing={3}>
            <div>
                <Typography variant="h4" sx={{ fontWeight: 700 }}>
                    Discord Logs
                </Typography>

                <Typography color="text.secondary">
                    Discord pipeline logs
                </Typography>
            </div>

            <LogViewer
                platform="discord"
                getMetadataFn={getLogMetadata}
                getLogsFn={getLogsFn}
            />
        </Stack>
    );
}