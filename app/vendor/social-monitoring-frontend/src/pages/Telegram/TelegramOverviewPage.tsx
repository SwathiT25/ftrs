import {
    Box,
    Grid,
    Typography,
} from "@mui/material";

import {
    HubRounded as HubRoundedIcon,
    CheckCircleRounded as CheckCircleRoundedIcon,
    Telegram as TelegramIcon,
    ForumRounded as ForumRoundedIcon,
} from "@mui/icons-material";

import { useQuery } from "@tanstack/react-query";

import { getTelegramPipelineSummary } from "../../services/telegram";
import type { TelegramOverviewResponse } from "../../types/telegramPipeline";

import TelegramStatusCard from "../../components/dashboard/TelegramStatusCard";
import MetricCard from "../../components/dashboard/MetricCard";
import SystemHealthBanner from "../../components/dashboard/SystemHealthBanner";

export default function TelegramOverviewPage() {
    const { data, isLoading, error } = useQuery<TelegramOverviewResponse>({
        queryKey: ["telegram-overview"],
        queryFn: getTelegramPipelineSummary,
        refetchInterval: 45_000,
    });

    const pipelines = data?.pipelines ?? [];
    const successful = pipelines.filter((p) => p.status === "SUCCESS").length;
    const running = pipelines.filter((p) => p.status === "RUNNING").length;
    const healthy = running === 0 && (pipelines.length === 0 || successful === pipelines.length);
    const hasRunning = running > 0;
    const hasFailed = pipelines.length - successful - running > 0;

    if (isLoading) {
        return <Typography sx={{ p: 3 }}>Loading Telegram Overview...</Typography>;
    }

    if (error) {
        return (
            <Typography color="error" sx={{ p: 3 }}>
                Failed to load Telegram pipeline summary.
            </Typography>
        );
    }

    return (
        <>
            <Box sx={{ mb: 4 }}>
                <Typography variant="h3" sx={{ fontWeight: 800, mb: 1, display: "flex", alignItems: "center", gap: 1.5 }}>
                    <TelegramIcon fontSize="large" color="primary" /> Telegram Overview
                </Typography>
                <Typography variant="body1" color="text.secondary">
                    Operational health, message volume, and channel statistics for Telegram monitoring.
                </Typography>
            </Box>

            <SystemHealthBanner healthy={healthy} running={hasRunning} failed={hasFailed} />

            <Typography variant="h5" sx={{ fontWeight: 700, mb: 3, mt: 3 }}>
                System Metrics
            </Typography>

            <Grid container spacing={3} sx={{ mb: 4 }}>

                <Grid size={{ xs: 12, sm: 4 }}>
                    <MetricCard
                        title="Total Messages"
                        subtitle="Scraped posts"
                        value={data?.executive.total_posts ?? 0}
                        color="#2563eb"
                        icon={<ForumRoundedIcon />}
                    />
                </Grid>

                <Grid size={{ xs: 12, sm: 4 }}>
                    <MetricCard
                        title="Active Channels"
                        subtitle="Monitored sources"
                        value={data?.executive.total_channels ?? 0}
                        color="#7c3aed"
                        icon={<HubRoundedIcon />}
                    />
                </Grid>

                <Grid size={{ xs: 12, sm: 4 }}>
                    <MetricCard
                        title="Healthy Pipelines"
                        subtitle="Successful runs"
                        value={successful}
                        color="#16a34a"
                        icon={<CheckCircleRoundedIcon />}
                    />
                </Grid>
            </Grid>

            <Typography variant="h5" sx={{ fontWeight: 700, mb: 3 }}>
                Pipeline Status
            </Typography>

            <Grid container spacing={3} sx={{ mb: 4 }}>
                {pipelines.map((pipeline) => (
                    <Grid key={pipeline.pipeline_name} size={{ xs: 12, md: 4 }}>
                        <TelegramStatusCard pipeline={pipeline} />
                    </Grid>
                ))}
            </Grid>
        </>
    );
}
