import { Stack } from "@mui/material";

import PageHeader from "../../components/common/PageHeader/PageHeader";
import ElementPipelineRunsTable from "../../components/element/ElementPipelineRunsTable";

export default function ElementPipelinesPage() {
    return (
        <Stack spacing={3}>
            <PageHeader
                title="Pipelines"
                subtitle="Monitor Element execution history and pipeline health"
            />

            <ElementPipelineRunsTable />
        </Stack>
    );
}
