import { useTheme } from "@mui/material/styles";
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

export interface PipelineRunsPoint {
    run_date: string;
    runs: number;
    items_processed?: number;
    rows_collected?: number;
    rows_inserted?: number;
}

interface Props {
    data: PipelineRunsPoint[];
    groupBy?: string;
    height?: number;
}

/** Pipeline executions (and rows inserted) per period. */
export default function PipelineRunsChart({ data, height = 280 }: Props) {
    const theme = useTheme();
    return (
        <ResponsiveContainer width="100%" height={height}>
            <BarChart data={data} margin={{ top: 8, right: 16, left: 0, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke={theme.palette.divider} />
                <XAxis dataKey="run_date" tick={{ fontSize: 12 }} />
                <YAxis allowDecimals={false} tick={{ fontSize: 12 }} />
                <Tooltip />
                <Legend />
                <Bar dataKey="runs" name="Runs" fill={theme.palette.primary.main} />
                <Bar dataKey="rows_inserted" name="Rows inserted" fill={theme.palette.success.main} />
            </BarChart>
        </ResponsiveContainer>
    );
}
