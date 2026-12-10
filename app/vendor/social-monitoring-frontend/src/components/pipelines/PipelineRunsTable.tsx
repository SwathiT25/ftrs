import { formatDateTime } from "../../utils/dateTime";
import { useQuery } from "@tanstack/react-query";

import {
    Box,
    Chip
} from "@mui/material";

import {
    DataGrid,
    GridToolbar,
    type GridColDef,
} from "@mui/x-data-grid";

import { getPipelineRuns } from "../../services/system";

//import type { PipelineRun } from "../../types/pipelineRun";


const columns: GridColDef[] = [

    {
        field: "pipeline_name",
        headerName: "Pipeline",
        flex: 1.5,
        minWidth: 170,

        valueFormatter: (value) =>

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

            return (

                <Chip

                    size="small"

                    label={status.replaceAll("_", " ")}

                    color={
                        status === "SUCCESS"
                            ? "success"
                            : status === "PARTIAL_SUCCESS"
                            ? "warning"
                            : status === "RUNNING"
                            ? "info"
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
        field: "duration_seconds",
        headerName: "Duration",
        flex: 1,
        minWidth: 84,
        align: "right",
        headerAlign: "right",

        valueFormatter: (value) => `${value} sec`,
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

export default function PipelineRunsTable() {

    const { data: rows = [], isLoading } = useQuery<any[]>({
        queryKey: ["pipeline-runs"],
        queryFn: getPipelineRuns,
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

                getRowId={(row) => row.started_at + row.pipeline_name}
                slots={{
                    toolbar: GridToolbar,
                }}

            />

        </Box>

    );

}