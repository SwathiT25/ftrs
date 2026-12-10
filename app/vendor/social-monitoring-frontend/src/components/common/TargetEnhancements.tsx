import { useMemo, useState, useCallback, useEffect, useRef } from "react";
import { useNavigate } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
    Box,
    Button,
    Chip,
    IconButton,
    Stack,
    Tab,
    Tabs,
    Tooltip,
} from "@mui/material";
import StarRoundedIcon from "@mui/icons-material/StarRounded";
import StarBorderRoundedIcon from "@mui/icons-material/StarBorderRounded";
import OpenInNewRoundedIcon from "@mui/icons-material/OpenInNewRounded";
import DynamicFeedRoundedIcon from "@mui/icons-material/DynamicFeedRounded";
import PersonOutlineRoundedIcon from "@mui/icons-material/PersonOutlineRounded";
import type { GridColDef } from "@mui/x-data-grid";

import {
    buildPostViewerUrl,
    getTargetMetadata,
    normalizeTargetKey,
    toggleTargetFavorite,
    type PostViewerFilterField,
    type TargetMetadataResponse,
} from "../../services/targetMetadata";

export type TargetTabValue = "all" | "favorites";

export interface UseTargetEnhancementsOptions<T> {
    /** Metadata platform identifier (e.g. "youtube", "twitter", "baidu_tieba") */
    platform: string;
    /** Metadata target type (e.g. "keyword", "channel", "profile", "hashtag", "source", "room", "number") */
    targetType: string;
    /** Post Viewer logical platform key (e.g. "youtube", "twitter", "baidu") */
    postViewerPlatform: string;
    /** Which Post Viewer filter array to populate on redirect */
    postViewerFilterField: PostViewerFilterField;
    /** All table rows */
    rows: T[];
    /** Extracts the target value (keyword / channel / handle / number) from a row */
    getTargetValue: (row: T) => string;
    /** Optional override for the value passed to Post Viewer (defaults to getTargetValue) */
    getPostViewerValue?: (row: T) => string;
}

export function useTargetEnhancements<T>({
    platform,
    targetType,
    postViewerPlatform,
    postViewerFilterField,
    rows,
    getTargetValue,
    getPostViewerValue,
}: UseTargetEnhancementsOptions<T>) {
    const navigate = useNavigate();
    const queryClient = useQueryClient();
    const [activeTab, setActiveTab] = useState<TargetTabValue>("all");

    const metaQueryKey = useMemo(
        () => ["target-meta", platform, targetType] as const,
        [platform, targetType],
    );

    const { data: meta } = useQuery<TargetMetadataResponse>({
        queryKey: metaQueryKey,
        queryFn: () => getTargetMetadata(platform, targetType),
        staleTime: 15_000,
    });

    // Whenever the underlying table rows change count (e.g. after adding/deleting an item),
    // refresh user favorites and creator attribution immediately.
    const prevRowCountRef = useRef<number>(rows.length);
    useEffect(() => {
        if (prevRowCountRef.current !== rows.length) {
            prevRowCountRef.current = rows.length;
            void queryClient.invalidateQueries({ queryKey: metaQueryKey });
        }
    }, [rows.length, metaQueryKey, queryClient]);

    const favoriteSet = useMemo(
        () => new Set((meta?.favorites ?? []).map((k) => normalizeTargetKey(k))),
        [meta?.favorites],
    );

    const creatorsMap = useMemo(
        () => meta?.creators ?? {},
        [meta?.creators],
    );

    const isFavorite = useCallback(
        (row: T) => favoriteSet.has(normalizeTargetKey(getTargetValue(row))),
        [favoriteSet, getTargetValue],
    );

    const getAddedBy = useCallback(
        (row: T) => {
            const key = normalizeTargetKey(getTargetValue(row));
            return creatorsMap[key] || "Admin";
        },
        [creatorsMap, getTargetValue],
    );

    const favoriteRows = useMemo(
        () => rows.filter((r) => isFavorite(r)),
        [rows, isFavorite],
    );

    const visibleRows = activeTab === "favorites" ? favoriteRows : rows;

    const handleToggleFavorite = useCallback(
        async (row: T) => {
            const rawVal = getTargetValue(row);
            const normKey = normalizeTargetKey(rawVal);
            if (!normKey) return;

            // Optimistic UI update
            queryClient.setQueryData<TargetMetadataResponse>(metaQueryKey, (prev) => {
                const currentFavs = prev?.favorites ?? [];
                const exists = currentFavs.some((k) => normalizeTargetKey(k) === normKey);
                const nextFavs = exists
                    ? currentFavs.filter((k) => normalizeTargetKey(k) !== normKey)
                    : [normKey, ...currentFavs];
                return {
                    platform,
                    target_type: targetType,
                    favorites: nextFavs,
                    creators: prev?.creators ?? {},
                };
            });

            try {
                await toggleTargetFavorite(platform, targetType, rawVal);
            } finally {
                await queryClient.invalidateQueries({ queryKey: metaQueryKey });
            }
        },
        [getTargetValue, metaQueryKey, platform, queryClient, targetType],
    );

    const openSingleInPostViewer = useCallback(
        (row: T) => {
            const val = (getPostViewerValue ? getPostViewerValue(row) : getTargetValue(row)).trim();
            if (!val) return;
            navigate(
                buildPostViewerUrl({
                    platform: postViewerPlatform,
                    filterField: postViewerFilterField,
                    values: [val],
                }),
            );
        },
        [getPostViewerValue, getTargetValue, navigate, postViewerFilterField, postViewerPlatform],
    );

    const openAllVisibleInPostViewer = useCallback(() => {
        const vals = visibleRows
            .map((r) => (getPostViewerValue ? getPostViewerValue(r) : getTargetValue(r)).trim())
            .filter(Boolean);
        if (vals.length === 0) return;
        navigate(
            buildPostViewerUrl({
                platform: postViewerPlatform,
                filterField: postViewerFilterField,
                values: vals,
            }),
        );
    }, [getPostViewerValue, getTargetValue, navigate, postViewerFilterField, postViewerPlatform, visibleRows]);

    const favoriteColumn: GridColDef = useMemo(
        () => ({
            field: "__favorite",
            headerName: "Fav",
            width: 68,
            align: "center",
            headerAlign: "center",
            sortable: false,
            filterable: false,
            renderCell: (params) => {
                const fav = isFavorite(params.row as T);
                return (
                    <Tooltip title={fav ? "Remove from My Favorites" : "Add to My Favorites"}>
                        <IconButton
                            size="small"
                            onClick={(e) => {
                                e.stopPropagation();
                                void handleToggleFavorite(params.row as T);
                            }}
                            sx={{
                                color: fav ? "#f59e0b" : "text.disabled",
                                "&:hover": { color: "#f59e0b" },
                            }}
                        >
                            {fav ? <StarRoundedIcon fontSize="small" /> : <StarBorderRoundedIcon fontSize="small" />}
                        </IconButton>
                    </Tooltip>
                );
            },
        }),
        [handleToggleFavorite, isFavorite],
    );

    const addedByColumn: GridColDef = useMemo(
        () => ({
            field: "__added_by",
            headerName: "Added By",
            width: 145,
            valueGetter: (_value, row) => getAddedBy(row as T),
            renderCell: (params) => {
                const name = getAddedBy(params.row as T);
                const isAdmin = name.toLowerCase() === "admin";
                return (
                    <Chip
                        size="small"
                        icon={<PersonOutlineRoundedIcon sx={{ fontSize: "14px !important" }} />}
                        label={name}
                        variant={isAdmin ? "outlined" : "filled"}
                        color={isAdmin ? "default" : "primary"}
                        sx={{
                            fontSize: "0.75rem",
                            height: 24,
                            maxWidth: "100%",
                        }}
                    />
                );
            },
        }),
        [getAddedBy],
    );

    const postViewerColumn: GridColDef = useMemo(
        () => ({
            field: "__post_viewer",
            headerName: "Posts",
            width: 132,
            sortable: false,
            filterable: false,
            align: "center",
            headerAlign: "center",
            renderCell: (params) => (
                <Tooltip title="Open in Post Viewer filtered to this item">
                    <Button
                        size="small"
                        variant="text"
                        endIcon={<OpenInNewRoundedIcon sx={{ fontSize: "14px !important" }} />}
                        onClick={(e) => {
                            e.stopPropagation();
                            openSingleInPostViewer(params.row as T);
                        }}
                        sx={{
                            textTransform: "none",
                            fontWeight: 600,
                            fontSize: "0.78rem",
                            px: 1,
                            minWidth: 0,
                        }}
                    >
                        View Posts
                    </Button>
                </Tooltip>
            ),
        }),
        [openSingleInPostViewer],
    );

    return {
        activeTab,
        setActiveTab,
        visibleRows,
        totalCount: rows.length,
        favoriteCount: favoriteRows.length,
        isFavorite,
        getAddedBy,
        handleToggleFavorite,
        openSingleInPostViewer,
        openAllVisibleInPostViewer,
        favoriteColumn,
        addedByColumn,
        postViewerColumn,
    };
}

interface TargetTabsBarProps {
    activeTab: TargetTabValue;
    onTabChange: (tab: TargetTabValue) => void;
    totalCount: number;
    favoriteCount: number;
    itemLabel: string;
    onViewAllInPostViewer: () => void;
}

export function TargetTabsBar({
    activeTab,
    onTabChange,
    totalCount,
    favoriteCount,
    itemLabel,
    onViewAllInPostViewer,
}: TargetTabsBarProps) {
    const activeCount = activeTab === "favorites" ? favoriteCount : totalCount;
    const buttonLabel =
        activeTab === "favorites"
            ? `View All Favorites in Post Viewer (${favoriteCount})`
            : `View All ${itemLabel} in Post Viewer (${totalCount})`;

    return (
        <Stack
            direction={{ xs: "column", sm: "row" }}
            spacing={1.5}
            sx={{
                alignItems: { xs: "stretch", sm: "center" },
                justifyContent: "space-between",
                mb: 1.5,
                pb: 0.5,
                borderBottom: 1,
                borderColor: "divider",
            }}
        >
            <Tabs
                value={activeTab}
                onChange={(_e, val: TargetTabValue) => onTabChange(val)}
                sx={{ minHeight: 40 }}
            >
                <Tab
                    value="all"
                    label={`All ${itemLabel} (${totalCount})`}
                    sx={{ minHeight: 40, textTransform: "none", fontWeight: 600 }}
                />
                <Tab
                    value="favorites"
                    icon={<StarRoundedIcon sx={{ fontSize: 18, color: "#f59e0b" }} />}
                    iconPosition="start"
                    label={`My Favorites (${favoriteCount})`}
                    sx={{ minHeight: 40, textTransform: "none", fontWeight: 600 }}
                />
            </Tabs>

            <Box sx={{ display: "flex", alignItems: "center", justifyContent: "flex-end" }}>
                <Tooltip
                    title={
                        activeCount === 0
                            ? "No items available to filter in Post Viewer"
                            : "Redirect to Post Viewer filtered to all items in this tab"
                    }
                >
                    <span>
                        <Button
                            size="small"
                            variant="outlined"
                            color="primary"
                            disabled={activeCount === 0}
                            startIcon={<DynamicFeedRoundedIcon fontSize="small" />}
                            endIcon={<OpenInNewRoundedIcon sx={{ fontSize: "15px !important" }} />}
                            onClick={onViewAllInPostViewer}
                            sx={{ textTransform: "none", fontWeight: 600 }}
                        >
                            {buttonLabel}
                        </Button>
                    </span>
                </Tooltip>
            </Box>
        </Stack>
    );
}
