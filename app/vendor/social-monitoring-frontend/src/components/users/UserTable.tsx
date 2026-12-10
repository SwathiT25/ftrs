import { formatDate } from "../../utils/dateTime";
import {
    useQuery,
} from "@tanstack/react-query";

import {
    Box,
    Chip,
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
import LockResetRoundedIcon from "@mui/icons-material/LockResetRounded";

import { getUsers } from "../../services/users";
import type { User } from "../../types/user";

interface Props {

    currentUserId?: number;

    onEdit: (
        row: User
    ) => void;

    onResetPassword: (
        row: User
    ) => void;

    onToggleActive: (
        row: User
    ) => void;

}

export default function UserTable({

    currentUserId,
    onEdit,
    onResetPassword,
    onToggleActive,

}: Props) {

    const {

        data: rows = [],

        isLoading,

    } = useQuery({

        queryKey: ["users"],

        queryFn: getUsers,

    });

    const columns: GridColDef[] = [

        {

            field: "name",

            headerName: "Name",

            flex: 1.5,

            renderCell: ({ value }) => (

                <strong>{value}</strong>

            ),

        },

        {

            field: "email",

            headerName: "Email",

            flex: 2,

        },

        {

            field: "role",

            headerName: "Role",

            width: 110,

            renderCell: ({ value }) => (

                <Chip

                    size="small"

                    label={value}

                    color={

                        value === "admin"

                            ? "primary"

                            : "default"

                    }

                />

            ),

        },

        {

            field: "is_active",

            headerName: "Active",

            width: 100,

            sortable: false,

            renderCell: (params) => (

                <Switch

                    checked={params.row.is_active}

                    disabled={params.row.id === currentUserId}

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

                    <Tooltip title="Reset Password">

                        <IconButton
                            size="small"
                            onClick={() => onResetPassword(params.row)}
                        >

                            <LockResetRoundedIcon fontSize="small" />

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

                            fileName: "users",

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
