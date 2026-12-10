import {
    Card,
    Typography,
} from "@mui/material";

interface StatisticCardProps {

    title: string;

    value: string | number;

    subtitle?: string;

}

export default function StatisticCard({
    title,
    value,
    subtitle,
}: StatisticCardProps) {
    return (
        <Card
            sx={{
                p: 2,
                height: "100%",
            }}
        >
            <Typography
                variant="body2"
                color="text.secondary"
                noWrap
            >
                {title}
            </Typography>

            <Typography
                sx={{
                    mt: 0.5,
                    fontSize: "1.375rem",
                    fontWeight: 600,
                    lineHeight: 1.3,
                    letterSpacing: "-0.02em",
                    fontVariantNumeric: "tabular-nums",
                }}
            >
                {typeof value === "number"
                    ? value.toLocaleString()
                    : value}
            </Typography>

            {subtitle && (
                <Typography
                    variant="caption"
                    color="text.secondary"
                    sx={{ display: "block", mt: 0.25 }}
                >
                    {subtitle}
                </Typography>
            )}
        </Card>
    );
}
