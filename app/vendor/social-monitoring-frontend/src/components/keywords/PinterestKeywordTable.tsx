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
import ActionMenu from "../common/ActionMenu/ActionMenu";

import { getKeywords } from "../../services/pinterestKeywords";

import type { PinterestKeyword } from "../../types/pinterestPipeline";


import { targetStatsColumns } from "../common/targetStatsColumns";

interface Props {

    onEdit: (

        row: PinterestKeyword

    ) => void;

    onDelete: (

        row: PinterestKeyword

    ) => void;

    onToggle: (

        row: PinterestKeyword

    ) => void;

}


export default function PinterestKeywordTable({
        onEdit,
        onDelete,
        onToggle,
}: Props) {

    const {

        data: rows = [],

        isLoading,

    } = useQuery({

        queryKey: ["pinterest-keywords"],

        queryFn: getKeywords,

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
        platform: "pinterest",
        targetType: "keyword",
        postViewerPlatform: "pinterest",
        postViewerFilterField: "keywords",
        rows: rows as any[],
        getTargetValue: (row: any) => String(row.keyword ?? ""),
    });


    const columns: GridColDef[] = [
        favoriteColumn,

        {

            field: "keyword",

            headerName: "Keyword",

            flex: 5, minWidth: 180,

            renderCell: ({ value }) => (

                <strong>{value}</strong>

            ),

        },

        ...targetStatsColumns("keyword"),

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

            sortable: false,

            filterable: false,

            width: 80,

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
                itemLabel="Keywords"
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

                            fileName: "pinterest_keywords",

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
