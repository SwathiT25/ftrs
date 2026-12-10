import { Box, Stack, Tooltip, Typography } from "@mui/material";
import { alpha } from "@mui/material/styles";
import type { ReactNode } from "react";

export interface RankedItem {
    label: string;
    value: number;
    /** Optional muted detail shown under the label, e.g. "120 comments". */
    meta?: string;
}

interface RankedBarListProps {
    items: RankedItem[];
    /** Plural noun shown next to the value, e.g. "posts". Omit for a bare number. */
    unit?: string;
    limit?: number;
    /** Optional controls rendered above the list (e.g. a metric toggle). */
    header?: ReactNode;
    emptyText?: string;
}

/**
 * Compact ranked list: rank, name, value and a thin proportional bar.
 * Replaces the per-platform "Top ..." lists that each drew their own large,
 * multi-coloured rows.
 */
export default function RankedBarList({
    items,
    unit,
    limit = 10,
    header,
    emptyText = "No data for this period.",
}: RankedBarListProps) {
    const sorted = [...items].sort((a, b) => b.value - a.value).slice(0, limit);
    const max = sorted.length ? Math.max(sorted[0].value, 1) : 1;

    return (
        <Box>
            {header}

            {sorted.length === 0 ? (
                <Typography
                    variant="body2"
                    color="text.secondary"
                    sx={{ py: 4, textAlign: "center" }}
                >
                    {emptyText}
                </Typography>
            ) : (
                <Stack spacing={1.25}>
                    {sorted.map((item, index) => (
                        <Box key={`${item.label}-${index}`}>
                            <Stack
                                direction="row"
                                sx={{
                                    alignItems: "baseline",
                                    justifyContent: "space-between",
                                    gap: 2,
                                }}
                            >
                                <Stack
                                    direction="row"
                                    spacing={1}
                                    sx={{ minWidth: 0, alignItems: "baseline" }}
                                >
                                    <Typography
                                        variant="caption"
                                        color="text.secondary"
                                        sx={{
                                            width: 16,
                                            flexShrink: 0,
                                            fontVariantNumeric: "tabular-nums",
                                        }}
                                    >
                                        {index + 1}
                                    </Typography>
                                    <Tooltip title={item.label} enterDelay={600}>
                                        <Typography
                                            variant="body1"
                                            noWrap
                                            sx={{ fontWeight: 500 }}
                                        >
                                            {item.label}
                                        </Typography>
                                    </Tooltip>
                                    {item.meta && (
                                        <Typography
                                            variant="caption"
                                            color="text.secondary"
                                            noWrap
                                            sx={{ flexShrink: 0 }}
                                        >
                                            {item.meta}
                                        </Typography>
                                    )}
                                </Stack>

                                <Typography
                                    variant="body1"
                                    sx={{
                                        fontWeight: 600,
                                        flexShrink: 0,
                                        fontVariantNumeric: "tabular-nums",
                                    }}
                                >
                                    {item.value.toLocaleString()}
                                    {unit && (
                                        <Typography
                                            component="span"
                                            variant="caption"
                                            color="text.secondary"
                                            sx={{ ml: 0.5, fontWeight: 400 }}
                                        >
                                            {unit}
                                        </Typography>
                                    )}
                                </Typography>
                            </Stack>

                            <Box
                                sx={{
                                    mt: 0.5,
                                    ml: 3,
                                    height: 4,
                                    borderRadius: 2,
                                    bgcolor: (theme) =>
                                        alpha(theme.palette.primary.main, 0.1),
                                }}
                            >
                                <Box
                                    sx={{
                                        width: `${(item.value / max) * 100}%`,
                                        height: "100%",
                                        borderRadius: 2,
                                        bgcolor: "primary.main",
                                        opacity: 1 - index * 0.05,
                                    }}
                                />
                            </Box>
                        </Box>
                    ))}
                </Stack>
            )}
        </Box>
    );
}
