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

    getWeiboPipelineSummary,

} from "../../services/system";
import type {
    WeiboOverviewResponse,
} from "../../types/weiboPipeline";

import WeiboStatusCard from "../../components/dashboard/WeiboStatusCard";
import MetricCard from "../../components/dashboard/MetricCard";
import SystemHealthBanner from "../../components/dashboard/SystemHealthBanner";



export default function WeiboOverviewPage() {

    const {

        data,

        isLoading,

        error,

    } = useQuery<WeiboOverviewResponse>({

        queryKey: ["weibo-overview"],

        queryFn: getWeiboPipelineSummary,

    });

    const pipelines = data?.pipelines ?? [];

    // weibo_pipeline_runs' status is a 3-value set (success/partial/
    // failure), not the 5-value one most other platforms use -- there is
    // no "running" state at all (the summary row is only ever written
    // once, at the end of a run), so that bucket is always 0 here.
    const successful =
        pipelines.filter(
            p => {
                const s = (p.status ?? "").toLowerCase();
                return s === "success" || s === "partial" || s === "partial_success";
            }
        ).length;

    const running = 0;

    const partial =
        pipelines.filter(
            p => {
                const s = (p.status ?? "").toLowerCase();
                return s === "partial" || s === "partial_success";
            }
        ).length;

    const failed =
        pipelines.filter(
            p => {
                const status = (p.status ?? "").toLowerCase();
                return status === "failure" || status === "failed" || status === "error";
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
                    Weibo Overview
                </Typography>

                <Typography
                    variant="body1"
                    color="text.secondary"
                >
                    Operational health of Weibo monitoring pipelines.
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
                    No Weibo pipeline runs found in the database yet.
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
                        subtitle="Weibo"
                        value={1}
                        color="#2563eb"
                        icon={<PublicRoundedIcon />}
                    />

                </Grid>

                <Grid size={{ xs: 6, md: 3 }}>

                    <MetricCard
                        title="Active Pipelines"
                        subtitle="Weibo services"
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

                            <WeiboStatusCard

                                pipeline={pipeline}

                            />

                        </Grid>

                    ))

                }

            </Grid>

        </>

    );

}