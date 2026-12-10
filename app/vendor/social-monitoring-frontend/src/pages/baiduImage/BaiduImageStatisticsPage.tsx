import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Box, Grid, Typography } from "@mui/material";

import PageHeader from "../../components/common/PageHeader/PageHeader";
import BaiduImageStatisticsFilters from "../../components/baiduImage/BaiduImageStatisticsFilters";
import BaiduImageTopList from "../../components/baiduImage/BaiduImageTopList";
import StatisticCard from "../../components/statistics/StatisticCard";
import StatisticsSection from "../../components/statistics/StatisticsSection";
import ChartCard from "../../components/statistics/ChartCard";
import CollectionTrendChart from "../../components/statistics/charts/CollectionTrendChart";
import { getBaiduImageStatistics } from "../../services/baiduImage";
import type { BaiduImageStatisticsFilters as Filters } from "../../types/baiduImage";

export default function BaiduImageStatisticsPage() {
    const [filters, setFilters] = useState<Filters>({
        dateRange: "7d",
        pipeline: "all",
        groupBy: "day",
    });

    const { data, isLoading, error, refetch } = useQuery({
        queryKey: ["baidu-image-statistics", filters],
        queryFn: () => getBaiduImageStatistics(filters),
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
                title="Baidu Image Statistics"
                subtitle="Operational analytics and monitoring insights across all Baidu Image monitoring pipelines."
            />

            <Box sx={{ display: "flex", flexDirection: "column", gap: 3 }}>
                <BaiduImageStatisticsFilters
                    filters={filters}
                    onFiltersChange={setFilters}
                    onRefresh={() => refetch()}
                />

                {isLoading && <Typography color="text.secondary">Loading statistics...</Typography>}
                {error && <Typography color="error">Failed to load Baidu Image statistics.</Typography>}

                {data && (
                    <>
                        <Grid container spacing={2}>
                            <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                                <StatisticCard title="Total Images" value={num(ex.total_images)} />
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
                                title="Images collected"
                                subtitle="Number of images collected in each period"
                            >
                                <CollectionTrendChart
                                    data={col.posts_trend ?? []}
                                    groupBy={filters.groupBy}
                                    label="images"
                                />
                            </ChartCard>
                        </StatisticsSection>

                        <StatisticsSection
                            title="Collection Analytics"
                            subtitle="Keyword, source and category collection insights."
                        >
                            <Grid container spacing={2}>
                                <Grid size={{ xs: 12, lg: 4 }}>
                                    <ChartCard title="Top Keywords" subtitle="Keywords producing the most images">
                                        <BaiduImageTopList data={keywords} labelKey="keyword" />
                                    </ChartCard>
                                </Grid>
                                <Grid size={{ xs: 12, lg: 4 }}>
                                    <ChartCard title="Top Sources" subtitle="Sources producing the most images">
                                        <BaiduImageTopList data={sources} labelKey="source" />
                                    </ChartCard>
                                </Grid>
                                <Grid size={{ xs: 12, lg: 4 }}>
                                    <ChartCard title="Top Categories" subtitle="Categories producing the most images">
                                        <BaiduImageTopList data={categories} labelKey="category" />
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
