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

import {
    getTwitterPipelineSummary,
} from "../../services/system";

import type {
    TwitterOverviewResponse,
} from "../../types/twitterPipeline";

import TwitterStatusCard from "../../components/dashboard/TwitterStatusCard";
import MetricCard from "../../components/dashboard/MetricCard";
import SystemHealthBanner from "../../components/dashboard/SystemHealthBanner";

export default function OverviewPage() {
    const {
        data,
        isLoading,
        error,
    } = useQuery<TwitterOverviewResponse>({
        queryKey: ["twitter-overview"],
        queryFn: getTwitterPipelineSummary,
        refetchInterval: 45_000,
    });

    const pipelines = data?.pipelines ?? [];

    const successful = pipelines.filter(
        (p) =>
            p.status.toLowerCase() === "success"
    ).length;

    const running = pipelines.filter(
        (p) =>
            p.status.toLowerCase() === "running"
    ).length;

    const failed = pipelines.filter(
        (p) => {
            const status = p.status.toLowerCase();

            return (
                status === "failed" ||
                status === "partial_success"
            );
        }
    ).length;

    const healthy =
        running === 0 &&
        failed === 0 &&
        successful === pipelines.length;

    if (isLoading) {
        return (
            <Typography>
                Loading...
            </Typography>
        );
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
            {/* HEADER */}
            <Box sx={{ mb: 5 }}>
                <Typography
                    variant="h3"
                    sx={{
                        fontWeight: 800,
                        mb: 1,
                    }}
                >
                    Twitter Overview
                </Typography>

                <Typography
                    variant="body1"
                    color="text.secondary"
                >
                    Operational health of Twitter (X)
                    monitoring pipelines.
                </Typography>
            </Box>

            {/* HEALTH */}
            <SystemHealthBanner
                healthy={healthy}
                running={running > 0}
                failed={failed > 0}
            />

            {/* PIPELINE STATUS */}
            <Typography
                variant="h5"
                sx={{
                    fontWeight: 700,
                    mb: 3,
                    mt: 2,
                }}
            >
                Pipeline Status
            </Typography>

            <Grid
                container
                spacing={3}
                sx={{ mb: 4 }}
            >

                <Grid size={{ xs: 12, sm: 4 }}>
                    <MetricCard
                        title="Active Pipelines"
                        subtitle="Twitter services"
                        value={pipelines.length}
                        color="#7c3aed"
                        icon={
                            <HubRoundedIcon />
                        }
                    />
                </Grid>

                <Grid size={{ xs: 12, sm: 4 }}>
                    <MetricCard
                        title="Healthy Pipelines"
                        subtitle="Successful pipelines"
                        value={successful}
                        color="#16a34a"
                        icon={
                            <CheckCircleRoundedIcon />
                        }
                    />
                </Grid>

                <Grid size={{ xs: 12, sm: 4 }}>
                    <MetricCard
                        title="Running Pipeline"
                        subtitle="Currently executing"
                        value={running}
                        color="#ea580c"
                        icon={
                            <PlayCircleRoundedIcon />
                        }
                    />
                </Grid>
            </Grid>

            {/* TWITTER PIPELINES */}
            <Grid
                container
                spacing={3}
            >
                {pipelines.map((pipeline) => (
                    <Grid
                        key={pipeline.pipeline_name}
                        size={{
                            xs: 12,
                            md: 4,
                        }}
                    >
                        <TwitterStatusCard
                            pipeline={pipeline}
                        />
                    </Grid>
                ))}
            </Grid>
        </>
    );
}