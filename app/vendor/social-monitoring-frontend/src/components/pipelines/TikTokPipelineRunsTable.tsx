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

import { getTiktokPipelineRuns } from "../../services/system";

import { useQuery } from "@tanstack/react-query";

import type { TikTokPipelineRun } from "../../types/tiktokPipeline";




const pipelineNames: Record<string, string> = {

    tiktok_keyword_scraper: "TikTok Keyword Scraper",

};

// tiktok_pipeline_run's status is the same 5-value set as Mastodon's
// (running/success/partial_success/failed/skipped -- 'skipped' means a
// lock conflict or nothing enabled in config), so this mirrors
// MastodonPipelineRunsTable's normalize/color mapping rather than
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

            formatDateTime(value, "ist"),
    },

    {
        field: "finished_at",
        headerName: "Finished",
        flex: 1.7,
        minWidth: 172,

        valueFormatter: (value) =>
            value
                ? formatDateTime(value, "ist")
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
        field: "duplicates_skipped",
        headerName: "Duplicates",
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
        field: "token_missing",
        headerName: "Token Missing",
        flex: 1,
        minWidth: 84,
        align: "center",
        headerAlign: "center",

        renderCell: ({ value }) => (

            <Chip

                size="small"

                label={value ? "Yes" : "No"}

                color={value ? "error" : "default"}

            />

        ),
    },

    {
        field: "aborted_due_to_systemic_error",
        headerName: "Systemic Abort",
        flex: 1,
        minWidth: 84,
        align: "center",
        headerAlign: "center",

        renderCell: ({ value }) => (

            <Chip

                size="small"

                label={value ? "Yes" : "No"}

                color={value ? "error" : "default"}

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

export default function TikTokPipelineRunsTable() {

    const { data: rows = [], isLoading } = useQuery<TikTokPipelineRun[]>({
        queryKey: ["tiktok-pipeline-runs"],
        queryFn: getTiktokPipelineRuns,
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
