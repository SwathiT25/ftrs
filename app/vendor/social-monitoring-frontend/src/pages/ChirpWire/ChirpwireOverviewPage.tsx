import {
    Box,
    Grid,
    Typography,
} from "@mui/material";

import {
    PublicRounded as PublicRoundedIcon,
    HubRounded as HubRoundedIcon,
    CheckCircleRounded as CheckCircleRoundedIcon,
    PlayCircleRounded as PlayCircleRoundedIcon,
} from "@mui/icons-material";

import {

    useQuery,

} from "@tanstack/react-query";

import {

    getChirpwirePipelineSummary,

} from "../../services/system";
import type {
    ChirpwireOverviewResponse,
} from "../../types/chirpwirePipeline";

import ChirpwireStatusCard from "../../components/dashboard/ChirpwireStatusCard";
import MetricCard from "../../components/dashboard/MetricCard";
import SystemHealthBanner from "../../components/dashboard/SystemHealthBanner";



export default function ChirpwireOverviewPage() {

    const {

        data,

        isLoading,

        error,

    } = useQuery<ChirpwireOverviewResponse>({

        queryKey: ["chirpwire-overview"],

        queryFn: getChirpwirePipelineSummary,

    });

    const pipelines = data?.pipelines ?? [];

    // chirpwire_pipeline_runs' status is a 3-value set (success/
    // partial_success/failed), not the 5-value one most other platforms
    // use -- there is no "running" state at all (the summary row is only
    // ever written once, at the end of a run), so that bucket is always 0
    // here.
    const successful =
        pipelines.filter(
            p => p.status.toLowerCase() === "success"
        ).length;

    const running = 0;

    const failed =
        pipelines.filter(
            p => {
                const status = p.status.toLowerCase();
                return status === "failed" || status === "partial_success";
            }
        ).length;

    const healthy =
        failed === 0 &&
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

            <Box
                sx={{
                    mb: 5,
                }}
            >

                <Typography
                    variant="h3"
                    sx={{
                        fontWeight: 800,
                        mb: 1,
                    }}
                >
                    ChirpWire Overview
                </Typography>

                <Typography
                    variant="body1"
                    color="text.secondary"
                >
                    Operational health of ChirpWire monitoring pipelines.
                </Typography>

            </Box>

            <SystemHealthBanner
                healthy={healthy}
                running={running > 0}
                failed={failed > 0}
            />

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

                sx={{

                    mb: 4,

                }}

            >

                <Grid size={{ xs: 6, md: 3 }}>

                    <MetricCard
                        title="Platform"
                        subtitle="ChirpWire"
                        value={1}
                        color="#2563eb"
                        icon={<PublicRoundedIcon />}
                    />

                </Grid>

                <Grid size={{ xs: 6, md: 3 }}>

                    <MetricCard
                        title="Active Pipelines"
                        subtitle="ChirpWire services"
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

                {

                    pipelines.map((pipeline) => (

                        <Grid

                            key={pipeline.pipeline_name}

                            size={{ xs: 12, md: 4 }}

                        >

                            <ChirpwireStatusCard

                                pipeline={pipeline}

                            />

                        </Grid>

                    ))

                }

            </Grid>

        </>

    );

}
