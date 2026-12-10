import {
    Box,
    Grid,
} from "@mui/material";

import PageHeader from "../../components/common/PageHeader/PageHeader";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";

import type{ StatisticsResponse } from "../../types/statistics";

import { getStatistics } from "../../services/statisticsService";
import StatisticCard from "../../components/statistics/StatisticCard";
import StatisticsSection from "../../components/statistics/StatisticsSection";
import StatisticsFilters from "../../components/statistics/StatisticsFilters";
import ChartCard from "../../components/statistics/ChartCard";
import CollectionTrendChart from "../../components/statistics/charts/CollectionTrendChart";
import TopContributors from "../../components/statistics/charts/TopContributors";


export default function StatisticsPage() {

    const [filters, setFilters] = useState({

        dateRange: "7d",

        pipeline: "all",

        groupBy: "day",

    });

    const { data: statistics = null } = useQuery<StatisticsResponse>({
        queryKey: ["statistics", filters],
        queryFn: () => getStatistics(filters),
        retry: 2,
    });


    return (
        <Box>

            <PageHeader
                title="Statistics"
                subtitle="Operational analytics and monitoring insights across all monitoring pipelines for youtube."
            />

            <Box
                sx={{
                    mt: 0,
                    display: "flex",
                    flexDirection: "column",
                    gap: 3,
                }}
            >
                <StatisticsFilters
                    filters={filters}
                    onFiltersChange={setFilters}
                />

                <Grid
                    container
                    spacing={2}
                >
                    <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                        <StatisticCard
                            title="Total Videos"
                            value={statistics?.executive.total_videos ?? "--"}
                        />
                    </Grid>

                    <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                        <StatisticCard
                            title="Total Comments"
                            value={statistics?.executive.total_comments ?? "--"}
                        />
                    </Grid>

                    <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                        <StatisticCard
                            title="Healthy Pipelines"
                            value={`${statistics?.executive.healthy_pipelines ?? "--"} / ${statistics?.executive.configured_pipelines ?? "--"}`}
                        />
                    </Grid>

                    <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                        <StatisticCard
                            title="Failed pipelines"
                            value={statistics?.executive.failed_pipelines ?? "--"}
                        />
                    </Grid>
                </Grid>

                <StatisticsSection
                    title="Collection Trend"
                    subtitle="Data collected over the selected period."
                >
                    <ChartCard
                        title="Videos collected"
                        subtitle="Number of videos collected in each period"
                    >
                        <CollectionTrendChart
                            data={statistics?.collection.posts_trend ?? []}
                            groupBy={filters.groupBy}
                            label="videos"
                        />
                    </ChartCard>
                </StatisticsSection>

                <StatisticsSection
                    title="Content Analytics"
                    subtitle="Video, comment insights."
                >
                    <Grid
                        container
                        spacing={2}
                    >

                        <Grid
                            size={{
                                xs:12,
                                lg: 6
                            }}
                        >

                            <ChartCard

                                title="Top Keywords"

                                subtitle="Keywords producing the highest number of videos"

                            >

                                <TopContributors
                                    data={statistics?.collection.keyword_distribution ?? []}
                                />

                            </ChartCard>

                        </Grid>

                        <Grid
                            size={{
                                xs:12,
                                lg: 6
                            }}
                        >

                            <ChartCard

                                title="Top Channels"

                                subtitle="Configured channels producing the highest number of videos"

                            >

                                <TopContributors
                                    data={statistics?.collection.channel_distribution ?? []}
                                />

                            </ChartCard>

                        </Grid>

                    </Grid>
                </StatisticsSection>

            </Box>

        </Box>
    );
}