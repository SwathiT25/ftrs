import {
    Box,
    Grid,
} from "@mui/material";

import PageHeader from "../../components/common/PageHeader/PageHeader";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";

import type { RedditStatisticsResponse } from "../../types/redditStatistics";

import { getRedditStatistics } from "../../services/redditStatistics";
import StatisticCard from "../../components/statistics/StatisticCard";
import StatisticsSection from "../../components/statistics/StatisticsSection";
import RedditStatisticsFilters from "../../components/statistics/RedditStatisticsFilters";
import ChartCard from "../../components/statistics/ChartCard";
import CollectionTrendChart from "../../components/statistics/charts/CollectionTrendChart";
import RedditTopContributors from "../../components/statistics/charts/RedditTopContributors";


export default function RedditStatisticsPage() {
    const [filters, setFilters] = useState({
        dateRange: "7d",
        pipeline: "all",
        groupBy: "day",
    });

    const { data: statistics = null } = useQuery<RedditStatisticsResponse>({
        queryKey: ["reddit-statistics", filters],
        queryFn: () => getRedditStatistics(filters),
        retry: 2,
    });


    return (
        <Box>

            <PageHeader
                title="Reddit Statistics"
                subtitle="Operational analytics and monitoring insights across all Reddit monitoring pipelines."
            />

            <Box
                sx={{
                    mt: 0,
                    display: "flex",
                    flexDirection: "column",
                    gap: 3,
                }}
            >
                <RedditStatisticsFilters
                    filters={filters}
                    onFiltersChange={setFilters}
                />

                <Grid
                    container
                    spacing={2}
                >
                    <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                        <StatisticCard
                            title="Total Posts (all time)"
                            value={statistics?.executive.total_posts ?? "--"}
                        />
                    </Grid>

                    <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                        <StatisticCard
                            title="Configured Keywords / Subreddits"
                            value={`${statistics?.executive.configured_keywords ?? "--"} / ${statistics?.executive.configured_hashtags ?? "--"}`}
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
                        title="Posts collected"
                        subtitle="Number of posts collected in each period"
                    >
                        <CollectionTrendChart
                            data={statistics?.collection.posts_trend ?? []}
                            groupBy={filters.groupBy}
                            label="posts"
                        />
                    </ChartCard>
                </StatisticsSection>

                <StatisticsSection
                    title="Collection Analytics"
                    subtitle="Keywords producing the most posts."
                >
                    <Grid
                        container
                        spacing={2}
                    >

                        <Grid
                            size={{ xs: 12 }}
                        >

                            <ChartCard

                                title="Top Keywords"

                                subtitle="Keywords producing the highest number of posts"

                            >

                                <RedditTopContributors
                                    data={statistics?.collection.keyword_distribution ?? []}
                                />

                            </ChartCard>

                        </Grid>

                    </Grid>
                </StatisticsSection>

            </Box>

        </Box>
    );
}
