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

import {

    useQuery,

} from "@tanstack/react-query";

import {

    getMastodonPipelineSummary,

} from "../../services/system";
import type {
    MastodonOverviewResponse,
} from "../../types/mastodonPipeline";

import MastodonStatusCard from "../../components/dashboard/MastodonStatusCard";
import MetricCard from "../../components/dashboard/MetricCard";
import SystemHealthBanner from "../../components/dashboard/SystemHealthBanner";



export default function MastodonOverviewPage() {

    const {

        data,

        isLoading,

        error,

    } = useQuery<MastodonOverviewResponse>({

        queryKey: ["mastodon-overview"],

        queryFn: getMastodonPipelineSummary,

    });

    const pipelines = data?.pipelines ?? [];

    // mastodon_pipeline_run's status has a 5th state Facebook's doesn't
    // ('skipped'), folded into neither "successful" nor "failed" here --
    // a benign skip shouldn't count as a failure.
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
                return status === "failed" || status === "failure" || status === "error";
            }
        ).length;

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
                    Mastodon Overview
                </Typography>

                <Typography
                    variant="body1"
                    color="text.secondary"
                >
                    Operational health of Mastodon monitoring pipelines.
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

                <Grid size={{ xs: 12, sm: 4 }}>

                    <MetricCard
                        title="Active Pipelines"
                        subtitle="Mastodon services"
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

                {

                    pipelines.map((pipeline) => (

                        <Grid

                            key={pipeline.pipeline_name}

                            size={{ xs: 12, md: 4 }}

                        >

                            <MastodonStatusCard

                                pipeline={pipeline}

                            />

                        </Grid>

                    ))

                }

            </Grid>

        </>

    );

}
