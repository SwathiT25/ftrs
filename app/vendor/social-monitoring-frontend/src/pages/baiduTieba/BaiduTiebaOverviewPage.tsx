import {
    Box,
    Grid,
    Typography,
} from "@mui/material";

import {
    HubRounded as HubRoundedIcon,
    CheckCircleRounded as CheckCircleRoundedIcon,
    PlayCircleRounded as PlayCircleRoundedIcon,
} from "@mui/icons-material";

import { useQuery } from "@tanstack/react-query";

import { getBaiduTiebaOverview } from "../../services/baiduTieba";
import type { BaiduTiebaOverviewResponse } from "../../types/baiduTieba";

import BaiduTiebaStatusCard from "../../components/baiduTieba/BaiduTiebaStatusCard";
import MetricCard from "../../components/dashboard/MetricCard";
import SystemHealthBanner from "../../components/dashboard/SystemHealthBanner";

// Same layout as the other platforms' Overview pages (TikTok, Mastodon, ...):
// heading, health banner, four metric cards, one status card per pipeline.

type Pipeline = Record<string, unknown> & {
    pipeline_name?: string;
    status?: string;
};

const statusOf = (p: Pipeline) =>
    String(p.status ?? "").trim().toLowerCase().replace(/[\s-]+/g, "_");

export default function BaiduTiebaOverviewPage() {

    const {
        data,
        isLoading,
        error,
    } = useQuery<BaiduTiebaOverviewResponse>({
        queryKey: ["baidu-tieba-overview"],
        queryFn: getBaiduTiebaOverview,
        refetchInterval: 15_000,
    });

    const pipelines = ((data as { pipelines?: Pipeline[] } | undefined)?.pipelines ?? []);

    const successful = pipelines.filter(p => {
        const s = statusOf(p);
        return s === "success" || s === "partial" || s === "partial_success";
    }).length;

    const running = pipelines.filter(p => statusOf(p) === "running").length;

    const partial = pipelines.filter(p => {
        const s = statusOf(p);
        return s === "partial" || s === "partial_success";
    }).length;

    const failed = pipelines.filter(p => {
        const status = statusOf(p);
        return status === "failed" || status === "failure" || status === "error";
    }).length;

    const healthy =
        running === 0 &&
        failed === 0 &&
        partial === 0 &&
        successful === pipelines.length;

    if (isLoading) {
        return <Typography>Loading...</Typography>;
    }

    if (error) {
        return (
            <Typography color="error">
                Failed to load pipeline summary.
            </Typography>
        );
    }

    return (
        <>
            <Box sx={{ mb: 5 }}>
                <Typography
                    variant="h3"
                    sx={{ fontWeight: 800, mb: 1 }}
                >
                    Baidu Tieba Overview
                </Typography>

                <Typography variant="body1" color="text.secondary">
                    Operational health of Baidu Tieba monitoring pipelines.
                </Typography>
            </Box>

            <SystemHealthBanner
                healthy={healthy}
                running={running > 0}
                failed={failed > 0}
                partial={partial > 0}
            />

            <Typography
                variant="h5"
                sx={{ fontWeight: 700, mb: 3, mt: 2 }}
            >
                Pipeline Status
            </Typography>

            <Grid container spacing={3} sx={{ mb: 4 }}>

                <Grid size={{ xs: 12, sm: 4 }}>
                    <MetricCard
                        title="Active Pipelines"
                        subtitle="Baidu Tieba services"
                        value={pipelines.length}
                        color="#7c3aed"
                        icon={<HubRoundedIcon />}
                    />
                </Grid>

                <Grid size={{ xs: 12, sm: 4 }}>
                    <MetricCard
                        title="Healthy Pipelines"
                        subtitle="Successful pipelines"
                        value={successful}
                        color="#16a34a"
                        icon={<CheckCircleRoundedIcon />}
                    />
                </Grid>

                <Grid size={{ xs: 12, sm: 4 }}>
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
                    <Grid
                        key={String(pipeline.pipeline_name ?? "baidu_tieba")}
                        size={{ xs: 12, md: 4 }}
                    >
                        <BaiduTiebaStatusCard pipeline={pipeline} />
                    </Grid>
                ))}
            </Grid>
        </>
    );
}
