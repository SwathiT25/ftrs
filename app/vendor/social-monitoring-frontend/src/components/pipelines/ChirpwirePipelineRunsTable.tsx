import {
    Box,
    Chip
} from "@mui/material";

import {
    DataGrid,
    GridToolbar,
    type GridColDef,
} from "@mui/x-data-grid";

import { getChirpwirePipelineRuns } from "../../services/system";

import { useQuery } from "@tanstack/react-query";

import type { ChirpwirePipelineRun } from "../../types/chirpwirePipeline";


import { formatDateTime } from "../../utils/dateTime";


const pipelineNames: Record<string, string> = {

    chirpwire: "ChirpWire Collector",

};

// chirpwire_pipeline_runs' status is a 3-value set (success/partial_success/
// failed), not the 5-value one most other platforms use -- see
// ChirpwireStatusCard.tsx for the same reasoning. Unlike Weibo's non-standard
// "partial" spelling, ChirpWire uses the standard "partial_success".
const normalizeStatus = (status: string) =>
    status
        .trim()
        .replace(/[\s-]+/g, "_")
        .toUpperCase();


const columns: GridColDef[] = [

    {
        field: "pipeline_name",
        headerName: "Pipeline",
        flex: 1.5,

        valueFormatter: (value) =>

            pipelineNames[String(value)] ??

            String(value)
                .replaceAll("_", " ")
                .replace(/\b\w/g, c => c.toUpperCase()),
    },

    {
        field: "status",
        headerName: "Status",
        flex: 1,

        renderCell: ({ value }) => {

            const status = String(value);

            const normalized = normalizeStatus(status);

            return (

                <Chip

                    size="small"

                    label={status.replaceAll("_", " ")}

                    color={
                        normalized === "SUCCESS"
                            ? "success"
                            : normalized === "PARTIAL_SUCCESS"
                            ? "warning"
                            : "error"
                    }

                />

            );

        },

    },

    {
        field: "started_at",
        headerName: "Started",
        flex: 1.7,

        valueFormatter: (value) =>

            formatDateTime(value, "utc"),
    },

    {
        field: "finished_at",
        headerName: "Finished",
        flex: 1.7,

        valueFormatter: (value) =>
            value
                ? formatDateTime(value, "utc")
                : "",
    },

    {
        field: "duration_seconds",
        headerName: "Duration",
        flex: 1,
        align: "right",
        headerAlign: "right",

        valueFormatter: (value) =>
            value == null ? "" : `${value} sec`,
    },

    {
        field: "items_loaded",
        headerName: "Loaded",
        flex: 1,
        align: "right",
        headerAlign: "right",
    },

    {
        field: "items_processed",
        headerName: "Processed",
        flex: 1,
        align: "right",
        headerAlign: "right",
    },

    {
        field: "rows_collected",
        headerName: "Collected",
        flex: 1,
        align: "right",
        headerAlign: "right",
    },

    {
        field: "rows_inserted",
        headerName: "Inserted",
        flex: 1,
        align: "right",
        headerAlign: "right",
    },

    {
        field: "duplicates_skipped",
        headerName: "Duplicates",
        flex: 1,
        align: "right",
        headerAlign: "right",
    },

    {
        field: "warnings",
        headerName: "Warnings",
        flex: 0.8,
        align: "right",
        headerAlign: "right",
    },

    {
        field: "errors",
        headerName: "Errors",
        flex: 0.8,
        align: "right",
        headerAlign: "right",
    },

];

export default function ChirpwirePipelineRunsTable() {

    const { data: rows = [], isLoading } = useQuery<ChirpwirePipelineRun[]>({
        queryKey: ["chirpwire-pipeline-runs"],
        queryFn: getChirpwirePipelineRuns,
        retry: 2,
    });

    return (

        <Box
            sx={{
                height: 700,
                width: "100%",
            }}
        >

            <DataGrid


                loading={isLoading}
                initialState={{
                    pagination: {
                        paginationModel: {
                            pageSize: 20,
                        },
                    },
                }}

                pageSizeOptions={[20, 50, 100]}

                disableRowSelectionOnClick

                showToolbar

                rows={rows}

                columns={columns}

                getRowId={(row) => row.run_id}
                slots={{
                    toolbar: GridToolbar,
                }}

            />

        </Box>

    );

}
