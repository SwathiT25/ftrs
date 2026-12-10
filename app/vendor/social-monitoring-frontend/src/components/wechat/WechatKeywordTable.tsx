import { TargetTabsBar, useTargetEnhancements } from "../common/TargetEnhancements";
import { useQuery } from "@tanstack/react-query";
import { Box, IconButton, Switch, Tooltip } from "@mui/material";
import EditRoundedIcon from "@mui/icons-material/EditRounded";
import DeleteRoundedIcon from "@mui/icons-material/DeleteRounded";
import { DataGrid, GridToolbar, type GridColDef } from "@mui/x-data-grid";

import { getWechatKeywords } from "../../services/wechat";
import type { WechatKeyword } from "../../types/wechat";
import { targetStatsColumns } from "../common/targetStatsColumns";

interface Props {
    onEdit: (row: WechatKeyword) => void;
    onDelete: (row: WechatKeyword) => void;
    onToggle: (row: WechatKeyword) => void;
}

export default function WechatKeywordTable({ onEdit, onDelete, onToggle }: Props) {
    const { data, isLoading } = useQuery<WechatKeyword[]>({
        queryKey: ["wechat-keywords"],
        queryFn: getWechatKeywords,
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
        platform: "wechat",
        targetType: "keyword",
        postViewerPlatform: "wechat",
        postViewerFilterField: "keywords",
        rows: (data ?? []) as any[],
        getTargetValue: (row: any) => String(row.keyword ?? ""),
    });


    const columns: GridColDef<WechatKeyword>[] = [
        favoriteColumn,
        { field: "keyword", headerName: "Keyword", flex: 2, minWidth: 180 },
        ...(targetStatsColumns("keyword") as GridColDef<WechatKeyword>[]),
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
