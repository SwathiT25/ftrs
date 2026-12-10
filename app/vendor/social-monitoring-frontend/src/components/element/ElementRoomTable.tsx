import { TargetTabsBar, useTargetEnhancements } from "../common/TargetEnhancements";
import { useQuery } from "@tanstack/react-query";

import { Box, Chip, IconButton, Switch, Tooltip } from "@mui/material";
import EditRoundedIcon from "@mui/icons-material/EditRounded";
import DeleteRoundedIcon from "@mui/icons-material/DeleteRounded";
import { DataGrid, GridToolbar, type GridColDef } from "@mui/x-data-grid";

import { getElementRooms } from "../../services/element";
import type { ElementRoom } from "../../types/element";
import { targetStatsColumns } from "../common/targetStatsColumns";

interface Props {
    onEdit: (row: ElementRoom) => void;
    onDelete: (row: ElementRoom) => void;
    onToggle: (row: ElementRoom) => void;
}

export default function ElementRoomTable({ onEdit, onDelete, onToggle }: Props) {
    const { data, isLoading } = useQuery<ElementRoom[]>({
        queryKey: ["element-rooms"],
        queryFn: getElementRooms,
        refetchInterval: 10000,          // pick up edits made to rooms.json
        refetchOnWindowFocus: true,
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
        platform: "element",
        targetType: "room",
        postViewerPlatform: "element",
        postViewerFilterField: "channels",
        rows: (data ?? []) as any[],
        getTargetValue: (row: any) => String(row.room_name ?? ""),
    });


    const columns: GridColDef<ElementRoom>[] = [
        favoriteColumn,
        { field: "room_name", headerName: "Room", flex: 1.4, minWidth: 180 },
        {
            field: "room_alias",
            headerName: "Alias",
            flex: 1.2, minWidth: 180,
            renderCell: ({ value }) =>
                value ? <Chip size="small" variant="outlined" label={String(value)} /> : null,
        },
        { field: "matrix_room_id", headerName: "Matrix room ID", flex: 1.8, minWidth: 180 },
        ...(targetStatsColumns("account") as GridColDef<ElementRoom>[]),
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
                itemLabel="Rooms"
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