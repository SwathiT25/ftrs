import { Stack, Typography } from "@mui/material";

import BaiduImagePipelineRunsTable from "../../components/baiduImage/BaiduImagePipelineRunsTable";

export default function BaiduImagePipelinesPage() {
    return (
        <Stack spacing={3}>
            <div>
                <Typography variant="h4" sx={{ fontWeight: 700 }}>
                    Baidu Image Pipelines
                </Typography>

                <Typography color="text.secondary">
                    Pipeline execution history and processing status
                </Typography>
            </div>

            <BaiduImagePipelineRunsTable />
        </Stack>
    );
}