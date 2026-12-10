import { Box, Grid, Typography } from "@mui/material";
import {
    PublicRounded as PublicRoundedIcon,
    HubRounded as HubRoundedIcon,
    CheckCircleRounded as CheckCircleRoundedIcon,
    PlayCircleRounded as PlayCircleRoundedIcon,
} from "@mui/icons-material";
import { useQuery } from "@tanstack/react-query";

import { getWechatOverview } from "../../services/wechat";
import type { WechatOverviewResponse } from "../../types/wechat";
import WechatStatusCard from "../../components/wechat/WechatStatusCard";
import MetricCard from "../../components/dashboard/MetricCard";
import SystemHealthBanner from "../../components/dashboard/SystemHealthBanner";

export default function WechatOverviewPage() {
    const { data, isLoading, error } = useQuery<WechatOverviewResponse>({
        queryKey: ["wechat-overview"],
        queryFn: getWechatOverview,
    });

    const pipelines = data?.pipelines ?? [];

    const successful = pipelines.filter((p) => {
        const s = (p.status ?? "").toLowerCase();
        return s === "success" || s === "partial" || s === "partial_success";
    }).length;

    const running = pipelines.filter((p) => (p.status ?? "").toLowerCase() === "running").length;

    const partial = pipelines.filter((p) => {
        const s = (p.status ?? "").toLowerCase();
        return s === "partial" || s === "partial_success";
    }).length;

    const failed = pipelines.filter((p) => {
        const s = (p.status ?? "").toLowerCase();
        return s === "failure" || s === "failed" || s === "error" || s === "timeout";
    }).length;

    const hasData = pipelines.length > 0;
    const healthy = hasData && failed === 0 && partial === 0 && successful === pipelines.length;

    if (isLoading) {
        return <Typography>Loading...</Typography>;
    }

    if (error) {
        return <Typography color="error">Failed to load pipeline summary.</Typography>;
    }

    return (
        <>
            <Box sx={{ mb: 5 }}>
                <Typography variant="h3" sx={{ fontWeight: 800, mb: 1 }}>
                    WeChat Overview
                </Typography>
                <Typography variant="body1" color="text.secondary">
                    Operational health of WeChat monitoring pipelines.
                </Typography>
            </Box>

            {hasData ? (
                <SystemHealthBanner
                    healthy={healthy}
                    running={running > 0}
                    failed={failed > 0}
                    partial={partial > 0}
                />
            ) : (
                <Typography color="text.secondary" sx={{ mb: 2 }}>
                    No WeChat pipeline runs found in the database yet.
                </Typography>
            )}

            <Typography variant="h5" sx={{ fontWeight: 700, mb: 3, mt: 2 }}>
                Pipeline Status
            </Typography>

            <Grid container spacing={3} sx={{ mb: 4 }}>
                <Grid size={{ xs: 6, md: 3 }}>
                    <MetricCard
                        title="Platform"
                        subtitle="WeChat"
                        value={1}
                        color="#16a34a"
                        icon={<PublicRoundedIcon />}
                    />
                </Grid>

                <Grid size={{ xs: 6, md: 3 }}>
                    <MetricCard
                        title="Active Pipelines"
                        subtitle="WeChat services"
                        value={pipelines.length}
                        color="#7c3aed"
                        icon={<HubRoundedIcon />}
                    />
                </Grid>

                <Grid size={{ xs: 6, md: 3 }}>
                    <MetricCard
                        title="Healthy Pipelines"
                        subtitle="Successful pipelines"
                        value={successful}
                        color="#16a34a"
                        icon={<CheckCircleRoundedIcon />}
                    />
                </Grid>

                <Grid size={{ xs: 6, md: 3 }}>
                    <MetricCard
                        title="Running Pipeline"
                        subtitle="Currently executing"
                        value={running}
                        color="#ea580c"
                        icon={<PlayCircleRoundedIcon />}
                    />
                </Grid>
            </Grid>

            <Grid container spacing={3}>
                {pipelines.map((pipeline) => (
                    <Grid key={pipeline.pipeline_name} size={{ xs: 12, md: 4 }}>
                        <WechatStatusCard pipeline={pipeline} />
                    </Grid>
                ))}
            </Grid>
        </>
    );
}
