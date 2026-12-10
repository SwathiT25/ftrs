import {
    Stack,
} from "@mui/material";

import RefreshRoundedIcon from "@mui/icons-material/RefreshRounded";

import WhatsappPipelineRunsTable from "../../components/pipelines/WhatsappPipelineRunsTable";

import PageHeader from "../../components/common/PageHeader/PageHeader";

export default function WhatsAppPipelinesPage() {

    return (

        <Stack spacing={3}>

            <PageHeader

                title="Pipelines"

                subtitle="Monitor execution history and pipeline health"

                actions={
                    <RefreshRoundedIcon />
                }

            />

            <WhatsappPipelineRunsTable />

        </Stack>

    );

}
