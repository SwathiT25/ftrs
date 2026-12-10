import {
    Box,
    Grid,
} from "@mui/material";

import PageHeader from "../../components/common/PageHeader/PageHeader";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";

import type { FacebookStatisticsResponse } from "../../types/facebookStatistics";

import { getFacebookStatistics } from "../../services/facebookStatistics";
import StatisticCard from "../../components/statistics/StatisticCard";
import StatisticsSection from "../../components/statistics/StatisticsSection";
import FacebookStatisticsFilters from "../../components/statistics/FacebookStatisticsFilters";
import ChartCard from "../../components/statistics/ChartCard";
import CollectionTrendChart from "../../components/statistics/charts/CollectionTrendChart";
import FacebookKeywordDistribution from "../../components/statistics/charts/FacebookKeywordDistribution";
import FacebookProfileDistribution from "../../components/statistics/charts/FacebookProfileDistribution";


export default function FacebookStatisticsPage() {
    const [filters, setFilters] = useState({
        dateRange: "7d",
        pipeline: "all",
        groupBy: "day",
    });

    const { data: statistics = null } = useQuery<FacebookStatisticsResponse>({
        queryKey: ["facebook-statistics", filters],
        queryFn: () => getFacebookStatistics(filters),
        retry: 2,
    });


    return (
        <Box>

            <PageHeader
                title="Facebook Statistics"
                subtitle="Operational analytics and monitoring insights across all Facebook monitoring pipelines."
            />

            <Box
                sx={{
                    mt: 0,
                    display: "flex",
                    flexDirection: "column",
                    gap: 3,
                }}
            >
                <FacebookStatisticsFilters
                    filters={filters}
                    onFiltersChange={setFilters}
                />

                <Grid
                    container
                    spacing={2}
                >
                    <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                        <StatisticCard
                            title="Posts Collected"
                            value={statistics?.executive.total_posts_collected ?? "--"}
                        />
                    </Grid>

                    <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                        <StatisticCard
                            title="Configured Keywords / Profiles"
                            value={`${statistics?.executive.configured_keywords ?? "--"} / ${statistics?.executive.configured_profiles ?? "--"}`}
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
                            title="Failed Pipelines"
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
                    subtitle="Keyword and profile scraper collection insights."
                >
                    <Grid
                        container
                        spacing={2}
                    >

                        <Grid
                            size={{
                                xs: 12,
                                lg: 6
                            }}
                        >

                            <ChartCard

                                title="Top Keywords"

                                subtitle="Keywords producing the highest number of posts"

                            >

                                <FacebookKeywordDistribution
                                    data={statistics?.collection.keyword_distribution ?? []}
                                />

                            </ChartCard>

                        </Grid>

                        <Grid
                            size={{
                                xs: 12,
                                lg: 6
                            }}
                        >

                            <ChartCard

                                title="Top Profiles"

                                subtitle="Profiles producing the highest number of posts"

                            >

                                <FacebookProfileDistribution
                                    data={statistics?.collection.profile_distribution ?? []}
                                />

                            </ChartCard>

                        </Grid>

                    </Grid>
                </StatisticsSection>

            </Box>

        </Box>
    );
}
