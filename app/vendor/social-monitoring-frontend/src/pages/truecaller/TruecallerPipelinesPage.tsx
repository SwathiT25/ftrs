import { Stack } from "@mui/material";

import PageHeader from "../../components/common/PageHeader/PageHeader";
import TruecallerPipelineRunsTable from "../../components/truecaller/TruecallerPipelineRunsTable";

export default function TruecallerPipelinesPage() {
    return (
        <Stack spacing={3}>
            <PageHeader
                title="Pipelines"
                subtitle="Monitor Truecaller execution history and pipeline health"
            />

            <TruecallerPipelineRunsTable />
        </Stack>
    );
}
