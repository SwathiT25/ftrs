import { useEffect, useState } from "react";

import { Box, Grid } from "@mui/material";

import PageHeader from "../../components/common/PageHeader/PageHeader";
import StatisticCard from "../../components/statistics/StatisticCard";
import StatisticsSection from "../../components/statistics/StatisticsSection";
import ChartCard from "../../components/statistics/ChartCard";
import PipelineRunsChart from "../../components/statistics/charts/PipelineRunsChart";
import PipelineHealthChart from "../../components/statistics/charts/PipelineHealthChart";

import TruecallerStatisticsFilters from "../../components/truecaller/TruecallerStatisticsFilters";
import TruecallerTopList from "../../components/truecaller/TruecallerTopList";

import { getTruecallerStatistics } from "../../services/truecaller";
import type {
    TruecallerStatisticsFilters as Filters,
    TruecallerStatisticsResponse,
} from "../../types/truecaller";

export default function TruecallerStatisticsPage() {
    const [statistics, setStatistics] = useState<TruecallerStatisticsResponse | null>(null);
    const [refreshTick, setRefreshTick] = useState(0);

    const [filters, setFilters] = useState<Filters>({
        dateRange: "7d",
        pipeline: "all",
        groupBy: "day",
    });

    useEffect(() => {
        let cancelled = false;

        getTruecallerStatistics(filters)
            .then((data) => {
                if (!cancelled) setStatistics(data);
            })
            .catch((err) => console.error("Truecaller statistics failed", err));

        return () => {
            cancelled = true;
        };
    }, [filters, refreshTick]);

    const exec = statistics?.executive;

    return (
        <Box>
            <PageHeader
                title="Truecaller Statistics"
                subtitle="Operational analytics and monitoring insights across all Truecaller monitoring pipelines."
            />

            <Box sx={{ mt: 4, display: "flex", flexDirection: "column", gap: 4 }}>
                <TruecallerStatisticsFilters
                    filters={filters}
                    onFiltersChange={setFilters}
                    onRefresh={() => setRefreshTick((t) => t + 1)}
                />

                <Grid container spacing={3}>
                    <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                        <StatisticCard title="Numbers Collected" value={exec?.total_numbers ?? "--"} />
                    </Grid>
                    <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                        <StatisticCard
                            title="Configured Phone Numbers"
                            value={exec?.configured_numbers ?? "--"}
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
                    title="Pipeline Activity"
                    subtitle="Pipeline execution trends and throughput."
                >
                    <Grid container spacing={3}>
                        <Grid size={{ xs: 12, lg: 8 }}>
                            <ChartCard title="Pipeline Runs" subtitle="Execution trend">
                                <PipelineRunsChart
                                    data={statistics?.pipeline.runs ?? []}
                                    groupBy={filters.groupBy}
                                />
                            </ChartCard>
                        </Grid>

                        <Grid size={{ xs: 12, lg: 4 }}>
                            <ChartCard
                                title="Current Pipeline Status"
                                subtitle="Current status of all monitoring pipelines"
                            >
                                <PipelineHealthChart data={statistics?.pipeline.health ?? []} />
                            </ChartCard>
                        </Grid>
                    </Grid>
                </StatisticsSection>

                <StatisticsSection
                    title="Collection Analytics"
                    subtitle="Country, carrier, line type and category collection insights."
                >
                    <Grid container spacing={4}>
                        <Grid size={{ xs: 12, lg: 12, xl: 6 }}>
                            <ChartCard
                                title="🌍 Top Countries"
                                subtitle="Countries with the most collected numbers"
                            >
                                <TruecallerTopList
                                    data={statistics?.collection.country_distribution ?? []}
                                    labelKey="country"
                                />
                            </ChartCard>
                        </Grid>

                        <Grid size={{ xs: 12, lg: 12, xl: 6 }}>
                            <ChartCard
                                title="📶 Top Carriers"
                                subtitle="Original carriers (libphonenumber metadata) with the most numbers"
                            >
                                <TruecallerTopList
                                    data={statistics?.collection.carrier_distribution ?? []}
                                    labelKey="carrier"
                                />
                            </ChartCard>
                        </Grid>

                        <Grid size={{ xs: 12, lg: 12, xl: 6 }}>
                            <ChartCard
                                title="📱 Line Types"
                                subtitle="Mobile, fixed line, VoIP and other number types"
                            >
                                <TruecallerTopList
                                    data={statistics?.collection.line_type_distribution ?? []}
                                    labelKey="line_type"
                                />
                            </ChartCard>
                        </Grid>

                        <Grid size={{ xs: 12, lg: 12, xl: 6 }}>
                            <ChartCard
                                title="📂 Top Categories"
                                subtitle="Phone-number categories with the most numbers"
                            >
                                <TruecallerTopList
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
