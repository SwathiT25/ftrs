import { Box, Grid } from "@mui/material";
import { useEffect, useState } from "react";

import PageHeader from "../../components/common/PageHeader/PageHeader";
import type { TelegramStatisticsResponse } from "../../types/telegramStatistics";
import { getTelegramStatistics } from "../../services/telegramStatistics";

import StatisticCard from "../../components/statistics/StatisticCard";
import StatisticsSection from "../../components/statistics/StatisticsSection";
import TelegramStatisticsFilters from "../../components/statistics/TelegramStatisticsFilters";
import ChartCard from "../../components/statistics/ChartCard";
import CollectionTrendChart from "../../components/statistics/charts/CollectionTrendChart";
import LinkedInTopContributors from "../../components/statistics/charts/LinkedInTopContributors";

export default function TelegramStatisticsPage() {
    const [statistics, setStatistics] = useState<TelegramStatisticsResponse | null>(null);
    const [filters, setFilters] = useState({
        dateRange: "7d",
        pipeline: "all",
        groupBy: "day",
    });

    useEffect(() => {
        async function loadStatistics() {
            try {
                const data = await getTelegramStatistics(filters);
                setStatistics(data);
            } catch (err) {
                console.error("Failed to load Telegram statistics", err);
            }
        }
        loadStatistics();
    }, [filters]);

    return (
        <Box>
            <PageHeader
                title="Telegram Statistics"
                subtitle="Operational analytics and monitoring insights for Telegram channels."
            />

            <Box
                sx={{
                    mt: 0,
                    display: "flex",
                    flexDirection: "column",
                    gap: 3,
                }}
            >
                <TelegramStatisticsFilters
                    filters={filters}
                    onFiltersChange={setFilters}
                />

                <Grid container spacing={2}>
                    <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                        <StatisticCard
                            title="Total Posts (all time)"
                            value={statistics?.executive.total_posts ?? "--"}
                        />
                    </Grid>

                    <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                        <StatisticCard
                            title="Active Channels"
                            value={statistics?.executive.total_channels ?? "--"}
                        />
                    </Grid>

                    <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                        <StatisticCard
                            title="Configured Channels"
                            value={statistics?.executive.configured_channels ?? "--"}
                        />
                    </Grid>

                    <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                        <StatisticCard
                            title="Healthy Pipelines"
                            value={`${statistics?.executive.healthy_pipelines ?? "--"} / ${statistics?.executive.configured_pipelines ?? 1}`}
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
                    subtitle="Top channel and keyword message distributions."
                >
                    <Grid container spacing={2}>
                        <Grid size={{ xs: 12, lg: 6 }}>
                            <ChartCard
                                title="Top Telegram Channels"
                                subtitle="Channels producing the highest message volume"
                            >
                                <LinkedInTopContributors
                                    data={statistics?.collection.channel_distribution ?? []}
                                />
                            </ChartCard>
                        </Grid>

                        <Grid size={{ xs: 12, lg: 6 }}>
                            <ChartCard
                                title="Language Distribution"
                                subtitle="Messages broken down by detected language"
                            >
                                <LinkedInTopContributors
                                    data={statistics?.collection.language_distribution ?? []}
                                />
                            </ChartCard>
                        </Grid>
                    </Grid>
                </StatisticsSection>
            </Box>
        </Box>
    );
}
