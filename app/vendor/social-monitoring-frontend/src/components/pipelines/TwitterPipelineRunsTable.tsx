import { formatDateTime } from "../../utils/dateTime";


import {
    Box,
    Chip
} from "@mui/material";

import {
    DataGrid,
    GridToolbar,
    type GridColDef,
} from "@mui/x-data-grid";

import { getTwitterPipelineRuns } from "../../services/system";

import { useQuery } from "@tanstack/react-query";


const pipelineNames: Record<string, string> = {

    twitter: "Twitter Collector",

};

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
        minWidth: 170,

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
        minWidth: 96,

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
                            : normalized === "RUNNING"
                            ? "info"
                            : "error"
                    }

                />

            );

        },

    },

    {
        field: "item_type",
        headerName: "Type",
        flex: 0.8,
        minWidth: 100,
    },

    {
        field: "started_at",
        headerName: "Started",
        flex: 1.7,
        minWidth: 172,

        valueFormatter: (value) =>

            formatDateTime(value, "utc"),
    },

    {
        field: "finished_at",
        headerName: "Finished",
        flex: 1.7,
        minWidth: 172,

        valueFormatter: (value) =>
            value
                ? formatDateTime(value, "utc")
                : "",
    },

    {
        field: "duration_seconds",
        headerName: "Duration",
        flex: 1,
        minWidth: 84,
        align: "right",
        headerAlign: "right",

        valueFormatter: (value) => value == null ? "" : `${value} sec`,
    },

    {
        field: "items_loaded",
        headerName: "Loaded",
        flex: 1,
        minWidth: 84,
        align: "right",
        headerAlign: "right",
    },

    {
        field: "items_processed",
        headerName: "Processed",
        flex: 1,
        minWidth: 84,
        align: "right",
        headerAlign: "right",
    },

    {
        field: "rows_collected",
        headerName: "Collected",
        flex: 1,
        minWidth: 84,
        align: "right",
        headerAlign: "right",
    },

    {
        field: "duplicates_skipped",
        headerName: "Duplicates",
        flex: 1,
        minWidth: 84,
        align: "right",
        headerAlign: "right",
    },

    {
        field: "rows_inserted",
        headerName: "Inserted",
        flex: 1,
        minWidth: 84,
        align: "right",
        headerAlign: "right",
    },

    {
        field: "credits_used",
        headerName: "Credits Used",
        flex: 1,
        minWidth: 84,
        align: "right",
        headerAlign: "right",

        valueFormatter: (value) =>
            value == null ? "" : `$${Number(value).toFixed(3)}`,
    },

    {
        field: "credits_balance",
        headerName: "Credit Balance",
        flex: 1,
        minWidth: 84,
        align: "right",
        headerAlign: "right",

        valueFormatter: (value) =>
            value == null ? "" : `$${Number(value).toFixed(3)}`,
    },

    {
        field: "errors",
        headerName: "Errors",
        flex: 0.8,
        minWidth: 84,
        align: "right",
        headerAlign: "right",
    },

];

export default function TwitterPipelineRunsTable() {

    const { data: rows = [], isLoading } = useQuery<any[]>({
        queryKey: ["twitter-pipeline-runs"],
        queryFn: getTwitterPipelineRuns,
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

                getRowId={(row) => row.run_id ?? (row.started_at + row.pipeline_name)}

                slots={{
                    toolbar: GridToolbar,
                }}

            />

        </Box>

    );

}