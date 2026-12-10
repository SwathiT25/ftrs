import { Stack } from "@mui/material";

import PageHeader from "../../components/common/PageHeader/PageHeader";
import BaiduTiebaPipelineRunsTable from "../../components/baiduTieba/BaiduTiebaPipelineRunsTable";

export default function BaiduTiebaPipelinesPage() {
    return (
        <Stack spacing={3}>
            <PageHeader
                title="Pipelines"
                subtitle="Monitor Baidu Tieba execution history and pipeline health"
            />

            <BaiduTiebaPipelineRunsTable />
        </Stack>
    );
}
