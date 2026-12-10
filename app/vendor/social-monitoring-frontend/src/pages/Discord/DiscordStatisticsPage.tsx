import {
    Box,
    Grid,
} from "@mui/material";

import PageHeader from "../../components/common/PageHeader/PageHeader";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";

import type { DiscordStatisticsResponse } from "../../types/discord";

import { getDiscordStatistics } from "../../services/discord";
import StatisticCard from "../../components/statistics/StatisticCard";
import StatisticsSection from "../../components/statistics/StatisticsSection";
import DiscordStatisticsFilters from "../../components/discord/DiscordStatisticsFilters";
import ChartCard from "../../components/statistics/ChartCard";
import CollectionTrendChart from "../../components/statistics/charts/CollectionTrendChart";
import RankedBarList from "../../components/statistics/charts/RankedBarList";

export default function DiscordStatisticsPage() {
    const [filters, setFilters] = useState({
        dateRange: "7d",
        pipeline: "all",
        groupBy: "day",
    });

    const { data: statistics = null } = useQuery<DiscordStatisticsResponse>({
        queryKey: ["discord-statistics", filters],
        queryFn: () => getDiscordStatistics(filters),
        retry: 2,
    });


    return (
        <Box>

            <PageHeader
                title="Discord Statistics"
                subtitle="Operational analytics and monitoring insights across all Discord monitoring pipelines."
            />

            <Box
                sx={{
                    mt: 0,
                    display: "flex",
                    flexDirection: "column",
                    gap: 3,
                }}
            >
                <DiscordStatisticsFilters
                    filters={filters}
                    onFiltersChange={setFilters}
                />

                <Grid
                    container
                    spacing={2}
                >
                    <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                        <StatisticCard
                            title="Messages Collected"
                            value={statistics?.executive.total_messages ?? "--"}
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
                        title="Messages collected"
                        subtitle="Number of messages collected in each period"
                    >
                        <CollectionTrendChart
                            data={statistics?.collection.posts_trend ?? []}
                            groupBy={filters.groupBy}
                            label="messages"
                        />
                    </ChartCard>
                </StatisticsSection>

                <StatisticsSection
                    title="Collection Analytics"
                    subtitle="Keyword scraper collection insights."
                >
                    <Grid
                        container
                        spacing={2}
                    >
                        <Grid size={{ xs: 12, md: 6 }}>
                            <ChartCard
                                title="Top Keywords"
                                subtitle="Keywords matching the most messages"
                            >
                                <RankedBarList
                                    items={(statistics?.collection.keyword_distribution ?? []).map((d) => ({
                                        label: d.keyword,
                                        value: d.messages,
                                    }))}
                                    unit="messages"
                                />
                            </ChartCard>
                        </Grid>
                        <Grid size={{ xs: 12, md: 6 }}>
                            <ChartCard
                                title="Top Servers"
                                subtitle="Servers producing the most messages"
                            >
                                <RankedBarList
                                    items={(statistics?.collection.server_distribution ?? []).map((d) => ({
                                        label: d.server,
                                        value: d.messages,
                                    }))}
                                    unit="messages"
                                />
                            </ChartCard>
                        </Grid>
                        <Grid size={{ xs: 12, md: 6 }}>
                            <ChartCard
                                title="Top Channels"
                                subtitle="Channels producing the most messages"
                            >
                                <RankedBarList
                                    items={(statistics?.collection.channel_distribution ?? []).map((d) => ({
                                        label: d.channel,
                                        value: d.messages,
                                    }))}
                                    unit="messages"
                                />
                            </ChartCard>
                        </Grid>
                        <Grid size={{ xs: 12, md: 6 }}>
                            <ChartCard
                                title="Keyword Groups"
                                subtitle="Keyword groups matching the most messages"
                            >
                                <RankedBarList
                                    items={(statistics?.collection.category_distribution ?? []).map((d) => ({
                                        label: d.category,
                                        value: d.messages,
                                    }))}
                                    unit="messages"
                                />
                            </ChartCard>
                        </Grid>
                    </Grid>
                </StatisticsSection>

            </Box>

        </Box>
    );
}
