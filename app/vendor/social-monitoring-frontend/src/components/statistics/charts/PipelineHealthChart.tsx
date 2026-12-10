import { useTheme } from "@mui/material/styles";
import { Cell, Legend, Pie, PieChart, ResponsiveContainer, Tooltip } from "recharts";

export interface PipelineHealthPoint {
    status: string;
    total: number;
}

interface Props {
    data: PipelineHealthPoint[];
    height?: number;
}

/** Run count per status (success / partial / failed / running / timeout ...). */
export default function PipelineHealthChart({ data, height = 280 }: Props) {
    const theme = useTheme();
    const colorFor = (status: string) => {
        const s = status.toLowerCase();
        if (s.includes("fail") || s.includes("error") || s.includes("timeout")) return theme.palette.error.main;
        if (s.includes("partial") || s.includes("warn")) return theme.palette.warning.main;
        if (s.includes("run")) return theme.palette.info.main;
        return theme.palette.success.main;
    };
    return (
        <ResponsiveContainer width="100%" height={height}>
            <PieChart>
                <Pie data={data} dataKey="total" nameKey="status" innerRadius={50} outerRadius={90} paddingAngle={2}>
                    {data.map((d) => <Cell key={d.status} fill={colorFor(d.status)} />)}
                </Pie>
                <Tooltip />
                <Legend />
            </PieChart>
        </ResponsiveContainer>
    );
}
