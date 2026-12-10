import {
    Stack,
} from "@mui/material";

import RefreshRoundedIcon from "@mui/icons-material/RefreshRounded";

import MastodonPipelineRunsTable from "../../components/pipelines/MastodonPipelineRunsTable";

import PageHeader from "../../components/common/PageHeader/PageHeader";

export default function MastodonPipelinesPage() {

    return (

        <Stack spacing={3}>

            <PageHeader

                title="Pipelines"

                subtitle="Monitor execution history and pipeline health"

                actions={

                    <RefreshRoundedIcon />

                }

            />

            <MastodonPipelineRunsTable />

        </Stack>

    );

}
