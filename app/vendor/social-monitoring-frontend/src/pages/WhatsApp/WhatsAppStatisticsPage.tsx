import {
    Box,
    Grid,
} from "@mui/material";

import PageHeader from "../../components/common/PageHeader/PageHeader";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";

import type { WhatsappStatisticsResponse } from "../../types/whatsapp";

import { getWhatsappStatistics } from "../../services/whatsappStatistics";
import StatisticCard from "../../components/statistics/StatisticCard";
import StatisticsSection from "../../components/statistics/StatisticsSection";
import WhatsappStatisticsFilters from "../../components/statistics/WhatsappStatisticsFilters";
import ChartCard from "../../components/statistics/ChartCard";
import CollectionTrendChart from "../../components/statistics/charts/CollectionTrendChart";
import LinkedInTopContributors
    from "../../components/statistics/charts/LinkedInTopContributors";

export default function WhatsAppStatisticsPage() {
    const [filters, setFilters] = useState({
        dateRange: "7d",
        pipeline: "all",
        groupBy: "day",
    });

    const { data: statistics = null } = useQuery<WhatsappStatisticsResponse>({
        queryKey: ["whatsapp-statistics", filters],
        queryFn: () => getWhatsappStatistics(filters),
        retry: 2,
    });


    return (
        <Box>

            <PageHeader
                title="WhatsApp Statistics"
                subtitle="Operational analytics and monitoring insights across the WhatsApp channel monitoring pipeline."
            />

            <Box
                sx={{
                    mt: 0,
                    display: "flex",
                    flexDirection: "column",
                    gap: 3,
                }}
            >
                <WhatsappStatisticsFilters
                    filters={filters}
                    onFiltersChange={setFilters}
                />

                <Grid
                    container
                    spacing={2}
                >
                    <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                        <StatisticCard
                            title="Total Messages"
                            value={statistics?.executive.total_messages ?? "--"}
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
                    subtitle="Channel collection insights."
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

                                title="Top Channels"

                                subtitle="Channels producing the highest number of messages"

                            >

                                <LinkedInTopContributors
                                    data={statistics?.collection.channel_distribution ?? []}
                                />

                            </ChartCard>

                        </Grid>


                    </Grid>
                </StatisticsSection>

            </Box>

        </Box>
    );
}
