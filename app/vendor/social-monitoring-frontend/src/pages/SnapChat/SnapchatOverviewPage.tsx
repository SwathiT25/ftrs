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
    getSnapchatPipelineSummary,
} from "../../services/system";

import type {
    LinkedinOverviewResponse,
} from "../../types/linkedinPipeline";

import LinkedInStatusCard from "../../components/dashboard/LinkedInStatusCard";
import MetricCard from "../../components/dashboard/MetricCard";
import SystemHealthBanner from "../../components/dashboard/SystemHealthBanner";



export default function SnapchatOverviewPage() {

    const {

        data,

        isLoading,

        error,

    } = useQuery<LinkedinOverviewResponse>({
            queryKey: ["snapchat-overview"],
            queryFn: getSnapchatPipelineSummary,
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
        
    const healthy =

        running === 0 &&

        successful === pipelines.length;

    const hasRunning = running > 0;

    const hasFailed =
        pipelines.length - successful - running > 0;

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
                    Snapchat Overview
                </Typography>

                <Typography
                    variant="body1"
                    color="text.secondary"
                >
                    Operational health of Snapchat monitoring pipeline.
                </Typography>

            </Box>

            <SystemHealthBanner
                healthy={healthy}
                running={hasRunning}
                failed={hasFailed}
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
                        subtitle="Snapchat pipeline"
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

                            <LinkedInStatusCard
                                pipeline={pipeline}
                            />

                        </Grid>

                    ))

                }

            </Grid>

        </>

    );

}