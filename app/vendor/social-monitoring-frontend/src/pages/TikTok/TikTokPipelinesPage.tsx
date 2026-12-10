import {
    Stack,
} from "@mui/material";

import RefreshRoundedIcon from "@mui/icons-material/RefreshRounded";

import TikTokPipelineRunsTable from "../../components/pipelines/TikTokPipelineRunsTable";

import PageHeader from "../../components/common/PageHeader/PageHeader";

export default function TikTokPipelinesPage() {

    return (

        <Stack spacing={3}>

            <PageHeader

                title="Pipelines"

                subtitle="Monitor execution history and pipeline health"

                actions={

                    <RefreshRoundedIcon />

                }

            />

            <TikTokPipelineRunsTable />

        </Stack>

    );

}
