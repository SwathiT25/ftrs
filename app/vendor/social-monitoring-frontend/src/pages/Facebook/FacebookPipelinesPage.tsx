import {
    Stack,
} from "@mui/material";

import RefreshRoundedIcon from "@mui/icons-material/RefreshRounded";

import FacebookPipelineRunsTable from "../../components/pipelines/FacebookPipelineRunsTable";

import PageHeader from "../../components/common/PageHeader/PageHeader";

export default function FacebookPipelinesPage() {

    return (

        <Stack spacing={3}>

            <PageHeader

                title="Pipelines"

                subtitle="Monitor execution history and pipeline health"

                actions={

                    <RefreshRoundedIcon />

                }

            />

            <FacebookPipelineRunsTable />

        </Stack>

    );

}
