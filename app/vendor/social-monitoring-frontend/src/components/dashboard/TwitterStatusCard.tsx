import { formatDateTime as formatIst } from "../../utils/dateTime";
import {
    Box,
    Card,
    CardContent,
    Chip,
    Stack,
    Typography,
} from "@mui/material";

import type {
    TwitterPipelineSummary,
} from "../../types/twitterPipeline";

/*
 * Same layout as the Pinterest overview card:
 *
 *   Title  [Status badge]
 *
 *   Started At
 *   Finished At
 *
 *   Total Run Time
 *   Items Processed
 *   Rows Collected
 *   Duplicates Skipped
 *   Warnings
 *   Errors
 *   Rows Inserted
 *
 * No icons, no "Run Statistics" grid, no dividers.
 */

/*
 * The API already returns rows_collected and credits_balance. This keeps
 * the component compiling even if the shared type does not list them yet.
 */
type Pipeline = TwitterPipelineSummary & {
    rows_collected?: number | null;
    credits_balance?: number | null;
};

interface Props {
    pipeline: Pipeline;
}

/*
 * The collector logs pipeline_name = "twitter".
 * This is the friendly name shown on the card (Pinterest shows
 * "Pinterest Keyword Scraper" the same way). Unknown names fall back
 * to the raw pipeline_name.
 */
const PIPELINE_TITLES: Record<string, string> = {
    twitter: "Twitter Profile Scraper",
};

type BadgeColor = "success" | "warning" | "error" | "info";

const STATUS_BADGES: Record<
    string,
    { label: string; color: BadgeColor }
> = {
    success: { label: "Success", color: "success" },
    partial_success: { label: "Partial Success", color: "warning" },
    failed: { label: "Failed", color: "error" },
    running: { label: "Running", color: "info" },
    timeout: { label: "Timed Out", color: "error" },
};

function formatDateTime(value: string | null) {
    return formatIst(value, "utc", "—");
}

/*
 * Whole seconds only: 67.34 -> "1m 7s", 8 -> "8s".
 */
function formatDuration(
    seconds: number | null
) {
    if (
        seconds === null ||
        seconds === undefined
    ) {
        return "—";
    }

    const totalSeconds = Math.max(
        0,
        Math.round(seconds)
    );

    const hours = Math.floor(
        totalSeconds / 3600
    );

    const minutes = Math.floor(
        (totalSeconds % 3600) / 60
    );

    const secs =
        totalSeconds % 60;

    if (hours > 0) {
        return `${hours}h ${minutes}m ${secs}s`;
    }

    if (minutes > 0) {
        return `${minutes}m ${secs}s`;
    }

    return `${secs}s`;
}

export default function TwitterStatusCard({
    pipeline,
}: Props) {
    const status = (pipeline.status ?? "")
        .toLowerCase()
        .trim()
        .replace(/[\s-]+/g, "_");

    const badge = STATUS_BADGES[status];

    const title =
        PIPELINE_TITLES[pipeline.pipeline_name] ??
        pipeline.pipeline_name;

    const rows: Array<[string, string | number]> = [
        [
            "Total Run Time",
            formatDuration(pipeline.duration_seconds),
        ],
        [
            "Items Processed",
            pipeline.items_processed ?? 0,
        ],
        [
            "Rows Collected",
            pipeline.rows_collected ?? 0,
        ],
        [
            "Duplicates Skipped",
            pipeline.duplicates_skipped ?? 0,
        ],
        [
            "Warnings",
            pipeline.warnings ?? 0,
        ],
        [
            "Errors",
            pipeline.errors ?? 0,
        ],
        [
            "Rows Inserted",
            pipeline.rows_inserted ?? 0,
        ],
        [
            "Credit Balance",
            pipeline.credits_balance == null
                ? "—"
                : `$${Number(pipeline.credits_balance).toFixed(3)}`,
        ],
    ];

    return (
        <Card
            elevation={0}
            sx={{
                height: "100%",
                border: "1px solid",
                borderColor: "divider",
                borderRadius: 1.25,
                overflow: "hidden",
            }}
        >
            <CardContent sx={{ p: 3 }}>
                {/* HEADER: title + status badge */}
                <Box
                    sx={{
                        display: "flex",
                        alignItems: "center",
                        flexWrap: "wrap",
                        gap: 1.5,
                        mb: 3,
                    }}
                >
                    <Typography
                        variant="h6"
                        sx={{ fontWeight: 800 }}
                    >
                        {title}
                    </Typography>

                    {badge ? (
                        <Chip
                            label={badge.label}
                            color={badge.color}
                            size="small"
                        />
                    ) : (
                        pipeline.status && (
                            <Chip
                                label={pipeline.status}
                                size="small"
                            />
                        )
                    )}
                </Box>

                {/* STARTED / FINISHED */}
                <Stack
                    spacing={2.5}
                    sx={{ mb: 3 }}
                >
                    <TimeBlock
                        label="Started At"
                        value={formatDateTime(
                            pipeline.started_at
                        )}
                    />

                    <TimeBlock
                        label="Finished At"
                        value={formatDateTime(
                            pipeline.finished_at
                        )}
                    />
                </Stack>

                {/* METRICS */}
                <Stack spacing={1.2}>
                    {rows.map(([label, value]) => (
                        <MetricRow
                            key={label}
                            label={label}
                            value={value}
                        />
                    ))}
                </Stack>
            </CardContent>
        </Card>
    );
}

function TimeBlock({
    label,
    value,
}: {
    label: string;
    value: string;
}) {
    return (
        <Box>
            <Typography variant="caption">
                {label}
            </Typography>

            <Typography
                variant="body1"
                sx={{ fontWeight: 700 }}
            >
                {value}
            </Typography>
        </Box>
    );
}

function MetricRow({
    label,
    value,
}: {
    label: string;
    value: string | number;
}) {
    return (
        <Stack
            direction="row"
            spacing={2}
            sx={{
                justifyContent: "space-between",
                alignItems: "center",
            }}
        >
            <Typography variant="body2">
                {label}
            </Typography>

            <Typography
                variant="body2"
                sx={{
                    fontWeight: 700,
                    textAlign: "right",
                }}
            >
                {value}
            </Typography>
        </Stack>
    );
}