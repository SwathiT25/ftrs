import { Stack } from "@mui/material";

import PageHeader from "../../components/common/PageHeader/PageHeader";
import RocketChatPipelineRunsTable from "../../components/rocketChat/RocketChatPipelineRunsTable";

export default function RocketChatPipelinesPage() {
    return (
        <Stack spacing={3}>
            <PageHeader
                title="Pipelines"
                subtitle="Monitor Rocket.Chat execution history and pipeline health"
            />

            <RocketChatPipelineRunsTable />
        </Stack>
    );
}
