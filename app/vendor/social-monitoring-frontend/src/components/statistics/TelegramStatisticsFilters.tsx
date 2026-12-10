import {
    Box,
    FormControl,
    InputLabel,
    MenuItem,
    Paper,
    Select,
} from "@mui/material";

interface StatisticsFiltersProps {
    filters: {
        dateRange: string;
        pipeline: string;
        groupBy: string;
    };
    onFiltersChange: (
        filters: {
            dateRange: string;
            pipeline: string;
            groupBy: string;
        }
    ) => void;
}

// Telegram only runs one pipeline (channel-based scraping -- no keyword
// or source monitoring, unlike LinkedIn), so this dropdown only offers
// "All Pipelines" and "Channel Monitor" instead of reusing LinkedIn's
// filter options.
export default function TelegramStatisticsFilters({
    filters,
    onFiltersChange,
}: StatisticsFiltersProps) {
    return (
        <Paper
            elevation={0}
            sx={{
                p: 1.5,
                borderRadius: 1.25,
                border: (theme) => `1px solid ${theme.palette.divider}`,
                bgcolor: "background.paper",
            }}
        >
            <Box
                sx={{
                    display: "flex",
                    gap: 2,
                    flexWrap: "wrap",
                    alignItems: "center",
                }}
            >
                <FormControl sx={{ minWidth: 150 }}>
                    <InputLabel>Date Range</InputLabel>

                    <Select
                        value={filters.dateRange}
                        label="Date Range"
                        onChange={(event) =>
                            onFiltersChange({
                                ...filters,
                                dateRange: event.target.value,
                            })
                        }
                    >
                        <MenuItem value="24h">Last 24 Hours</MenuItem>
                        <MenuItem value="7d">Last 7 Days</MenuItem>
                        <MenuItem value="30d">Last 30 Days</MenuItem>
                        <MenuItem value="90d">Last 90 Days</MenuItem>
                        <MenuItem value="all">All Time</MenuItem>
                    </Select>
                </FormControl>

                <FormControl sx={{ minWidth: 150 }}>
                    <InputLabel>Group By</InputLabel>

                    <Select
                        value={filters.groupBy}
                        label="Group By"
                        onChange={(event) =>
                            onFiltersChange({
                                ...filters,
                                groupBy: event.target.value,
                            })
                        }
                    >
                        <MenuItem value="hour">Hour</MenuItem>
                        <MenuItem value="day">Day</MenuItem>
                        <MenuItem value="week">Week</MenuItem>
                        <MenuItem value="month">Month</MenuItem>
                    </Select>
                </FormControl>

                <Box sx={{ flexGrow: 1 }} />
            </Box>
        </Paper>
    );
}
