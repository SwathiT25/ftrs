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

import { getChannels } from "../../services/channels";
import type { Channel } from "../../types/channel";


import { targetStatsColumns } from "../common/targetStatsColumns";

// Generic over the row type: this table is shared by YouTube (Channel ID is
// optional) and Telegram (always has one), and each page gets its own rows
// back in the callbacks.
interface Props<T extends Channel> {
    onEdit: (row: T) => void;
    onDelete: (row: T) => void;
    onToggle: (row: T) => void;
    queryKey?: string[];
    queryFn?: () => Promise<T[]>;
    csvFileName?: string;
}


export default function ChannelTable<T extends Channel = Channel>({
        onEdit,
        onDelete,
        onToggle,
        queryKey = ["channels"],
        queryFn = getChannels as unknown as () => Promise<T[]>,
        csvFileName = "youtube_channels",
}: Props<T>) {

    const { data: rows = [], isLoading } = useQuery({
        queryKey,
        queryFn,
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
        platform: csvFileName.includes("telegram") ? "telegram" : "youtube",
        targetType: "channel",
        postViewerPlatform: csvFileName.includes("telegram") ? "telegram" : "youtube",
        postViewerFilterField: "channels",
        rows: rows as any[],
        getTargetValue: (row: any) => String(row.name ?? ""),
    });


    const columns: GridColDef[] = [
        favoriteColumn,
        {
            field: "name",
            headerName: "Channel",
            flex: 2, minWidth: 180,
            renderCell: ({ value }) => <strong>{value}</strong>,
        },
        {
            field: "channel_id",
            headerName: "Channel ID",
            flex: 2, minWidth: 180,
            valueFormatter: (value) => value || "\u2014",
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
                    label={params.row.enabled ? "Active" : "Disabled"}
                    color={params.row.enabled ? "success" : "default"}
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
                    onChange={() => onToggle(params.row)}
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
                loading={isLoading}
                rows={visibleRows}
                columns={columns}
                getRowId={(row) => row.id}
                showToolbar
                density="compact"
                sx={{
                    border: 0,
                    "& .MuiDataGrid-columnHeaders": { fontWeight: 700 },
                }}
                slots={{ toolbar: GridToolbar }}
                slotProps={{
                    toolbar: {
                        csvOptions: { fileName: csvFileName },
                        showQuickFilter: true,
                    },
                }}
                pageSizeOptions={[25, 50, 100]}
                initialState={{
                    pagination: { paginationModel: { pageSize: 25 } },
                }}
                disableRowSelectionOnClick
            />
        </Box>
    );
}