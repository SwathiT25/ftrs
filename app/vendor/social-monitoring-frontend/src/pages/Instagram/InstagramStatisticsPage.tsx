import {
    Box,
    Grid,
} from "@mui/material";

import PageHeader from "../../components/common/PageHeader/PageHeader";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";

import type { InstagramStatisticsResponse } from "../../types/instagramStatistics";

import { getInstagramStatistics } from "../../services/instagramStatistics";
import StatisticCard from "../../components/statistics/StatisticCard";
import StatisticsSection from "../../components/statistics/StatisticsSection";
import InstagramStatisticsFilters from "../../components/statistics/InstagramStatisticsFilters";
import ChartCard from "../../components/statistics/ChartCard";
import CollectionTrendChart from "../../components/statistics/charts/CollectionTrendChart";
import InstagramItemTypeBreakdown from "../../components/statistics/charts/InstagramItemTypeBreakdown";


export default function InstagramStatisticsPage() {
    const [filters, setFilters] = useState({
        dateRange: "7d",
        pipeline: "all",
        groupBy: "day",
    });

    const { data: statistics = null } = useQuery<InstagramStatisticsResponse>({
        queryKey: ["instagram-statistics", filters],
        queryFn: () => getInstagramStatistics(filters),
        retry: 2,
    });


    return (
        <Box>

            <PageHeader
                title="Instagram Statistics"
                subtitle="Operational analytics and monitoring insights across all Instagram monitoring pipelines."
            />

            <Box
                sx={{
                    mt: 0,
                    display: "flex",
                    flexDirection: "column",
                    gap: 3,
                }}
            >
                <InstagramStatisticsFilters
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
                            title="Configured Hashtags / Profiles"
                            value={`${statistics?.executive.configured_hashtags ?? "--"} / ${statistics?.executive.configured_profiles ?? "--"}`}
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
                    subtitle="Hashtag and profile scraper collection insights."
                >
                    <Grid
                        container
                        spacing={2}
                    >

                        <Grid
                            size={{
                                xs: 12,
                                lg: 12,
                            }}
                        >

                            <ChartCard

                                title="Hashtag vs Profile Collection"

                                subtitle="Posts, comments, and replies collected by scraper type"

                            >

                                <InstagramItemTypeBreakdown
                                    data={statistics?.collection.item_type_breakdown ?? []}
                                />

                            </ChartCard>

                        </Grid>

                    </Grid>
                </StatisticsSection>

            </Box>

        </Box>
    );
}
