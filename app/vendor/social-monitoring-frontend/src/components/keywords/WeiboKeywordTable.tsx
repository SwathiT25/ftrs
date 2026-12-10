import { TargetTabsBar, useTargetEnhancements } from "../common/TargetEnhancements";
import { useQuery } from "@tanstack/react-query";

import { Alert, Box, Chip, Switch } from "@mui/material";

import {
    DataGrid,
    GridToolbar,
    type GridColDef,
} from "@mui/x-data-grid";

import ActionMenu from "../common/ActionMenu/ActionMenu";

import { getKeywords } from "../../services/weiboKeywords";

import type { Keyword } from "../../types/keyword";
import { targetStatsColumns } from "../common/targetStatsColumns";

interface Props {
    onEdit: (row: Keyword) => void;
    onDelete: (row: Keyword) => void;
    onToggle: (row: Keyword) => void;
}

function describeError(error: unknown): string {
    const err = error as {
        message?: string;
        config?: { baseURL?: string; url?: string };
        response?: { status?: number; data?: { detail?: string } };
    };

    const status = err?.response?.status;
    const detail = err?.response?.data?.detail;
    const url = `${err?.config?.baseURL ?? ""}${err?.config?.url ?? ""}`;

    return [
        status ? `HTTP ${status}` : err?.message ?? "Request failed",
        detail,
        url && `URL: ${url}`,
    ]
        .filter(Boolean)
        .join(" | ");
}

export default function WeiboKeywordTable({
    onEdit,
    onDelete,
    onToggle,
}: Props) {
    const {
        data: rows = [],
        isLoading,
        isError,
        error,
    } = useQuery({
        queryKey: ["weibo-keywords"],
        queryFn: getKeywords,
        retry: false,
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
        platform: "weibo",
        targetType: "keyword",
        postViewerPlatform: "weibo",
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
            renderCell: ({ value }) => <strong>{value}</strong>,
        },
        ...targetStatsColumns("keyword"),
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
        <Box sx={{ width: "100%" }}>
            {isError && (
                <Alert severity="error" sx={{ mb: 2 }}>
                    Could not load Weibo keywords: {describeError(error)}
                </Alert>
            )}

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
                    loading={isLoading}
                    rows={visibleRows}
                    columns={columns}
                    getRowId={(row) => row.id}
                    showToolbar
                    density="comfortable"
                    sx={{
                        border: 0,
                        "& .MuiDataGrid-columnHeaders": {
                            fontWeight: 700,
                        },
                    }}
                    slots={{
                        toolbar: GridToolbar,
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
        </Box>
    );
}