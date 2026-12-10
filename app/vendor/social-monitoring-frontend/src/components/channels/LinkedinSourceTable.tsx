import { TargetTabsBar, useTargetEnhancements } from "../common/TargetEnhancements";
import {
    useQuery,
} from "@tanstack/react-query";

import {
    Box,
    Chip,
    Switch,
} from "@mui/material";

import {
    DataGrid,
    GridToolbar,
    type GridColDef,
} from "@mui/x-data-grid";
import ActionMenu from "../../components/common/ActionMenu/ActionMenu";

import { getSources } from "../../services/linkedinSources";
import type { LinkedinSource  } from "../../types/linkedinPipeline";


import { targetStatsColumns } from "../common/targetStatsColumns";

interface Props {

    onEdit: (
        row: LinkedinSource
    ) => void;

    onDelete: (
        row: LinkedinSource
    ) => void;

    onToggle: (
        row: LinkedinSource
    ) => void;

}


export default function LinkedinSourceTable({
        onEdit,
        onDelete,
        onToggle,
}: Props) {

    const {

        data: rows = [],

        isLoading,

    } = useQuery({

        queryKey: ["linkedin-sources"],

        queryFn: getSources,

    });
    const {
        activeTab,
        setActiveTab,
        visibleRows,
        totalCount,
        favoriteCount,
        openAllVisibleInPostViewer,
        favoriteColumn,
        addedByColumn,
        postViewerColumn,
    } = useTargetEnhancements({
        platform: "linkedin",
        targetType: "source",
        postViewerPlatform: "linkedin",
        postViewerFilterField: "handles",
        rows: rows as any[],
        getTargetValue: (row: any) => String(row.name ?? ""),
    });


    const columns: GridColDef[] = [
        favoriteColumn,

        {

            field: "name",

            headerName: "Source",

            flex: 2, minWidth: 180,

            renderCell: ({ value }) => (

                <strong>{value}</strong>

            ),

        },

        {

            field: "url",

            headerName: "URL",

            flex: 3, minWidth: 220,

        },

        ...targetStatsColumns("account"),

        {

            field: "status",

            headerName: "Status",

            width: 120,

            renderCell: (params) => (

                <Chip

                    size="small"

                    label={

                        params.row.enabled

                            ? "Active"

                            : "Disabled"

                    }

                    color={

                        params.row.enabled

                            ? "success"

                            : "default"

                    }

                />

            ),

        },

        {

            field: "toggle",

            headerName: "Enabled",

            width: 120,

            sortable: false,

            renderCell: (params) => (

                <Switch

                    checked={params.row.enabled}

                    onChange={() =>

                        onToggle(params.row)

                    }

                />

            ),

        },

        addedByColumn,
        postViewerColumn,
        {

            field: "actions",

            headerName: "Actions",

            width: 80,

            sortable: false,

            filterable: false,

            renderCell: (params) => (

                <ActionMenu

                    onEdit={() => onEdit(params.row)}

                    onDelete={() => onDelete(params.row)}

                />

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

            <TargetTabsBar
                activeTab={activeTab}
                onTabChange={setActiveTab}
                totalCount={totalCount}
                favoriteCount={favoriteCount}
                itemLabel="Sources"
                onViewAllInPostViewer={openAllVisibleInPostViewer}
            />
            <DataGrid
                loading={isLoading}

                rows={visibleRows}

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

                            fileName: "linkedin_sources",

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