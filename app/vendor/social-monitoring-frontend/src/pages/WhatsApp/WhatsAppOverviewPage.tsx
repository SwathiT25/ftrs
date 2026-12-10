import {
    Box,
    Grid,
    Typography,
} from "@mui/material";

import {
    HubRounded as HubRoundedIcon,
    CheckCircleRounded as CheckCircleRoundedIcon,
    WhatsApp as WhatsAppIcon,
    ForumRounded as ForumRoundedIcon,
} from "@mui/icons-material";

import { useQuery } from "@tanstack/react-query";

import { getWhatsappPipelineSummary } from "../../services/system";
import type { WhatsappOverviewResponse } from "../../types/whatsapp";

import WhatsAppStatusCard from "../../components/dashboard/WhatsAppStatusCard";
import MetricCard from "../../components/dashboard/MetricCard";
import SystemHealthBanner from "../../components/dashboard/SystemHealthBanner";

export default function WhatsAppOverviewPage() {
    const { data, isLoading, error } = useQuery<WhatsappOverviewResponse>({
        queryKey: ["whatsapp-overview"],
        queryFn: getWhatsappPipelineSummary,
    });

    const pipelines = data?.pipelines ?? [];
    const successful = pipelines.filter((p) => {
        const s = (p.status ?? "").toUpperCase();
        return s === "SUCCESS" || s === "PARTIAL_SUCCESS" || s === "PARTIAL";
    }).length;
    const running = pipelines.filter((p) => (p.status ?? "").toUpperCase() === "RUNNING").length;
    const partial = pipelines.filter((p) => {
        const s = (p.status ?? "").toUpperCase();
        return s === "PARTIAL_SUCCESS" || s === "PARTIAL";
    }).length;
    const hasFailed = pipelines.some((p) => {
        const s = (p.status ?? "").toUpperCase();
        return s === "FAILED" || s === "FAILURE" || s === "ERROR";
    });
    const hasRunning = running > 0;
    const healthy = !hasRunning && !hasFailed && partial === 0;

    if (isLoading) {
        return <Typography sx={{ p: 3 }}>Loading WhatsApp Overview...</Typography>;
    }

    if (error) {
        return (
            <Typography color="error" sx={{ p: 3 }}>
                Failed to load WhatsApp pipeline summary.
            </Typography>
        );
    }

    return (
        <>
            <Box sx={{ mb: 4 }}>
                <Typography variant="h3" sx={{ fontWeight: 800, mb: 1, display: "flex", alignItems: "center", gap: 1.5 }}>
                    <WhatsAppIcon fontSize="large" sx={{ color: "#25d366" }} /> WhatsApp Overview
                </Typography>
                <Typography variant="body1" color="text.secondary">
                    Operational health, message volume, and channel statistics for WhatsApp monitoring.
                </Typography>
            </Box>

            <SystemHealthBanner healthy={healthy} running={hasRunning} failed={hasFailed} partial={partial > 0} />

            <Typography variant="h5" sx={{ fontWeight: 700, mb: 3, mt: 3 }}>
                System Metrics
            </Typography>

            <Grid container spacing={3} sx={{ mb: 4 }}>

                <Grid size={{ xs: 12, sm: 4 }}>
                    <MetricCard
                        title="Total Messages"
                        subtitle="Scraped messages"
                        value={data?.executive?.total_messages ?? 0}
                        color="#2563eb"
                        icon={<ForumRoundedIcon />}
                    />
                </Grid>

                <Grid size={{ xs: 12, sm: 4 }}>
                    <MetricCard
                        title="Active Channels"
                        subtitle="Monitored sources"
                        value={data?.executive?.total_channels ?? 0}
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
                        <WhatsAppStatusCard pipeline={pipeline} />
                    </Grid>
                ))}
            </Grid>
        </>
    );
}
