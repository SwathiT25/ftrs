import { TargetTabsBar, useTargetEnhancements } from "../common/TargetEnhancements";
import { useQuery } from "@tanstack/react-query";

import { Box, Chip, IconButton, Switch, Tooltip } from "@mui/material";
import EditRoundedIcon from "@mui/icons-material/EditRounded";
import DeleteRoundedIcon from "@mui/icons-material/DeleteRounded";
import { DataGrid, GridToolbar, type GridColDef } from "@mui/x-data-grid";

import { getBaiduVideoKeywords } from "../../services/baiduVideo";
import { targetStatsColumns } from "../common/targetStatsColumns";
import type { BaiduVideoKeyword } from "../../types/baiduVideo";

interface Props {
    onEdit: (row: BaiduVideoKeyword) => void;
    onDelete: (row: BaiduVideoKeyword) => void;
    onToggle: (row: BaiduVideoKeyword) => void;
}

export default function BaiduVideoKeywordTable({ onEdit, onDelete, onToggle }: Props) {
    const { data, isLoading } = useQuery<BaiduVideoKeyword[]>({
        queryKey: ["baidu-video-keywords"],
        queryFn: getBaiduVideoKeywords,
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
        platform: "baidu_video",
        targetType: "keyword",
        postViewerPlatform: "baidu",
        postViewerFilterField: "keywords",
        rows: (data ?? []) as any[],
        getTargetValue: (row: any) => String(row.keyword ?? ""),
    });


    const columns: GridColDef<BaiduVideoKeyword>[] = [
        favoriteColumn,
        { field: "keyword", headerName: "Keyword", flex: 2, minWidth: 180 },
        {
            field: "group",
            headerName: "Category",
            flex: 1.2, minWidth: 120,
            renderCell: ({ value }) => <Chip size="small" variant="outlined" label={String(value)} />,
        },
        ...targetStatsColumns("keyword"),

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
