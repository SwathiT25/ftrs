import {
    Stack,
} from "@mui/material";

import RefreshRoundedIcon from "@mui/icons-material/RefreshRounded";

import ChirpwirePipelineRunsTable from "../../components/pipelines/ChirpwirePipelineRunsTable";

import PageHeader from "../../components/common/PageHeader/PageHeader";

export default function ChirpwirePipelinesPage() {

    return (

        <Stack spacing={3}>

            <PageHeader

                title="Pipelines"

                subtitle="Monitor execution history and pipeline health"

                actions={

                    <RefreshRoundedIcon />

                }

            />

            <ChirpwirePipelineRunsTable />

        </Stack>

    );

}
