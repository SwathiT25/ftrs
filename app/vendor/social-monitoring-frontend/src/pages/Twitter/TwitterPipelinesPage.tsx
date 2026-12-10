import {
    Stack,
} from "@mui/material";

import RefreshRoundedIcon from "@mui/icons-material/RefreshRounded";

import TwitterPipelineRunsTable from "../../components/pipelines/TwitterPipelineRunsTable";

import PageHeader from "../../components/common/PageHeader/PageHeader";

export default function PipelinesPage() {

    return (

        <Stack spacing={3}>

            <PageHeader

                title="Pipelines"

                subtitle="Monitor execution history and pipeline health"

                actions={

                    <RefreshRoundedIcon />

                }

            />

            <TwitterPipelineRunsTable />

        </Stack>

    );

}