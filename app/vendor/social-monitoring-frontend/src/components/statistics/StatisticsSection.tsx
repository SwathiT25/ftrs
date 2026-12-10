import {
    Box,
    Typography,
} from "@mui/material";

interface StatisticsSectionProps {
    title: string;
    subtitle?: string;
    children?: React.ReactNode;
}

/**
 * Section heading + content. Charts/cards inside are already bordered, so the
 * section itself is not a second boxed surface.
 */
export default function StatisticsSection({
    title,
    subtitle,
    children,
}: StatisticsSectionProps) {
    return (
        <Box>
            <Box sx={{ mb: 1.5 }}>
                <Typography
                    variant="overline"
                    color="text.secondary"
                    sx={{ display: "block", lineHeight: 1.4 }}
                >
                    {title}
                </Typography>

                {subtitle && (
                    <Typography
                        variant="body2"
                        color="text.secondary"
                    >
                        {subtitle}
                    </Typography>
                )}
            </Box>

            {children}
        </Box>
    );
}
