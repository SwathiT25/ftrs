import {
    Stack,
} from "@mui/material";

import RefreshRoundedIcon from "@mui/icons-material/RefreshRounded";

import InstagramPipelineRunsTable from "../../components/pipelines/InstagramPipelineRunsTable";

import PageHeader from "../../components/common/PageHeader/PageHeader";

export default function InstagramPipelinesPage() {

    return (

        <Stack spacing={3}>

            <PageHeader

                title="Pipelines"

                subtitle="Monitor execution history and pipeline health"

                actions={

                    <RefreshRoundedIcon />

                }

            />

            <InstagramPipelineRunsTable />

        </Stack>

    );

}
