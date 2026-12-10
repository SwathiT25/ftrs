import { useEffect, useState } from "react";

import { Box, Grid } from "@mui/material";

import PageHeader from "../../components/common/PageHeader/PageHeader";
import StatisticCard from "../../components/statistics/StatisticCard";
import StatisticsSection from "../../components/statistics/StatisticsSection";
import ChartCard from "../../components/statistics/ChartCard";
import CollectionTrendChart from "../../components/statistics/charts/CollectionTrendChart";

import RocketChatStatisticsFilters from "../../components/rocketChat/RocketChatStatisticsFilters";
import RocketChatTopList from "../../components/rocketChat/RocketChatTopList";

import { getRocketChatStatistics } from "../../services/rocketChat";
import type {
    RocketChatStatisticsFilters as Filters,
    RocketChatStatisticsResponse,
} from "../../types/rocketChat";

export default function RocketChatStatisticsPage() {
    const [statistics, setStatistics] = useState<RocketChatStatisticsResponse | null>(null);
    const [refreshTick, setRefreshTick] = useState(0);

    const [filters, setFilters] = useState<Filters>({
        dateRange: "7d",
        pipeline: "all",
        groupBy: "day",
    });

    useEffect(() => {
        let cancelled = false;

        getRocketChatStatistics(filters)
            .then((data) => {
                if (!cancelled) setStatistics(data);
            })
            .catch((err) => console.error("Rocket.Chat statistics failed", err));

        return () => {
            cancelled = true;
        };
    }, [filters, refreshTick]);

    const exec = statistics?.executive;

    return (
        <Box>
            <PageHeader
                title="Rocket.Chat Statistics"
                subtitle="Operational analytics and monitoring insights across all Rocket.Chat monitoring pipelines."
            />

            <Box sx={{ mt: 4, display: "flex", flexDirection: "column", gap: 4 }}>
                <RocketChatStatisticsFilters
                    filters={filters}
                    onFiltersChange={setFilters}
                    onRefresh={() => setRefreshTick((t) => t + 1)}
                />

                <Grid container spacing={3}>
                    <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                        <StatisticCard title="Total Messages" value={exec?.total_messages ?? "--"} />
                    </Grid>
                    <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                        <StatisticCard
                            title="Configured Channels"
                            value={exec?.configured_channels ?? "--"}
                        />
                    </Grid>
                    <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                        <StatisticCard
                            title="Healthy Pipelines"
                            value={`${exec?.healthy_pipelines ?? "--"} / ${exec?.configured_pipelines ?? "--"}`}
                        />
                    </Grid>
                    <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                        <StatisticCard
                            title="Failed pipelines"
                            value={exec?.failed_pipelines ?? "--"}
                        />
                    </Grid>
                </Grid>

                <StatisticsSection
                    title="Collection Activity"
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
                    subtitle="Channel, sender and message-type collection insights."
                >
                    <Grid container spacing={4}>
                        <Grid size={{ xs: 12, lg: 12, xl: 6 }}>
                            <ChartCard
                                title="Top Channels"
                                subtitle="Channels producing the highest number of messages"
                            >
                                <RocketChatTopList
                                    data={statistics?.collection.channel_distribution ?? []}
                                    labelKey="channel"
                                />
                            </ChartCard>
                        </Grid>

                        <Grid size={{ xs: 12, lg: 12, xl: 6 }}>
                            <ChartCard
                                title="Top Senders"
                                subtitle="People posting the highest number of messages"
                            >
                                <RocketChatTopList
                                    data={statistics?.collection.sender_distribution ?? []}
                                    labelKey="sender"
                                />
                            </ChartCard>
                        </Grid>

                        <Grid size={{ xs: 12 }}>
                            <ChartCard
                                title="Message Types"
                                subtitle="Breakdown of collected messages by type"
                            >
                                <RocketChatTopList
                                    data={statistics?.collection.type_distribution ?? []}
                                    labelKey="type"
                                />
                            </ChartCard>
                        </Grid>
                    </Grid>
                </StatisticsSection>
            </Box>
        </Box>
    );
}
