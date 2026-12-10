import { Box, Grid } from "@mui/material";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";

import PageHeader from "../../components/common/PageHeader/PageHeader";
import type { WechatStatisticsResponse } from "../../types/wechat";
import { getWechatStatistics } from "../../services/wechat";
import StatisticCard from "../../components/statistics/StatisticCard";
import StatisticsSection from "../../components/statistics/StatisticsSection";
import DiscordStatisticsFilters from "../../components/discord/DiscordStatisticsFilters";
import ChartCard from "../../components/statistics/ChartCard";
import CollectionTrendChart from "../../components/statistics/charts/CollectionTrendChart";
import RankedBarList from "../../components/statistics/charts/RankedBarList";

export default function WechatStatisticsPage() {
    const [filters, setFilters] = useState({
        dateRange: "7d",
        pipeline: "all",
        groupBy: "day",
    });

    const { data: statistics = null } = useQuery<WechatStatisticsResponse>({
        queryKey: ["wechat-statistics", filters],
        queryFn: () => getWechatStatistics(filters),
        retry: 2,
    });

    return (
        <Box>
            <PageHeader
                title="WeChat Statistics"
                subtitle="Operational analytics and monitoring insights across WeChat monitoring pipelines."
            />

            <Box sx={{ mt: 0, display: "flex", flexDirection: "column", gap: 3 }}>
                <DiscordStatisticsFilters filters={filters} onFiltersChange={setFilters} />

                <Grid container spacing={2}>
                    <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                        <StatisticCard
                            title="Articles Collected"
                            value={statistics?.executive.total_posts_collected ?? "--"}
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
                    subtitle="Articles collected over the selected period."
                >
                    <ChartCard
                        title="Articles collected"
                        subtitle="Number of WeChat articles collected in each period"
                    >
                        <CollectionTrendChart
                            data={statistics?.collection.posts_trend ?? []}
                            groupBy={filters.groupBy}
                            label="articles"
                        />
                    </ChartCard>
                </StatisticsSection>

                <StatisticsSection
                    title="Collection Analytics"
                    subtitle="Keyword and official account collection insights."
                >
                    <Grid container spacing={2}>
                        <Grid size={{ xs: 12, md: 6 }}>
                            <ChartCard
                                title="Top Keywords"
                                subtitle="Keywords matching the most WeChat articles"
                            >
                                <RankedBarList
                                    items={(statistics?.collection.keyword_distribution ?? []).map((d) => ({
                                        label: d.keyword,
                                        value: d.posts,
                                    }))}
                                    unit="articles"
                                />
                            </ChartCard>
                        </Grid>

                        <Grid size={{ xs: 12, md: 6 }}>
                            <ChartCard
                                title="Top Accounts"
                                subtitle="WeChat accounts publishing the most matched articles"
                            >
                                <RankedBarList
                                    items={(statistics?.collection.account_distribution ?? []).map((d) => ({
                                        label: d.account,
                                        value: d.posts,
                                    }))}
                                    unit="articles"
                                />
                            </ChartCard>
                        </Grid>
                    </Grid>
                </StatisticsSection>
            </Box>
        </Box>
    );
}
