import {
    Box,
    Grid,
} from "@mui/material";

import PageHeader from "../../components/common/PageHeader/PageHeader";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";

import type { LinkedInStatisticsResponse } from "../../types/linkedinStatistics";

import { getSnapchatStatistics } from "../../services/snapchatStatistics";
import StatisticCard from "../../components/statistics/StatisticCard";
import StatisticsSection from "../../components/statistics/StatisticsSection";
import SnapchatStatisticsFilters from "../../components/statistics/SnapchatStatisticsFilters";
import ChartCard from "../../components/statistics/ChartCard";
import CollectionTrendChart from "../../components/statistics/charts/CollectionTrendChart";
import LinkedInTopContributors
    from "../../components/statistics/charts/LinkedInTopContributors";

export default function SnapchatStatisticsPage() {
    const [filters, setFilters] = useState({
        dateRange: "7d",
        pipeline: "all",
        groupBy: "day",
    });

    const { data: statistics = null } = useQuery<LinkedInStatisticsResponse>({
        queryKey: ["snapchat-statistics", filters],
        queryFn: () => getSnapchatStatistics(filters),
        retry: 2,
    });


    return (
        <Box>

            <PageHeader
                title="Snapchat Statistics"
                subtitle="Operational analytics and monitoring insights across the Snapchat monitoring pipeline."
            />

            <Box
                sx={{
                    mt: 0,
                    display: "flex",
                    flexDirection: "column",
                    gap: 3,
                }}
            >
                <SnapchatStatisticsFilters 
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
                            title="Configured Keywords"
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
                    subtitle="Keywords collection insights."
                >
                    <Grid
                        container
                        spacing={2}
                    >

                        <Grid
                            size={{
                                xs:12,
                                lg:12,
                                xl:12,
                            }}
                        >

                            <ChartCard

                                title="Top Keywords"

                                subtitle="Keywords producing the highest number of posts"

                            >

                                <LinkedInTopContributors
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