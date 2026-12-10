import { Stack, Typography } from "@mui/material";

import DiscordPipelineRunsTable from "../../components/discord/DiscordPipelineRunsTable";

export default function DiscordPipelinesPage() {
    return (
        <Stack spacing={3}>
            <div>
                <Typography variant="h4" sx={{ fontWeight: 700 }}>
                    Discord Pipelines
                </Typography>

                <Typography color="text.secondary">
                    Pipeline execution history and processing status
                </Typography>
            </div>

            <DiscordPipelineRunsTable />
        </Stack>
    );
}