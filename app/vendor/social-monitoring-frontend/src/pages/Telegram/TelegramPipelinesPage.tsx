import { formatDateTime } from "../../utils/dateTime";
import { useEffect, useState } from "react";
import { Box, Chip, Stack, Paper } from "@mui/material";
import { DataGrid, GridToolbar, type GridColDef } from "@mui/x-data-grid";
import RefreshRoundedIcon from "@mui/icons-material/RefreshRounded";

import PageHeader from "../../components/common/PageHeader/PageHeader";
import { getTelegramPipelineRuns } from "../../services/telegram";

const pipelineNames: Record<string, string> = {
    telegram_pipeline: "Telegram Channel Monitor",
    telegram_channel_monitor: "Telegram Channel Monitor",
};

const normalizeStatus = (status: string) =>
    status.trim().replace(/[\s-]+/g, "_").toUpperCase();

const columns: GridColDef[] = [
    {
        field: "pipeline_name",
        headerName: "Pipeline",
        flex: 1.5,
        minWidth: 170,
        valueFormatter: (value) =>
            pipelineNames[String(value)] ??
            String(value).replaceAll("_", " ").replace(/\b\w/g, (c) => c.toUpperCase()),
    },
    {
        field: "status",
        headerName: "Status",
        flex: 1,
        minWidth: 96,
        renderCell: ({ value }) => {
            const status = String(value || "IDLE");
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
                            : "default"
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
        valueFormatter: (value) => (value ? formatDateTime(value, "utc") : "-"),
    },
    {
        field: "finished_at",
        headerName: "Finished",
        flex: 1.7,
        minWidth: 172,
        valueFormatter: (value) => (value ? formatDateTime(value, "utc") : "-"),
    },
    {
        field: "duration_seconds",
        headerName: "Duration",
        flex: 1,
        minWidth: 84,
        align: "right",
        headerAlign: "right",
        valueFormatter: (value) => (value !== undefined ? `${value} sec` : "-"),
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
        field: "rows_inserted",
        headerName: "Inserted",
        flex: 1,
        minWidth: 84,
        align: "right",
        headerAlign: "right",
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

export default function TelegramPipelinesPage() {
    const [rows, setRows] = useState<any[]>([]);
    const [loading, setLoading] = useState<boolean>(true);

    const loadRuns = () => {
        setLoading(true);
        getTelegramPipelineRuns()
            .then((data) => setRows(data || []))
            .catch(() => setRows([]))
            .finally(() => setLoading(false));
    };

    useEffect(() => {
        loadRuns();
    }, []);

    return (
        <Stack spacing={3}>
            <PageHeader
                title="Telegram Pipelines"
                subtitle="Monitor execution history and pipeline health for Telegram scraper"
                actions={<RefreshRoundedIcon style={{ cursor: "pointer" }} onClick={loadRuns} />}
            />

            <Paper elevation={0} sx={{ p: 2, borderRadius: 1 }}>
                <Box sx={{ height: 600, width: "100%" }}>
                    <DataGrid
                        loading={loading}
                        initialState={{
                            pagination: {
                                paginationModel: { pageSize: 20 },
                            },
                        }}
                        pageSizeOptions={[20, 50, 100]}
                        disableRowSelectionOnClick
                        showToolbar
                        rows={rows}
                        columns={columns}
                        getRowId={(row) => (row.started_at || "") + (row.pipeline_name || Math.random())}
                        slots={{
                            toolbar: GridToolbar,
                        }}
                    />
                </Box>
            </Paper>
        </Stack>
    );
}
