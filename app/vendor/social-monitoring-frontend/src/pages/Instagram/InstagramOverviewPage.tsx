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

    getInstagramPipelineSummary,

} from "../../services/system";
import type {
    InstagramOverviewResponse,
} from "../../types/instagramPipeline";

import InstagramStatusCard from "../../components/dashboard/InstagramStatusCard";
import MetricCard from "../../components/dashboard/MetricCard";
import SystemHealthBanner from "../../components/dashboard/SystemHealthBanner";



export default function InstagramOverviewPage() {

    const {

        data,

        isLoading,

        error,

    } = useQuery<InstagramOverviewResponse>({

        queryKey: ["instagram-overview"],

        queryFn: getInstagramPipelineSummary,

        refetchInterval: 45_000,

    });

    const pipelines = data?.pipelines ?? [];

    // instagram_pipeline_run's status is lowercase and has a 4th state
    // (partial_success) that LinkedIn's status set doesn't have.
    const successful =
        pipelines.filter(
            p => p.status.toLowerCase() === "success"
        ).length;

    const running =
        pipelines.filter(
            p => p.status.toLowerCase() === "running"
        ).length;

    const failed =
        pipelines.filter(
            p => {
                const status = p.status.toLowerCase();
                return status === "failed" || status === "partial_success";
            }
        ).length;

    const healthy =
        running === 0 &&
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
                    Instagram Overview
                </Typography>

                <Typography
                    variant="body1"
                    color="text.secondary"
                >
                    Operational health of Instagram monitoring pipelines.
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

                <Grid size={{ xs: 12, sm: 4 }}>

                    <MetricCard
                        title="Active Pipelines"
                        subtitle="Instagram services"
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

                            <InstagramStatusCard

                                pipeline={pipeline}

                            />

                        </Grid>

                    ))

                }

            </Grid>

        </>

    );

}
