import { Stack } from "@mui/material";
import RefreshRoundedIcon from "@mui/icons-material/RefreshRounded";

import WechatPipelineRunsTable from "../../components/wechat/WechatPipelineRunsTable";
import PageHeader from "../../components/common/PageHeader/PageHeader";

export default function WechatPipelinesPage() {
    return (
        <Stack spacing={3}>
            <PageHeader
                title="Pipelines"
                subtitle="Monitor WeChat execution history and pipeline health"
                actions={<RefreshRoundedIcon />}
            />
            <WechatPipelineRunsTable />
        </Stack>
    );
}
