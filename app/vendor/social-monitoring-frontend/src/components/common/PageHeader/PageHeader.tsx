import {
    Stack,
    Typography,
    Box,
} from "@mui/material";

import type { ReactNode } from "react";

interface PageHeaderProps {

    title: string;

    subtitle?: string;

    actions?: ReactNode;

}

export default function PageHeader({

    title,

    subtitle,

    actions,

}: PageHeaderProps) {

    return (

        <Stack
            direction="row"
            sx={{
                justifyContent: "space-between",
                alignItems: "center",
                gap: 2,
                mb: 2.5,
            }}
        >

            <Box>

                <Typography variant="h4">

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

            </Box>

            {actions}

        </Stack>

    );

}
