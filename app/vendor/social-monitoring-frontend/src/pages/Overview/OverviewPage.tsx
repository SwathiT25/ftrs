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

    getYoutubePipelineSummary,
    getPipelineRuns

} from "../../services/system";

import StatusCard from "../../components/dashboard/StatusCard";
import MetricCard from "../../components/dashboard/MetricCard";
import SystemHealthBanner from "../../components/dashboard/SystemHealthBanner";
import RecentActivity from "../../components/activity/RecentActivity";




export default function OverviewPage() {

    const {

        data,

        isLoading,

        error,

    } = useQuery({

        queryKey: ["youtube-pipeline-summary"],

        queryFn: getYoutubePipelineSummary,

        refetchInterval: 45_000,

    });

    const {

        data: pipelineRuns,

    } = useQuery({

        queryKey: ["pipeline-runs"],

        queryFn: getPipelineRuns,

        refetchInterval: 45_000,

    });

    const latestRuns = pipelineRuns?.slice(0, 5) ?? [];

    const running =
        data?.filter(
            pipeline => pipeline.status === "RUNNING"
        ).length ?? 0;

    const hasRunning = running > 0;

    const failed =
        latestRuns.some(
            run =>
                run.status === "FAILED" ||
                run.status === "ERROR"
        );

    const healthy =
        !hasRunning && !failed;

    const successful =
        data?.filter(
            pipeline => pipeline.status === "SUCCESS"
        ).length ?? 0;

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
                    Overview
                </Typography>

                <Typography
                    variant="body1"
                    color="text.secondary"
                >
                    Operational health of all monitoring pipelines.
                </Typography>

            </Box>

            <SystemHealthBanner
                healthy={healthy}
                running={hasRunning}
                failed={failed}
            />

            <Typography
                variant="h6"
                sx={{
                    mt: 5,
                    mb: 2,
                    fontWeight: 700,
                }}
            >
                Pipeline Health
            </Typography>
            
            <Box
                sx={{
                    mt: 5,
                    mb: 3,
                }}
            >

                <RecentActivity

                    activities={pipelineRuns?.slice(0, 5) ?? []}

                />

            </Box>

            <Grid
                container
                spacing={3}

                sx={{

                    mb: 4,

                }}

            >

                <Grid size={{ xs: 12, sm: 4 }}>

                    <MetricCard
                        title="Pipelines"
                        subtitle="Monitoring services"
                        value={data?.length ?? 0}
                        color="#7c3aed"
                        icon={<HubRoundedIcon />}
                    />

                </Grid>

                <Grid size={{ xs: 12, sm: 4 }}>

                    <MetricCard
                        title="Healthy"
                        subtitle="Successful pipelines"
                        value={successful}
                        color="#16a34a"
                        icon={<CheckCircleRoundedIcon />}
                    />

                </Grid>

                <Grid size={{ xs: 12, sm: 4 }}>

                    <MetricCard
                        title="Running"
                        subtitle="Currently executing"
                        value={running}
                        color="#ea580c"
                        icon={<PlayCircleRoundedIcon />}
                    />

                </Grid>

            </Grid>

            <Grid container spacing={3}>

                {

                    data?.map((pipeline) => (

                        <Grid

                            key={pipeline.pipeline_name}

                            size={{ xs: 12, md: 4 }}

                        >

                            <StatusCard

                                pipeline={pipeline}

                            />

                        </Grid>

                    ))

                }

            </Grid>

        </>

    );

}