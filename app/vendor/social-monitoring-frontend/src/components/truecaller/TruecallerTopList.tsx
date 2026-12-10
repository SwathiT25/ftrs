import { Box, LinearProgress, Stack, Typography } from "@mui/material";

interface Props {
    data: Record<string, any>[];
    /** Field holding the label, e.g. "country", "carrier", "line_type". */
    labelKey: string;
    emptyText?: string;
}

/** Dependency-free horizontal bar list (label, bar, count). */
export default function TruecallerTopList({
    data,
    labelKey,
    emptyText = "No data for the selected range.",
}: Props) {
    if (!data.length) {
        return (
            <Typography color="text.secondary" sx={{ py: 4, textAlign: "center" }}>
                {emptyText}
            </Typography>
        );
    }

    const max = Math.max(...data.map((d) => Number(d.numbers) || 0), 1);

    return (
        <Stack spacing={1.75}>
            {data.map((d) => {
                const value = Number(d.numbers) || 0;
                return (
                    <Box key={String(d[labelKey])}>
                        <Stack direction="row" sx={{ justifyContent: "space-between", mb: 0.5 }}>
                            <Typography variant="body2" sx={{ fontWeight: 600 }} noWrap>
                                {String(d[labelKey])}
                            </Typography>
                            <Typography variant="body2" color="text.secondary">
                                {value.toLocaleString()}
                            </Typography>
                        </Stack>
                        <LinearProgress
                            variant="determinate"
                            value={(value / max) * 100}
                            sx={{ height: 8, borderRadius: 4 }}
                        />
                    </Box>
                );
            })}
        </Stack>
    );
}
