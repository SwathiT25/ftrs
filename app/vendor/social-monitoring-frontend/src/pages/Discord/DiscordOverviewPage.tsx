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

    getDiscordPipelineSummary,

} from "../../services/system";
import type {
    DiscordOverviewResponse,
} from "../../types/discord";

import DiscordStatusCard from "../../components/discord/DiscordStatusCard";
import MetricCard from "../../components/dashboard/MetricCard";
import SystemHealthBanner from "../../components/dashboard/SystemHealthBanner";



export default function DiscordOverviewPage() {

    const {

        data,

        isLoading,

        error,

    } = useQuery<DiscordOverviewResponse>({

        queryKey: ["discord-overview"],

        queryFn: getDiscordPipelineSummary,

    });

    const pipelines = data?.pipelines ?? [];

    // discord_pipeline_run keeps a RUNNING row while the scraper works; a run
    // stuck in RUNNING for hours is reported as TIMEOUT (see
    // services/pipeline_filters.py). Anything that is neither success nor
    // running counts as a problem.
    const successful =
        pipelines.filter(
            p => {
                const s = (p.status ?? "").toLowerCase();
                return s === "success" || s === "partial_success" || s === "partial";
            }
        ).length;

    const running =
        pipelines.filter(
            p => (p.status ?? "").toLowerCase() === "running"
        ).length;

    const partial =
        pipelines.filter(
            p => {
                const s = (p.status ?? "").toLowerCase();
                return s === "partial_success" || s === "partial";
            }
        ).length;

    const failed =
        pipelines.filter(
            p => {
                const status = (p.status ?? "").toLowerCase();
                return status !== "success" && status !== "running" && status !== "partial_success" && status !== "partial";
            }
        ).length;

    const hasData = pipelines.length > 0;

    const healthy =
        hasData &&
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
                    Discord Overview
                </Typography>

                <Typography
                    variant="body1"
                    color="text.secondary"
                >
                    Operational health of Discord monitoring pipelines.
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

                <Typography
                    color="text.secondary"
                    sx={{
                        mb: 2,
                    }}
                >
                    No Discord pipeline runs found in the database yet.
                </Typography>

            )}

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
                        subtitle="Discord"
                        value={1}
                        color="#2563eb"
                        icon={<PublicRoundedIcon />}
                    />

                </Grid>

                <Grid size={{ xs: 6, md: 3 }}>

                    <MetricCard
                        title="Active Pipelines"
                        subtitle="Discord services"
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

                            <DiscordStatusCard

                                pipeline={pipeline}

                            />

                        </Grid>

                    ))

                }

            </Grid>

        </>

    );

}