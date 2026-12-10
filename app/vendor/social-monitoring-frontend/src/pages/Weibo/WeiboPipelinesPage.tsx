import {
    Stack,
} from "@mui/material";

import RefreshRoundedIcon from "@mui/icons-material/RefreshRounded";

import WeiboPipelineRunsTable from "../../components/pipelines/WeiboPipelineRunsTable";

import PageHeader from "../../components/common/PageHeader/PageHeader";

export default function WeiboPipelinesPage() {

    return (

        <Stack spacing={3}>

            <PageHeader

                title="Pipelines"

                subtitle="Monitor execution history and pipeline health"

                actions={

                    <RefreshRoundedIcon />

                }

            />

            <WeiboPipelineRunsTable />

        </Stack>

    );

}
