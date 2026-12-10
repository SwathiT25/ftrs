import { useEffect, useState } from "react";

import { Box, Grid } from "@mui/material";

import PageHeader from "../../components/common/PageHeader/PageHeader";
import StatisticCard from "../../components/statistics/StatisticCard";
import StatisticsSection from "../../components/statistics/StatisticsSection";
import ChartCard from "../../components/statistics/ChartCard";
import CollectionTrendChart from "../../components/statistics/charts/CollectionTrendChart";

import BaiduTiebaStatisticsFilters from "../../components/baiduTieba/BaiduTiebaStatisticsFilters";
import BaiduTiebaTopList from "../../components/baiduTieba/BaiduTiebaTopList";

import { getBaiduTiebaStatistics } from "../../services/baiduTieba";
import type {
    BaiduTiebaStatisticsFilters as Filters,
    BaiduTiebaStatisticsResponse,
} from "../../types/baiduTieba";

export default function BaiduTiebaStatisticsPage() {
    const [statistics, setStatistics] = useState<BaiduTiebaStatisticsResponse | null>(null);
    const [refreshTick, setRefreshTick] = useState(0);

    const [filters, setFilters] = useState<Filters>({
        dateRange: "7d",
        pipeline: "all",
        groupBy: "day",
    });

    useEffect(() => {
        let cancelled = false;

        getBaiduTiebaStatistics(filters)
            .then((data) => {
                if (!cancelled) setStatistics(data);
            })
            .catch((err) => console.error("Baidu Tieba statistics failed", err));

        return () => {
            cancelled = true;
        };
    }, [filters, refreshTick]);

    const exec = statistics?.executive;

    return (
        <Box>
            <PageHeader
                title="Baidu Tieba Statistics"
                subtitle="Operational analytics and monitoring insights across all Baidu Tieba monitoring pipelines."
            />

            <Box sx={{ mt: 0, display: "flex", flexDirection: "column", gap: 4 }}>
                <BaiduTiebaStatisticsFilters
                    filters={filters}
                    onFiltersChange={setFilters}
                    onRefresh={() => setRefreshTick((t) => t + 1)}
                />

                <Grid container spacing={2}>
                    <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                        <StatisticCard title="Total Posts (all time)" value={exec?.total_posts ?? "--"} />
                    </Grid>
                    <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                        <StatisticCard
                            title="Configured Keywords"
                            value={exec?.configured_keywords ?? "--"}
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
                    subtitle="Keyword, forum and category collection insights."
                >
                    <Grid container spacing={2}>
                        <Grid size={{ xs: 12, lg: 6 }}>
                            <ChartCard
                                title="Top Keywords"
                                subtitle="Keywords producing the highest number of posts"
                            >
                                <BaiduTiebaTopList
                                    data={statistics?.collection.keyword_distribution ?? []}
                                    labelKey="keyword"
                                />
                            </ChartCard>
                        </Grid>

                        <Grid size={{ xs: 12, lg: 6 }}>
                            <ChartCard
                                title="Top Forums"
                                subtitle="Tieba forums (bars) producing the highest number of posts"
                            >
                                <BaiduTiebaTopList
                                    data={statistics?.collection.forum_distribution ?? []}
                                    labelKey="forum"
                                />
                            </ChartCard>
                        </Grid>

                        <Grid size={{ xs: 12 }}>
                            <ChartCard
                                title="Top Categories"
                                subtitle="Keyword categories producing the highest number of posts"
                            >
                                <BaiduTiebaTopList
                                    data={statistics?.collection.category_distribution ?? []}
                                    labelKey="category"
                                />
                            </ChartCard>
                        </Grid>
                    </Grid>
                </StatisticsSection>
            </Box>
        </Box>
    );
}
