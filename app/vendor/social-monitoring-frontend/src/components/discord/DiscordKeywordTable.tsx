import { TargetTabsBar, useTargetEnhancements } from "../common/TargetEnhancements";
import { useQuery } from "@tanstack/react-query";

import { Box, Chip, IconButton, Switch, Tooltip } from "@mui/material";
import EditRoundedIcon from "@mui/icons-material/EditRounded";
import DeleteRoundedIcon from "@mui/icons-material/DeleteRounded";
import { DataGrid, GridToolbar, type GridColDef } from "@mui/x-data-grid";

import { getDiscordKeywords } from "../../services/discord";
import type { DiscordKeyword } from "../../types/discord";
import { targetStatsColumns } from "../common/targetStatsColumns";

interface Props {
    onEdit: (row: DiscordKeyword) => void;
    onDelete: (row: DiscordKeyword) => void;
    onToggle: (row: DiscordKeyword) => void;
}

export default function DiscordKeywordTable({ onEdit, onDelete, onToggle }: Props) {
    const { data, isLoading } = useQuery<DiscordKeyword[]>({
        queryKey: ["discord-keywords"],
        queryFn: getDiscordKeywords,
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
        platform: "discord",
        targetType: "keyword",
        postViewerPlatform: "discord",
        postViewerFilterField: "keywords",
        rows: (data ?? []) as any[],
        getTargetValue: (row: any) => String(row.keyword ?? ""),
    });


    const columns: GridColDef<DiscordKeyword>[] = [
        favoriteColumn,
        { field: "keyword", headerName: "Keyword", flex: 2, minWidth: 180 },
        {
            field: "group",
            headerName: "Category",
            flex: 1.2, minWidth: 120,
            renderCell: ({ value }) => <Chip size="small" variant="outlined" label={String(value)} />,
        },
        ...(targetStatsColumns("keyword") as GridColDef<DiscordKeyword>[]),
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
                itemLabel="Keywords"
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
