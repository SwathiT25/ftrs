import {
    Box,
    Card,
    Typography,
} from "@mui/material";
import { alpha } from "@mui/material/styles";

import type { ReactNode } from "react";

interface Props {
    title: string;
    value: number | string;
    subtitle?: string;
    icon: ReactNode;
    color: string;
}

export default function MetricCard({
    title,
    value,
    subtitle,
    icon,
    color,
}: Props) {

    return (

        <Card
            sx={{
                height: "100%",
                p: 2,
                display: "flex",
                alignItems: "flex-start",
                gap: 1.5,
            }}
        >

            <Box
                sx={{
                    width: 34,
                    height: 34,
                    flexShrink: 0,
                    borderRadius: 1,
                    bgcolor: alpha(color, 0.14),
                    color,
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                    "& svg": { fontSize: 18 },
                }}
            >
                {icon}
            </Box>

            <Box sx={{ minWidth: 0 }}>

                <Typography
                    variant="body2"
                    color="text.secondary"
                    noWrap
                >
                    {title}
                </Typography>

                <Typography
                    sx={{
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

            </Box>

        </Card>

    );

}
