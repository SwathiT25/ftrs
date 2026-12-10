import {
    Box,
    Grid,
} from "@mui/material";

import PageHeader from "../../components/common/PageHeader/PageHeader";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";

import type { TruthSocialStatisticsResponse } from "../../types/truthsocialStatistics";

import { getTruthSocialStatistics } from "../../services/truthsocialStatistics";
import StatisticCard from "../../components/statistics/StatisticCard";
import StatisticsSection from "../../components/statistics/StatisticsSection";
import TruthSocialStatisticsFilters from "../../components/statistics/TruthSocialStatisticsFilters";
import ChartCard from "../../components/statistics/ChartCard";
import CollectionTrendChart from "../../components/statistics/charts/CollectionTrendChart";
import TruthSocialTopContributors from "../../components/statistics/charts/TruthSocialTopContributors";


export default function TruthSocialStatisticsPage() {
    const [filters, setFilters] = useState({
        dateRange: "7d",
        pipeline: "all",
        groupBy: "day",
    });

    const { data: statistics = null } = useQuery<TruthSocialStatisticsResponse>({
        queryKey: ["truth-social-statistics", filters],
        queryFn: () => getTruthSocialStatistics(filters),
        retry: 2,
    });


    return (
        <Box>

            <PageHeader
                title="Truth Social Statistics"
                subtitle="Operational analytics and monitoring insights across all Truth Social monitoring pipelines."
            />

            <Box
                sx={{
                    mt: 0,
                    display: "flex",
                    flexDirection: "column",
                    gap: 3,
                }}
            >
                <TruthSocialStatisticsFilters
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
                            title="Configured Topics"
                            value={statistics?.executive.configured_keywords ?? "--"}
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
                    subtitle="Topic and author collection insights."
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

                                title="Top Topics"

                                subtitle="Topics producing the highest number of posts"

                            >

                                <TruthSocialTopContributors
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

                                title="Top Authors"

                                subtitle="Accounts producing the highest number of posts."

                            >

                                <TruthSocialTopContributors
                                    data={statistics?.collection.author_distribution ?? []}
                                />

                            </ChartCard>

                        </Grid>

                    </Grid>
                </StatisticsSection>

            </Box>

        </Box>
    );
}
