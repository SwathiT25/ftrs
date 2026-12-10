import { formatDateTime } from "../../utils/dateTime";
import { useQuery } from "@tanstack/react-query";

import { Box, Chip } from "@mui/material";
import { DataGrid, GridToolbar, type GridColDef } from "@mui/x-data-grid";

import { getBaiduVideoPipelineRuns } from "../../services/baiduVideo";

const pipelineNames: Record<string, string> = {
    baidu_video_keyword_scraper: "Baidu Video Keyword Scraper",
};

const normalizeStatus = (status: string) =>
    status.trim().replace(/[\s-]+/g, "_").toUpperCase();

const num = (field: string, headerName: string, flex = 1): GridColDef => ({
    field,
    headerName,
    flex,
    align: "right",
    headerAlign: "right",
});

const columns: GridColDef[] = [
    {
        field: "pipeline_name",
        headerName: "Pipeline",
        flex: 1.5,
        valueFormatter: (value) =>
            pipelineNames[String(value)] ??
            String(value).replaceAll("_", " ").replace(/\b\w/g, (c) => c.toUpperCase()),
    },
    {
        field: "status",
        headerName: "Status",
        flex: 1,
        renderCell: ({ value }) => {
            const status = String(value);
            const n = normalizeStatus(status);
            return (
                <Chip
                    size="small"
                    label={status.replaceAll("_", " ")}
                    color={
                        n === "SUCCESS"
                            ? "success"
                            : n === "PARTIAL_SUCCESS"
                            ? "warning"
                            : n === "RUNNING"
                            ? "info"
                            : "error"
                    }
                />
            );
        },
    },
    { field: "item_type", headerName: "Type", flex: 0.8 },
    {
        field: "started_at",
        headerName: "Started",
        flex: 1.7,
        valueFormatter: (value) => formatDateTime(value, "ist"),
    },
    {
        field: "finished_at",
        headerName: "Finished",
        flex: 1.7,
        valueFormatter: (value) => (value ? formatDateTime(value, "ist") : ""),
    },
    {
        ...num("duration_seconds", "Duration"),
        valueFormatter: (value) => (value == null ? "" : `${value} sec`),
    },
    num("items_loaded", "Keywords"),
    num("items_processed", "Processed"),
    num("rows_collected", "Collected"),
    num("duplicates_skipped", "Duplicates"),
    num("rows_inserted", "Inserted"),
    num("errors", "Errors", 0.8),
];

export default function BaiduVideoPipelineRunsTable() {
    const { data: rows = [], isLoading } = useQuery<any[]>({
        queryKey: ["baidu-video-pipeline-runs"],
        queryFn: getBaiduVideoPipelineRuns,
        retry: 2,
    });

    return (
        <Box sx={{ height: 700, width: "100%" }}>
            <DataGrid
                loading={isLoading}
                initialState={{ pagination: { paginationModel: { pageSize: 20 } } }}
                pageSizeOptions={[20, 50, 100]}
                disableRowSelectionOnClick
                showToolbar
                rows={rows}
                columns={columns}
                getRowId={(row) => row.run_id ?? row.started_at + row.pipeline_name}
                slots={{ toolbar: GridToolbar }}
            />
        </Box>
    );
}
