import { Stack, Typography } from "@mui/material";

import BaiduVideoPipelineRunsTable from "../../components/baiduVideo/BaiduVideoPipelineRunsTable";

export default function BaiduVideoPipelinesPage() {
    return (
        <Stack spacing={3}>
            <div>
                <Typography variant="h4" sx={{ fontWeight: 700 }}>
                    Baidu Video Pipelines
                </Typography>

                <Typography color="text.secondary">
                    Pipeline execution history and processing status
                </Typography>
            </div>

            <BaiduVideoPipelineRunsTable />
        </Stack>
    );
}