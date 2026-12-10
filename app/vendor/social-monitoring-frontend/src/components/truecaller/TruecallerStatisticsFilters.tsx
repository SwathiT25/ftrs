import {
    Box,
    Button,
    FormControl,
    InputLabel,
    MenuItem,
    Paper,
    Select,
} from "@mui/material";

import type { TruecallerStatisticsFilters as Filters } from "../../types/truecaller";

interface Props {
    filters: Filters;
    onFiltersChange: (filters: Filters) => void;
    onRefresh?: () => void;
}

export default function TruecallerStatisticsFilters({
    filters,
    onFiltersChange,
    onRefresh,
}: Props) {
    return (
        <Paper
            elevation={0}
            sx={{
                p: 3,
                borderRadius: 3,
                border: (theme) => `1px solid ${theme.palette.divider}`,
                bgcolor: "background.paper",
            }}
        >
            <Box sx={{ display: "flex", gap: 2, flexWrap: "wrap", alignItems: "center" }}>
                <FormControl sx={{ minWidth: { xs: "100%", sm: 160 } }}>
                    <InputLabel>Date Range</InputLabel>
                    <Select
                        value={filters.dateRange}
                        label="Date Range"
                        onChange={(e) => onFiltersChange({ ...filters, dateRange: e.target.value })}
                    >
                        <MenuItem value="24h">Last 24 Hours</MenuItem>
                        <MenuItem value="7d">Last 7 Days</MenuItem>
                        <MenuItem value="30d">Last 30 Days</MenuItem>
                        <MenuItem value="90d">Last 90 Days</MenuItem>
                        <MenuItem value="all">All Time</MenuItem>
                    </Select>
                </FormControl>

                <FormControl sx={{ minWidth: { xs: "100%", sm: 210 } }}>
                    <InputLabel>Pipeline</InputLabel>
                    <Select
                        value={filters.pipeline}
                        label="Pipeline"
                        onChange={(e) => onFiltersChange({ ...filters, pipeline: e.target.value })}
                    >
                        <MenuItem value="all">All Pipelines</MenuItem>
                        <MenuItem value="truecaller_phone_scraper">
                            Truecaller Keyword Scraper
                        </MenuItem>
                    </Select>
                </FormControl>

                <FormControl sx={{ minWidth: { xs: "100%", sm: 160 } }}>
                    <InputLabel>Group By</InputLabel>
                    <Select
                        value={filters.groupBy}
                        label="Group By"
                        onChange={(e) => onFiltersChange({ ...filters, groupBy: e.target.value })}
                    >
                        <MenuItem value="hour">Hour</MenuItem>
                        <MenuItem value="day">Day</MenuItem>
                        <MenuItem value="week">Week</MenuItem>
                        <MenuItem value="month">Month</MenuItem>
                    </Select>
                </FormControl>

                <Box sx={{ flexGrow: 1 }} />

                <Button variant="outlined" onClick={onRefresh} disabled={!onRefresh}>
                    Refresh
                </Button>
            </Box>
        </Paper>
    );
}
