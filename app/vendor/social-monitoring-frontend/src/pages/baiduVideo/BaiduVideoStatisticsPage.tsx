import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Box, Grid, Typography } from "@mui/material";

import PageHeader from "../../components/common/PageHeader/PageHeader";
import BaiduVideoStatisticsFilters from "../../components/baiduVideo/BaiduVideoStatisticsFilters";
import BaiduVideoTopList from "../../components/baiduVideo/BaiduVideoTopList";
import StatisticCard from "../../components/statistics/StatisticCard";
import StatisticsSection from "../../components/statistics/StatisticsSection";
import ChartCard from "../../components/statistics/ChartCard";
import CollectionTrendChart from "../../components/statistics/charts/CollectionTrendChart";
import { getBaiduVideoStatistics } from "../../services/baiduVideo";
import type { BaiduVideoStatisticsFilters as Filters } from "../../types/baiduVideo";

export default function BaiduVideoStatisticsPage() {
    const [filters, setFilters] = useState<Filters>({
        dateRange: "7d",
        pipeline: "all",
        groupBy: "day",
    });

    const { data, isLoading, error, refetch } = useQuery({
        queryKey: ["baidu-video-statistics", filters],
        queryFn: () => getBaiduVideoStatistics({ ...filters }),
    });

    const ex: any = data?.executive ?? {};
    const col: any = data?.collection ?? {};

    const keywords = col.keyword_distribution ?? col.top_keywords ?? [];
    const sources = col.source_distribution ?? col.top_sources ?? [];
    const categories = col.category_distribution ?? col.top_categories ?? [];

    const num = (v: unknown) => Number(v ?? 0);

    return (
        <Box>
            <PageHeader
                title="Baidu Video Statistics"
                subtitle="Operational analytics and monitoring insights across all Baidu Video monitoring pipelines."
            />

            <Box sx={{ display: "flex", flexDirection: "column", gap: 3 }}>
                <BaiduVideoStatisticsFilters
                    filters={filters}
                    onFiltersChange={setFilters}
                    onRefresh={() => refetch()}
                />

                {isLoading && <Typography color="text.secondary">Loading statistics...</Typography>}
                {error && <Typography color="error">Failed to load Baidu Video statistics.</Typography>}

                {data && (
                    <>
                        <Grid container spacing={2}>
                            <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                                <StatisticCard title="Total Videos" value={num(ex.total_videos)} />
                            </Grid>
                            <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                                <StatisticCard title="Configured Keywords" value={num(ex.configured_keywords)} />
                            </Grid>
                            <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                                <StatisticCard
                                    title="Healthy Pipelines"
                                    value={`${ex.healthy_pipelines ?? 0} / ${ex.configured_pipelines ?? ex.healthy_pipelines ?? 0}`}
                                />
                            </Grid>
                            <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                                <StatisticCard title="Failed Pipelines" value={num(ex.failed_pipelines)} />
                            </Grid>
                        </Grid>

                        <StatisticsSection
                            title="Collection Trend"
                            subtitle="Data collected over the selected period."
                        >
                            <ChartCard
                                title="Videos collected"
                                subtitle="Number of videos collected in each period"
                            >
                                <CollectionTrendChart
                                    data={col.posts_trend ?? []}
                                    groupBy={filters.groupBy}
                                    label="videos"
                                />
                            </ChartCard>
                        </StatisticsSection>

                        <StatisticsSection
                            title="Collection Analytics"
                            subtitle="Keyword, source and category collection insights."
                        >
                            <Grid container spacing={2}>
                                <Grid size={{ xs: 12, lg: 4 }}>
                                    <ChartCard title="Top Keywords" subtitle="Keywords producing the most videos">
                                        <BaiduVideoTopList data={keywords} labelKey="keyword" />
                                    </ChartCard>
                                </Grid>
                                <Grid size={{ xs: 12, lg: 4 }}>
                                    <ChartCard title="Top Sources" subtitle="Sources producing the most videos">
                                        <BaiduVideoTopList data={sources} labelKey="source" />
                                    </ChartCard>
                                </Grid>
                                <Grid size={{ xs: 12, lg: 4 }}>
                                    <ChartCard title="Top Categories" subtitle="Categories producing the most videos">
                                        <BaiduVideoTopList data={categories} labelKey="category" />
                                    </ChartCard>
                                </Grid>
                            </Grid>
                        </StatisticsSection>
                    </>
                )}
            </Box>
        </Box>
    );
}
