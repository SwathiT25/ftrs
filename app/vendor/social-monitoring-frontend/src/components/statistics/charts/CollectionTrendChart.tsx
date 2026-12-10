import { formatDate, formatDateTime, formatDayMonth, formatMonthYear, formatTime } from "../../../utils/dateTime";
import { Box, Typography } from "@mui/material";
import { useTheme } from "@mui/material/styles";
import {
    Area,
    AreaChart,
    CartesianGrid,
    ResponsiveContainer,
    Tooltip,
    XAxis,
    YAxis,
} from "recharts";
import type { TooltipContentProps } from "recharts";
import { useId } from "react";

export interface CollectionTrendPoint {
    period: string;
    posts: number;
}

interface CollectionTrendChartProps {
    data: CollectionTrendPoint[];
    groupBy: string;
    /** Plural noun for what is collected, e.g. "posts", "videos". */
    label?: string;
    height?: number;
}

// The API already returns bucket boundaries as IST wall-clock (see
// backend/services/collection_trend.py), so they are formatted as-is, without
// any further time-zone shift.
function tickLabel(value: string, groupBy: string) {
    switch (groupBy) {
        case "hour":
            return formatTime(value);
        case "month":
            return formatMonthYear(value);
        default:
            return formatDayMonth(value);
    }
}

function fullLabel(value: string, groupBy: string) {
    switch (groupBy) {
        case "hour":
            return formatDateTime(value).slice(0, -3);
        case "week":
            return `Week of ${formatDate(value)}`;
        case "month":
            return formatMonthYear(value);
        default:
            return formatDate(value);
    }
}

function TrendTooltip({
    active,
    payload,
    groupBy,
    label,
}: Partial<TooltipContentProps> & { groupBy: string; label: string }) {
    const theme = useTheme();
    if (!active || !payload?.length) return null;
    const point = payload[0].payload as CollectionTrendPoint;
    return (
        <Box
            sx={{
                px: 1.5,
                py: 1,
                borderRadius: 1,
                border: 1,
                borderColor: "divider",
                bgcolor: "background.paper",
                boxShadow: theme.shadows[3],
            }}
        >
            <Typography variant="caption" color="text.secondary" sx={{ display: "block" }}>
                {fullLabel(point.period, groupBy)}
            </Typography>
            <Typography variant="subtitle2" sx={{ fontWeight: 600 }}>
                {point.posts.toLocaleString()} {label}
            </Typography>
        </Box>
    );
}

const compact = new Intl.NumberFormat([], { notation: "compact", maximumFractionDigits: 1 });

export default function CollectionTrendChart({
    data,
    groupBy,
    label = "posts",
    height = 260,
}: CollectionTrendChartProps) {
    const theme = useTheme();
    const gradientId = useId().replace(/:/g, "");
    const color = theme.palette.primary.main;

    const hasData = data.some((p) => p.posts > 0);

    if (!hasData) {
        return (
            <Box
                sx={{
                    height,
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                }}
            >
                <Typography variant="body2" color="text.secondary">
                    No {label} collected in this period.
                </Typography>
            </Box>
        );
    }

    return (
        <ResponsiveContainer width="100%" height={height}>
            <AreaChart data={data} margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
                <defs>
                    <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
                        <stop offset="0%" stopColor={color} stopOpacity={0.28} />
                        <stop offset="100%" stopColor={color} stopOpacity={0} />
                    </linearGradient>
                </defs>

                <CartesianGrid
                    vertical={false}
                    stroke={theme.palette.divider}
                    strokeDasharray="3 3"
                />

                <XAxis
                    dataKey="period"
                    tickFormatter={(v) => tickLabel(v, groupBy)}
                    tickLine={false}
                    axisLine={false}
                    tick={{ fontSize: 11, fill: theme.palette.text.secondary }}
                    minTickGap={24}
                    tickMargin={8}
                />

                <YAxis
                    allowDecimals={false}
                    tickLine={false}
                    axisLine={false}
                    tick={{ fontSize: 11, fill: theme.palette.text.secondary }}
                    tickFormatter={(v) => compact.format(v)}
                    width={40}
                />

                <Tooltip
                    content={(p) => <TrendTooltip {...p} groupBy={groupBy} label={label} />}
                    cursor={{ stroke: theme.palette.divider }}
                />

                <Area
                    type="monotone"
                    isAnimationActive={false}
                    dataKey="posts"
                    stroke={color}
                    strokeWidth={2}
                    fill={`url(#${gradientId})`}
                    dot={data.length <= 31 ? { r: 2.5, strokeWidth: 0, fill: color } : false}
                    activeDot={{ r: 4 }}
                />
            </AreaChart>
        </ResponsiveContainer>
    );
}
