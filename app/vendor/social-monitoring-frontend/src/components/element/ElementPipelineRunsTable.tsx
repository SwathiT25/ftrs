import { formatDateTime } from "../../utils/dateTime";
import { useCallback, useEffect, useState } from "react";

import {
    Alert,
    Box,
    Chip,
    CircularProgress,
    Stack,
    Typography,
} from "@mui/material";

import {
    DataGrid,
    GridToolbar,
    type GridColDef,
} from "@mui/x-data-grid";

import { getElementPipelineRuns } from "../../services/element";

type PipelineRun = {
    run_id?: string | number;
    pipeline_name?: string;
    scraper_name?: string;
    item_type?: string;

    status?: string;

    started_at?: string | null;
    finished_at?: string | null;
    duration_seconds?: number | string | null;

    items_loaded?: number | null;
    items_processed?: number | null;
    rows_collected?: number | null;
    duplicates_skipped?: number | null;
    rows_inserted?: number | null;

    errors?: number | null;
    warnings?: number | null;

    error_message?: string | null;
    error?: string | null;
    last_error?: string | null;
    failure_reason?: string | null;
    status_message?: string | null;
    debug_info?: string | null;

    [key: string]: unknown;
};

const pipelineNames: Record<string, string> = {
    element_room_scraper:
        "Element Room Scraper",

    element_data:
        "Element Room Scraper",
};


/* ---------------------------------------------------------
   STATUS
--------------------------------------------------------- */

const normalizeStatus = (status: unknown): string => {
    const normalized = String(status ?? "")
        .trim()
        .replace(/[\s-]+/g, "_")
        .toUpperCase();

    if (
        normalized === "PARTIAL_SUCCESS" ||
        normalized === "PARTIAL"
    ) {
        return "PARTIAL";
    }

    if (
        normalized === "SUCCESS" ||
        normalized === "COMPLETED"
    ) {
        return "SUCCESS";
    }

    if (
        normalized === "FAILED" ||
        normalized === "FAILURE" ||
        normalized === "ERROR"
    ) {
        return "FAILED";
    }

    if (
        normalized === "RUNNING" ||
        normalized === "IN_PROGRESS"
    ) {
        return "RUNNING";
    }

    return normalized || "UNKNOWN";
};


const getStatusColor = (
    status: string,
):
    | "success"
    | "warning"
    | "error"
    | "info"
    | "default" => {
    switch (normalizeStatus(status)) {
        case "SUCCESS":
            return "success";

        case "PARTIAL":
            return "warning";

        case "FAILED":
            return "error";

        case "RUNNING":
            return "info";

        default:
            return "default";
    }
};


const getStatusLabel = (status: string): string => {
    switch (normalizeStatus(status)) {
        case "SUCCESS":
            return "SUCCESS";

        case "PARTIAL":
            return "PARTIAL";

        case "FAILED":
            return "FAILED";

        case "RUNNING":
            return "RUNNING";

        default:
            return "UNKNOWN";
    }
};


/* ---------------------------------------------------------
   HELPERS
--------------------------------------------------------- */

const formatDate = (value: unknown): string => {
    if (!value) {
        return "—";
    }

    const date = new Date(String(value));

    if (Number.isNaN(date.getTime())) {
        return String(value);
    }

    return formatDateTime(date, "utc");
};


const formatNumber = (value: unknown): number => {
    if (
        value === null ||
        value === undefined ||
        value === ""
    ) {
        return 0;
    }

    const number = Number(value);

    return Number.isFinite(number)
        ? number
        : 0;
};


const formatDuration = (value: unknown): string => {
    if (
        value === null ||
        value === undefined ||
        value === ""
    ) {
        return "—";
    }

    const seconds = Number(value);

    if (!Number.isFinite(seconds)) {
        return String(value);
    }

    if (seconds < 60) {
        return `${seconds.toFixed(1)} sec`;
    }

    const minutes = Math.floor(seconds / 60);
    const remainingSeconds = Math.round(
        seconds % 60,
    );

    if (minutes < 60) {
        return `${minutes}m ${remainingSeconds}s`;
    }

    const hours = Math.floor(minutes / 60);
    const remainingMinutes = minutes % 60;

    return `${hours}h ${remainingMinutes}m`;
};


const getErrorDetails = (
    row: PipelineRun,
): string => {
    const details = [
        row.error_message,
        row.error,
        row.last_error,
        row.failure_reason,
        row.status_message,
        row.debug_info,
    ]
        .filter(
            (value) =>
                value !== null &&
                value !== undefined &&
                String(value).trim() !== "",
        )
        .map((value) => String(value).trim());

    return [
        ...new Set(details),
    ].join("\n");
};


const getPipelineDisplayName = (
    value: unknown,
): string => {
    const name = String(
        value ?? "Element",
    );

    if (pipelineNames[name]) {
        return pipelineNames[name];
    }

    return name
        .replaceAll("_", " ")
        .replace(/\b\w/g, (character) =>
            character.toUpperCase(),
        );
};


/* ---------------------------------------------------------
   COLUMNS
--------------------------------------------------------- */

const columns: GridColDef[] = [
    {
        field: "pipeline_name",
        headerName: "Pipeline",
        flex: 1.5,
        minWidth: 220,

        valueGetter: (_value, row) =>
            getPipelineDisplayName(
                row.pipeline_name ??
                row.scraper_name,
            ),
    },

    {
        field: "status",
        headerName: "Status",
        flex: 0.9,
        minWidth: 125,

        renderCell: ({ value }) => {
            const status =
                normalizeStatus(value);

            return (
                <Chip
                    size="small"
                    label={getStatusLabel(status)}
                    color={getStatusColor(status)}
                    sx={{
                        fontWeight: 800,
                        minWidth: 90,
                    }}
                />
            );
        },
    },

    {
        field: "item_type",
        headerName: "Type",
        flex: 0.8,
        minWidth: 100,

        valueGetter: (value) =>
            value ?? "—",
    },

    {
        field: "started_at",
        headerName: "Started",
        flex: 1.5,
        minWidth: 190,

        valueFormatter: (value) =>
            formatDate(value),
    },

    {
        field: "finished_at",
        headerName: "Finished",
        flex: 1.5,
        minWidth: 190,

        valueFormatter: (value) =>
            formatDate(value),
    },

    {
        field: "duration_seconds",
        headerName: "Duration",
        flex: 0.9,
        minWidth: 110,

        align: "right",
        headerAlign: "right",

        valueFormatter: (value) =>
            formatDuration(value),
    },

    {
        field: "items_loaded",
        headerName: "Rooms",
        flex: 0.8,
        minWidth: 100,

        align: "right",
        headerAlign: "right",

        valueFormatter: (value) =>
            formatNumber(value),
    },

    {
        field: "items_processed",
        headerName: "Processed",
        flex: 0.85,
        minWidth: 105,

        align: "right",
        headerAlign: "right",

        valueFormatter: (value) =>
            formatNumber(value),
    },

    {
        field: "rows_collected",
        headerName: "Collected",
        flex: 0.85,
        minWidth: 105,

        align: "right",
        headerAlign: "right",

        valueFormatter: (value) =>
            formatNumber(value),
    },

    {
        field: "duplicates_skipped",
        headerName: "Duplicates",
        flex: 0.9,
        minWidth: 110,

        align: "right",
        headerAlign: "right",

        valueFormatter: (value) =>
            formatNumber(value),
    },

    {
        field: "rows_inserted",
        headerName: "Inserted",
        flex: 0.8,
        minWidth: 100,

        align: "right",
        headerAlign: "right",

        valueFormatter: (value) =>
            formatNumber(value),
    },

    {
        field: "errors",
        headerName: "Errors",
        flex: 0.7,
        minWidth: 85,

        align: "right",
        headerAlign: "right",

        renderCell: ({ value }) => {
            const count =
                formatNumber(value);

            return (
                <Typography
                    variant="body2"
                    sx={{
                        fontWeight: 700,
                        color:
                            count > 0
                                ? "error.main"
                                : "text.primary",
                    }}
                >
                    {count}
                </Typography>
            );
        },
    },

    {
        field: "warnings",
        headerName: "Warnings",
        flex: 0.8,
        minWidth: 100,

        align: "right",
        headerAlign: "right",

        renderCell: ({ value }) => {
            const count =
                formatNumber(value);

            return (
                <Typography
                    variant="body2"
                    sx={{
                        fontWeight: 700,
                        color:
                            count > 0
                                ? "#f59e0b"
                                : "text.primary",
                    }}
                >
                    {count}
                </Typography>
            );
        },
    },

    {
        field: "debug_details",
        headerName: "Error / Debug Details",
        flex: 2,
        minWidth: 300,

        sortable: false,

        valueGetter: (_value, row) =>
            getErrorDetails(
                row as PipelineRun,
            ),

        renderCell: ({ value }) => {
            const text =
                String(value ?? "");

            return (
                <Typography
                    variant="body2"
                    title={text}
                    sx={{
                        width: "100%",
                        overflow: "hidden",
                        textOverflow:
                            "ellipsis",
                        whiteSpace:
                            "nowrap",
                        color: text
                            ? "error.main"
                            : "text.secondary",
                    }}
                >
                    {text || "—"}
                </Typography>
            );
        },
    },
];


/* ---------------------------------------------------------
   COMPONENT
--------------------------------------------------------- */

export default function ElementPipelineRunsTable() {
    const [rows, setRows] =
        useState<PipelineRun[]>([]);

    const [loading, setLoading] =
        useState(true);

    const [error, setError] =
        useState<string>("");


    const loadRuns = useCallback(
        async (silent = false) => {
            if (!silent) {
                setLoading(true);
                setError("");
            }

            try {
                const result =
                    await getElementPipelineRuns();

                /*
                 * Support all likely API response shapes:
                 *
                 * [
                 *   {...}
                 * ]
                 *
                 * {
                 *   runs: [...]
                 * }
                 *
                 * {
                 *   pipelines: [...]
                 * }
                 */

                const data =
                    Array.isArray(result)
                        ? result
                        : Array.isArray(
                            (result as any)?.runs,
                        )
                            ? (result as any).runs
                            : Array.isArray(
                                (result as any)
                                    ?.pipelines,
                            )
                                ? (result as any)
                                    .pipelines
                                : [];

                const normalizedRows =
                    data.map(
                        (
                            row: PipelineRun,
                            index: number,
                        ) => ({
                            ...row,

                            /*
                             * DataGrid requires a
                             * stable unique ID.
                             */

                            id:
                                row.run_id ??
                                `${row.pipeline_name ?? "element"}-${row.started_at ?? index}`,
                        }),
                    );

                setRows(
                    normalizedRows,
                );
            } catch (err: unknown) {
                console.error(
                    "Failed to load Element pipeline runs:",
                    err,
                );

                setError(
                    err instanceof Error
                        ? err.message
                        : "Failed to load Element pipeline runs.",
                );

                if (!silent) setRows([]);
            } finally {
                setLoading(false);
            }
        },
        [],
    );


    useEffect(() => {
        void loadRuns();

        // quiet refresh so new runs from the collector appear on their own
        const timer = window.setInterval(() => {
            void loadRuns(true);
        }, 15000);

        return () => window.clearInterval(timer);
    }, [loadRuns]);


    return (
        <Stack spacing={2}>
            {error && (
                <Alert
                    severity="error"
                    action={
                        <Chip
                            label="Retry"
                            clickable
                            onClick={() =>
                                void loadRuns()
                            }
                        />
                    }
                >
                    <Typography
                        sx={{ fontWeight: 700 }}
                    >
                        Failed to load Element pipeline runs
                    </Typography>

                    <Typography
                        variant="body2"
                        sx={{
                            whiteSpace:
                                "pre-wrap",
                        }}
                    >
                        {error}
                    </Typography>
                </Alert>
            )}

            <Box
                sx={{
                    height: 700,
                    width: "100%",
                }}
            >
                <DataGrid
                    rows={rows}
                    columns={columns}

                    loading={loading}

                    getRowId={(row) =>
                        row.id ??
                        row.run_id ??
                        `${row.started_at}-${row.pipeline_name}`
                    }

                    initialState={{
                        pagination: {
                            paginationModel: {
                                pageSize: 20,
                                page: 0,
                            },
                        },
                    }}

                    pageSizeOptions={[
                        20,
                        50,
                        100,
                    ]}

                    disableRowSelectionOnClick

                    showToolbar

                    slots={{
                        toolbar: GridToolbar,

                        loadingOverlay: () => (
                            <Stack
                                sx={{
                                    height: "100%",
                                    alignItems: "center",
                                    justifyContent: "center",
                                }}
                            >
                                <CircularProgress
                                    size={28}
                                />
                            </Stack>
                        ),
                    }}

                    localeText={{
                        noRowsLabel:
                            loading
                                ? "Loading Element pipeline runs..."
                                : "No Element pipeline runs recorded.",
                    }}

                    sx={{
                        borderRadius: 2,

                        "& .MuiDataGrid-columnHeaderTitle":
                            {
                                fontWeight: 800,
                            },

                        "& .MuiDataGrid-cell":
                            {
                                display:
                                    "flex",
                                alignItems:
                                    "center",
                            },
                    }}
                />
            </Box>
        </Stack>
    );
}