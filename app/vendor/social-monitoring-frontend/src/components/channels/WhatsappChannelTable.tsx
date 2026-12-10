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

import { getChannels } from "../../services/whatsappChannels";
import type { WhatsappChannel } from "../../types/whatsapp";


import { targetStatsColumns } from "../common/targetStatsColumns";

interface Props {

    onEdit: (
        row: WhatsappChannel
    ) => void;

    onDelete: (
        row: WhatsappChannel
    ) => void;

    onToggle: (
        row: WhatsappChannel
    ) => void;

}


export default function WhatsappChannelTable({
        onEdit,
        onDelete,
        onToggle,
}: Props) {

    const {

        data: rows = [],

        isLoading,

    } = useQuery({

        queryKey: ["whatsapp-channels"],

        queryFn: getChannels,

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
        platform: "whatsapp",
        targetType: "channel",
        postViewerPlatform: "whatsapp",
        postViewerFilterField: "channels",
        rows: rows as any[],
        getTargetValue: (row: any) => String(row.name ?? ""),
    });


    const columns: GridColDef[] = [
        favoriteColumn,

        {

            field: "name",

            headerName: "Channel",

            flex: 3, minWidth: 180,

            renderCell: ({ value }) => (

                <strong>{value}</strong>

            ),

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
                itemLabel="Channels"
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

                            fileName: "whatsapp_channels",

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
