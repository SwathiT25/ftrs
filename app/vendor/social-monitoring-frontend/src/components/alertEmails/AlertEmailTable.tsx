import { formatDate } from "../../utils/dateTime";
import {
    useQuery,
} from "@tanstack/react-query";

import {
    Box,
    IconButton,
    Switch,
    Tooltip,
} from "@mui/material";

import {
    DataGrid,
    GridToolbar,
    type GridColDef,
} from "@mui/x-data-grid";

import EditRoundedIcon from "@mui/icons-material/EditRounded";
import DeleteRoundedIcon from "@mui/icons-material/DeleteRounded";

import { getAlertEmails } from "../../services/alertEmails";
import type { AlertEmail } from "../../types/alertEmail";

interface Props {

    onEdit: (
        row: AlertEmail
    ) => void;

    onDelete: (
        row: AlertEmail
    ) => void;

    onToggleActive: (
        row: AlertEmail
    ) => void;

}

export default function AlertEmailTable({

    onEdit,
    onDelete,
    onToggleActive,

}: Props) {

    const {

        data: rows = [],

        isLoading,

    } = useQuery({

        queryKey: ["alert-emails"],

        queryFn: getAlertEmails,

    });

    const columns: GridColDef[] = [

        {

            field: "email",

            headerName: "Email",

            flex: 2,

            renderCell: ({ value }) => (

                <strong>{value}</strong>

            ),

        },

        {

            field: "label",

            headerName: "Label",

            flex: 1.5,

            valueFormatter: (value) =>

                value ? value : "—",

        },

        {

            field: "is_active",

            headerName: "Active",

            width: 100,

            sortable: false,

            renderCell: (params) => (

                <Switch

                    checked={params.row.is_active}

                    onChange={() =>

                        onToggleActive(params.row)

                    }

                />

            ),

        },

        {

            field: "created_at",

            headerName: "Created",

            flex: 1.2,

            valueFormatter: (value) =>

                formatDate(value, "utc"),

        },

        {

            field: "actions",

            headerName: "Actions",

            width: 100,

            sortable: false,

            filterable: false,

            renderCell: (params) => (

                <>

                    <Tooltip title="Edit">

                        <IconButton
                            size="small"
                            onClick={() => onEdit(params.row)}
                        >

                            <EditRoundedIcon fontSize="small" />

                        </IconButton>

                    </Tooltip>

                    <Tooltip title="Delete">

                        <IconButton
                            size="small"
                            onClick={() => onDelete(params.row)}
                        >

                            <DeleteRoundedIcon fontSize="small" />

                        </IconButton>

                    </Tooltip>

                </>

            ),

        },

    ];

    return (

        <Box
            sx={{
                height: 700,
                width: "100%",
            }}
        >

            <DataGrid
                loading={isLoading}

                rows={rows}

                columns={columns}

                getRowId={(row) => row.id}

                showToolbar

                density="compact"

                sx={{

                    border: 0,

                    "& .MuiDataGrid-columnHeaders": {

                        fontWeight: 700,

                    },

                }}

                slots={{
                    toolbar: GridToolbar,
                }}

                slotProps={{

                    toolbar: {

                        csvOptions: {

                            fileName: "alert-emails",

                        },

                        showQuickFilter: true,

                    },

                }}

                pageSizeOptions={[25, 50, 100]}

                initialState={{
                    pagination: {
                        paginationModel: {
                            pageSize: 25,
                        },
                    },
                }}

                disableRowSelectionOnClick

            />

        </Box>

    );

}
