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

import { getMastodonPipelineRuns } from "../../services/system";

import { useQuery } from "@tanstack/react-query";

import type { MastodonPipelineRun } from "../../types/mastodonPipeline";




const pipelineNames: Record<string, string> = {

    mastodon_hashtag_collector: "Mastodon Hashtag Collector",

};

// mastodon_pipeline_run's status has a 5th value Facebook's/Instagram's
// don't ('skipped' -- a lock conflict, or nothing enabled in config), so
// this is its own normalize/color mapping rather than reusing
// FacebookPipelineRunsTable's 4-way one.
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
                            : normalized === "SKIPPED"
                            ? "default"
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

        valueFormatter: (value) =>
            value == null ? "" : `${value} sec`,
    },

    {
        field: "items_enabled_total",
        headerName: "Enabled",
        flex: 1,
        minWidth: 84,
        align: "right",
        headerAlign: "right",
    },

    {
        field: "items_in_batch",
        headerName: "In Batch",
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
        field: "api_requests_made",
        headerName: "API Requests",
        flex: 1,
        minWidth: 84,
        align: "right",
        headerAlign: "right",
    },

    {
        field: "posts_new",
        headerName: "New Posts",
        flex: 1,
        minWidth: 84,
        align: "right",
        headerAlign: "right",
    },

    {
        field: "posts_stored_total",
        headerName: "Stored (Total)",
        flex: 1,
        minWidth: 84,
        align: "right",
        headerAlign: "right",
    },

    {
        field: "pagination_cap_hits",
        headerName: "Cap Hits",
        flex: 1,
        minWidth: 84,
        align: "right",
        headerAlign: "right",
    },

    {
        field: "lock_conflict",
        headerName: "Lock Conflict",
        flex: 1,
        minWidth: 84,
        align: "center",
        headerAlign: "center",

        renderCell: ({ value }) => (

            <Chip

                size="small"

                label={value ? "Yes" : "No"}

                color={value ? "warning" : "default"}

            />

        ),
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

export default function MastodonPipelineRunsTable() {

    const { data: rows = [], isLoading } = useQuery<MastodonPipelineRun[]>({
        queryKey: ["mastodon-pipeline-runs"],
        queryFn: getMastodonPipelineRuns,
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
