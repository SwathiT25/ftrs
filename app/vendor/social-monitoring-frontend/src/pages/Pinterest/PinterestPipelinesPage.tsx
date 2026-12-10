import {
    Stack,
} from "@mui/material";

import RefreshRoundedIcon from "@mui/icons-material/RefreshRounded";

import PinterestPipelineRunsTable from "../../components/pipelines/PinterestPipelineRunsTable";

import PageHeader from "../../components/common/PageHeader/PageHeader";

export default function PinterestPipelinesPage() {

    return (

        <Stack spacing={3}>

            <PageHeader

                title="Pipelines"

                subtitle="Monitor execution history and pipeline health"

                actions={

                    <RefreshRoundedIcon />

                }

            />

            <PinterestPipelineRunsTable />

        </Stack>

    );

}
