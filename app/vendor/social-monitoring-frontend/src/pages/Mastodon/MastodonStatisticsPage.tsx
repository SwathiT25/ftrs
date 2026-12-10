import {
    Box,
    Grid,
} from "@mui/material";

import PageHeader from "../../components/common/PageHeader/PageHeader";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";

import type { MastodonStatisticsResponse } from "../../types/mastodonStatistics";

import { getMastodonStatistics } from "../../services/mastodonStatistics";
import StatisticCard from "../../components/statistics/StatisticCard";
import StatisticsSection from "../../components/statistics/StatisticsSection";
import MastodonStatisticsFilters from "../../components/statistics/MastodonStatisticsFilters";
import ChartCard from "../../components/statistics/ChartCard";
import CollectionTrendChart from "../../components/statistics/charts/CollectionTrendChart";
import MastodonHashtagDistribution from "../../components/statistics/charts/MastodonHashtagDistribution";


export default function MastodonStatisticsPage() {
    const [filters, setFilters] = useState({
        dateRange: "7d",
        pipeline: "all",
        groupBy: "day",
    });

    const { data: statistics = null } = useQuery<MastodonStatisticsResponse>({
        queryKey: ["mastodon-statistics", filters],
        queryFn: () => getMastodonStatistics(filters),
        retry: 2,
    });


    return (
        <Box>

            <PageHeader
                title="Mastodon Statistics"
                subtitle="Operational analytics and monitoring insights across all Mastodon monitoring pipelines."
            />

            <Box
                sx={{
                    mt: 0,
                    display: "flex",
                    flexDirection: "column",
                    gap: 3,
                }}
            >
                <MastodonStatisticsFilters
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
                            title="Configured Hashtags"
                            value={statistics?.executive.configured_hashtags ?? "--"}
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
                    subtitle="Hashtag collector collection insights."
                >
                    <Grid
                        container
                        spacing={2}
                    >

                        <Grid
                            size={{
                                xs: 12,
                            }}
                        >

                            <ChartCard

                                title="Top Hashtags"

                                subtitle="Hashtags producing the highest number of posts"

                            >

                                <MastodonHashtagDistribution
                                    data={statistics?.collection.hashtag_distribution ?? []}
                                />

                            </ChartCard>

                        </Grid>

                    </Grid>
                </StatisticsSection>

            </Box>

        </Box>
    );
}
