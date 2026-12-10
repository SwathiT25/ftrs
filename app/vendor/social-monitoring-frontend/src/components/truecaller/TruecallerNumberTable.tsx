import { TargetTabsBar, useTargetEnhancements } from "../common/TargetEnhancements";
import { useQuery } from "@tanstack/react-query";

import { Box, Chip, IconButton, Switch, Tooltip } from "@mui/material";
import EditRoundedIcon from "@mui/icons-material/EditRounded";
import DeleteRoundedIcon from "@mui/icons-material/DeleteRounded";
import { DataGrid, GridToolbar, type GridColDef } from "@mui/x-data-grid";

import { getTruecallerNumbers } from "../../services/truecaller";
import type { TruecallerNumber } from "../../types/truecaller";

interface Props {
    onEdit: (row: TruecallerNumber) => void;
    onDelete: (row: TruecallerNumber) => void;
    onToggle: (row: TruecallerNumber) => void;
}

export default function TruecallerNumberTable({ onEdit, onDelete, onToggle }: Props) {
    const { data, isLoading } = useQuery<TruecallerNumber[]>({
        queryKey: ["truecaller-numbers"],
        queryFn: getTruecallerNumbers,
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
        platform: "truecaller",
        targetType: "number",
        postViewerPlatform: "truecaller",
        postViewerFilterField: "numbers",
        rows: (data ?? []) as any[],
        getTargetValue: (row: any) => String(row.number ?? ""),
    });


    const columns: GridColDef<TruecallerNumber>[] = [
        favoriteColumn,
        { field: "number", headerName: "Phone number", flex: 1.6, minWidth: 180 },
        { field: "country", headerName: "Country", flex: 1.2 },
        { field: "carrier", headerName: "Carrier", flex: 1 },
        { field: "line_type", headerName: "Line type", flex: 1.2 },
        {
            field: "valid",
            headerName: "Valid",
            flex: 0.6,
            renderCell: ({ value }) => (
                <Chip
                    size="small"
                    color={value ? "success" : "warning"}
                    variant="outlined"
                    label={value ? "Valid" : "Unverified"}
                />
            ),
        },
        {
            field: "group",
            headerName: "Category",
            flex: 1, minWidth: 120,
            renderCell: ({ value }) => <Chip size="small" variant="outlined" label={String(value)} />,
        },
        {
            field: "enabled",
            headerName: "Enabled",
            flex: 0.7, minWidth: 100,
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
            flex: 0.8, minWidth: 100,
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
                itemLabel="Phone Numbers"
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
