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

    getTruthSocialPipelineSummary,

} from "../../services/system";
import type {
    TruthSocialOverviewResponse,
} from "../../types/truthsocialPipeline";

import TruthSocialStatusCard from "../../components/dashboard/TruthSocialStatusCard";
import MetricCard from "../../components/dashboard/MetricCard";
import SystemHealthBanner from "../../components/dashboard/SystemHealthBanner";



export default function OverviewPage() {

    const {

        data,

        isLoading,

        error,

    } = useQuery<TruthSocialOverviewResponse>({

        queryKey: ["truthsocial-overview"],

        queryFn: getTruthSocialPipelineSummary,

        refetchInterval: 45_000,

    });

    const pipelines = data?.pipelines ?? [];

    const successful =
        pipelines.filter(
            p => p.status === "SUCCESS"
        ).length;

    const running =
        pipelines.filter(
            p => p.status === "RUNNING"
        ).length;

    const failed =
        pipelines.some(
            p => p.status === "FAILED"
        );

    const healthy =

        running === 0 &&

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
                    Truth Social Overview
                </Typography>

                <Typography
                    variant="body1"
                    color="text.secondary"
                >
                    Operational health of Truth Social monitoring pipelines.
                </Typography>

            </Box>

            <SystemHealthBanner
                healthy={healthy}
                running={running > 0}
                failed={failed}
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
                        subtitle="Truth Social services"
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

                            <TruthSocialStatusCard

                                pipeline={pipeline}

                            />

                        </Grid>

                    ))

                }

            </Grid>

        </>

    );

}
