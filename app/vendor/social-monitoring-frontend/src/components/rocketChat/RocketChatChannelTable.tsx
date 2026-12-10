import { TargetTabsBar, useTargetEnhancements } from "../common/TargetEnhancements";
import { useQuery } from "@tanstack/react-query";

import { Box, IconButton, Switch, Tooltip } from "@mui/material";
import EditRoundedIcon from "@mui/icons-material/EditRounded";
import DeleteRoundedIcon from "@mui/icons-material/DeleteRounded";
import { DataGrid, GridToolbar, type GridColDef } from "@mui/x-data-grid";

import { getRocketChatChannels } from "../../services/rocketChat";
import type { RocketChatChannel } from "../../types/rocketChat";
import { targetStatsColumns } from "../common/targetStatsColumns";

interface Props {
    onEdit: (row: RocketChatChannel) => void;
    onDelete: (row: RocketChatChannel) => void;
    onToggle: (row: RocketChatChannel) => void;
}

export default function RocketChatChannelTable({ onEdit, onDelete, onToggle }: Props) {
    const { data, isLoading } = useQuery<RocketChatChannel[]>({
        queryKey: ["rocket-chat-channels"],
        queryFn: getRocketChatChannels,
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
        platform: "rocketchat",
        targetType: "channel",
        postViewerPlatform: "rocketchat",
        postViewerFilterField: "channels",
        rows: (data ?? []) as any[],
        getTargetValue: (row: any) => String(row.name ?? ""),
    });


    const columns: GridColDef<RocketChatChannel>[] = [
        favoriteColumn,
        { field: "name", headerName: "Channel", flex: 1.4, minWidth: 180 },
        { field: "channel_id", headerName: "Channel ID", flex: 1.6, minWidth: 180 },
        ...(targetStatsColumns("account") as GridColDef<RocketChatChannel>[]),
        {
            field: "enabled",
            headerName: "Enabled",
            flex: 0.8, minWidth: 100,
            sortable: false,
            renderCell: ({ row }) => (
                <Switch size="small" checked={row.enabled} onChange={() => onToggle(row)} />
            ),
        },
        addedByColumn,
        postViewerColumn,
        {
            field: "actions",
            headerName: "Actions",
            flex: 0.9, minWidth: 100,
            sortable: false,
            filterable: false,
            align: "right",
            headerAlign: "right",
            renderCell: ({ row }) => (
                <>
                    <Tooltip title="Edit">
                        <IconButton size="small" onClick={() => onEdit(row)}>
                            <EditRoundedIcon fontSize="small" />
                        </IconButton>
                    </Tooltip>
                    <Tooltip title="Delete">
                        <IconButton size="small" color="error" onClick={() => onDelete(row)}>
                            <DeleteRoundedIcon fontSize="small" />
                        </IconButton>
                    </Tooltip>
                </>
            ),
        },
    ];

    return (
        <Box sx={{ height: 700, width: "100%" }}>
            <TargetTabsBar
                activeTab={activeTab}
                onTabChange={setActiveTab}
                totalCount={totalCount}
                favoriteCount={favoriteCount}
                itemLabel="Channels"
                onViewAllInPostViewer={openAllVisibleInPostViewer}
            />
            <DataGrid
                rows={visibleRows}
                columns={columns}
                loading={isLoading}
                getRowId={(row) => row.id}
                disableRowSelectionOnClick
                showToolbar
                slots={{ toolbar: GridToolbar }}
                initialState={{ pagination: { paginationModel: { pageSize: 25 } } }}
                pageSizeOptions={[25, 50, 100]}
            />
        </Box>
    );
}
