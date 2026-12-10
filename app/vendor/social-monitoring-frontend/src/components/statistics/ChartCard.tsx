import {
    Box,
    Card,
    Typography,
} from "@mui/material";

interface ChartCardProps {
    title: string;
    subtitle?: string;
    children?: React.ReactNode;
}

export default function ChartCard({
    title,
    subtitle,
    children,
}: ChartCardProps) {
    return (
        <Card
            sx={{
                p: 2,
                height: "100%",
            }}
        >
            <Typography variant="subtitle1">
                {title}
            </Typography>

            {subtitle && (
                <Typography
                    variant="body2"
                    color="text.secondary"
                    sx={{ mt: 0.25 }}
                >
                    {subtitle}
                </Typography>
            )}

            <Box
                sx={{
                    width: "100%",
                    minHeight: 220,
                    mt: 2,
                }}
            >
                {children}
            </Box>
        </Card>
    );
}
