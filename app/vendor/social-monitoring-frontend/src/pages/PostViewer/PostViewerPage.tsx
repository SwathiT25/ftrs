import { useState, useEffect, useMemo, useCallback, useRef } from "react";
import { useSearchParams } from "react-router-dom";
import DateInputDDMMYYYY from "../../components/common/DateInputDDMMYYYY";
import { formatDateTime } from "../../utils/dateTime";
import {
    Box,
    Card,
    CardContent,
    Typography,
    TextField,
    Button,
    Chip,
    Pagination,
    CircularProgress,
    LinearProgress,
    Alert,
    Dialog,
    DialogTitle,
    DialogContent,
    DialogActions,
    IconButton,
    Tooltip,
    Autocomplete,
    Checkbox,
    MenuItem,
    Select,
    FormControl,
    InputLabel,
} from "@mui/material";
import {
    FilterList,
    Search,
    Refresh,
    Edit as EditIcon,
    OpenInNew,
    ThumbUp,
    Repeat,
    ChatBubbleOutlined,
    Visibility,
    Clear,
    CalendarMonth,
    Language as LanguageIcon,
    Person,
    Tag,
    Forum,
    Phone,
} from "@mui/icons-material";
import {
    getPlatforms,
    getOptions,
    queryPosts,
    updateTranslation,
    getYoutubeTranscript,
} from "../../services/postViewer";
import PostComments from "./PostComments";
import type {
    PlatformInfo,
    PlatformOptions,
    PostItem,
} from "../../services/postViewer";

const REPLY_LABEL_TABLES = new Set([
    "twitter_posts",
    "x_posts",
    "mastodon_posts",
    "truthsocial_posts",
    "baidu_tieba_posts",
    "youtube_comments",
]);

const SECONDARY_TEXT_LABEL: Record<string, string> = {
    snapchat_posts: "CAPTION",
    whatsapp_posts: "CAPTION",
    youtube_videos: "DESCRIPTION",
    pinterest_posts: "DESCRIPTION",
    reddit_posts: "BODY",
    linkedin_posts: "POST TEXT",
    baidu_tieba_posts: "CONTENT",
    wechat_posts: "CONTENT",
};

const POST_CONTENT_SCROLL_SX = {
    maxHeight: { xs: 220, sm: 260, md: 300 },
    overflowY: "auto",
    pr: 1,
    "&::-webkit-scrollbar": { width: 6 },
    "&::-webkit-scrollbar-track": { bgcolor: "rgba(255, 255, 255, 0.03)", borderRadius: 3 },
    "&::-webkit-scrollbar-thumb": {
        bgcolor: "rgba(148, 163, 184, 0.35)",
        borderRadius: 3,
        "&:hover": { bgcolor: "rgba(148, 163, 184, 0.55)" },
    },
} as const;

const LANGUAGE_NAME_MAP: Record<string, string> = {
    hi: "Hindi",
    en: "English",
    ne: "Nepali",
    bn: "Bengali",
    ur: "Urdu",
    ar: "Arabic",
    zh: "Chinese",
    "zh-cn": "Chinese (Simplified)",
    "zh-tw": "Chinese (Traditional)",
    de: "German",
    fr: "French",
    es: "Spanish",
    ru: "Russian",
    fa: "Persian",
    ps: "Pashto",
    pa: "Punjabi",
    mr: "Marathi",
    ta: "Tamil",
    te: "Telugu",
    kn: "Kannada",
    ml: "Malayalam",
    gu: "Gujarati",
    id: "Indonesian",
    tr: "Turkish",
    ja: "Japanese",
    ko: "Korean",
    th: "Thai",
    vi: "Vietnamese",
    it: "Italian",
    pt: "Portuguese",
    nl: "Dutch",
    pl: "Polish",
    sv: "Swedish",
    uk: "Ukrainian",
    my: "Burmese",
    si: "Sinhala",
    dv: "Dhivehi",
    bo: "Tibetan",
    am: "Amharic",
    so: "Somali",
    sw: "Swahili",
};

function getLanguageLabel(code?: string | null): string {
    if (!code) return "";
    const clean = code.trim().toLowerCase();
    return LANGUAGE_NAME_MAP[clean] || code.toUpperCase();
}

function parseParamList(searchParams: URLSearchParams, ...keys: string[]): string[] {
    const out: string[] = [];
    const seen = new Set<string>();
    for (const key of keys) {
        const allVals = searchParams.getAll(key);
        for (const raw of allVals) {
            const trimmed = raw.trim();
            if (!trimmed) continue;
            if (!seen.has(trimmed)) {
                seen.add(trimmed);
                out.push(trimmed);
            }
        }
    }
    return out;
}

export default function PostViewerPage() {
    const [searchParams] = useSearchParams();

    // Platform state
    const [platforms, setPlatforms] = useState<PlatformInfo[]>([]);
    const [totalDbRows, setTotalDbRows] = useState<number>(0);

    // Selected filter values - initialized from URL query params when redirected from a platform table
    const [selectedPlatforms, setSelectedPlatforms] = useState<string[]>(() =>
        parseParamList(searchParams, "platform", "tables"),
    );
    const [selectedChannels, setSelectedChannels] = useState<string[]>(() =>
        parseParamList(searchParams, "channels", "channel"),
    );
    const [selectedKeywords, setSelectedKeywords] = useState<string[]>(() =>
        parseParamList(searchParams, "keywords", "keyword"),
    );
    const [selectedHandles, setSelectedHandles] = useState<string[]>(() =>
        parseParamList(searchParams, "handles", "handle"),
    );
    const [selectedLanguages, setSelectedLanguages] = useState<string[]>(() =>
        parseParamList(searchParams, "languages", "lang"),
    );
    const [selectedNumbers, setSelectedNumbers] = useState<string[]>(() =>
        parseParamList(searchParams, "numbers", "number"),
    );
    const [searchQuery, setSearchQuery] = useState<string>(() => searchParams.get("search") || "");
    const [fromDate, setFromDate] = useState<string>(() => searchParams.get("from_date") || "");
    const [toDate, setToDate] = useState<string>(() => searchParams.get("to_date") || "");
    const urlSyncKeyRef = useRef<string>(searchParams.toString());

    // Today's date in YYYY-MM-DD format for max selectable date
    const todayStr = useMemo(() => new Date().toISOString().split("T")[0], []);

    // Dynamic options based on selected platforms
    const [options, setOptions] = useState<PlatformOptions>({
        channels: [],
        keywords: [],
        handles: [],
        languages: [],
        numbers: [],
        has_channels: true,
        has_keywords: true,
        has_handles: true,
        has_languages: true,
        has_numbers: false,
    });
    const [loadingOptions, setLoadingOptions] = useState<boolean>(false);

    // Feed / Results state
    const [posts, setPosts] = useState<PostItem[]>([]);
    const [page, setPage] = useState<number>(1);
    const [pageSize, setPageSize] = useState<number>(50);
    const [totalRows, setTotalRows] = useState<number>(0);
    const [totalPages, setTotalPages] = useState<number>(1);
    const [loadingPosts, setLoadingPosts] = useState<boolean>(false);
    const [error, setError] = useState<string | null>(null);

    // Translation edit modal state
    const [editModalOpen, setEditModalOpen] = useState<boolean>(false);
    const [openComments, setOpenComments] = useState<Record<string, boolean>>({});
    const [transcripts, setTranscripts] = useState<Record<string, { open: boolean; loading: boolean; text: string }>>({});

    const toggleTranscript = async (videoId: string | number) => {
        const key = String(videoId);
        const cur = transcripts[key];
        if (cur) {
            setTranscripts((p) => ({ ...p, [key]: { ...cur, open: !cur.open } }));
            return;
        }
        setTranscripts((p) => ({ ...p, [key]: { open: true, loading: true, text: "" } }));
        try {
            const res = await getYoutubeTranscript(videoId);
            setTranscripts((p) => ({ ...p, [key]: { open: true, loading: false, text: res.transcript_text || "" } }));
        } catch {
            setTranscripts((p) => ({ ...p, [key]: { open: true, loading: false, text: "" } }));
        }
    };
    const [editingPost, setEditingPost] = useState<{
        table: string;
        postId: any;
        field: string;
        text: string;
    } | null>(null);
    const [editText, setEditText] = useState<string>("");
    const [savingTranslation, setSavingTranslation] = useState<boolean>(false);

    // 1. Initial Load: Fetch all platforms (leave selectedPlatforms empty to show ALL by default)
    useEffect(() => {
        let mounted = true;
        async function fetchPlatforms() {
            try {
                const data = await getPlatforms();
                if (!mounted) return;
                setPlatforms(data.platforms);
                setTotalDbRows(data.total_posts);
            } catch (err: any) {
                if (mounted) {
                    setError("Failed to load platforms from database: " + (err.message || err));
                }
            }
        }
        fetchPlatforms();
        return () => {
            mounted = false;
        };
    }, []);

    // 2. Compute platform capability flags for currently selected platforms
    const selectedPlatformObjects = useMemo(() => {
        return platforms.filter((p) => selectedPlatforms.includes(p.table));
    }, [platforms, selectedPlatforms]);

    const hasChannelsCapability = useMemo(() => {
        if (selectedPlatforms.length === 0 || selectedPlatformObjects.length === 0) return true;
        return selectedPlatformObjects.some((p) => p.has_channel);
    }, [selectedPlatforms, selectedPlatformObjects]);

    const hasKeywordsCapability = useMemo(() => {
        if (selectedPlatforms.length === 0 || selectedPlatformObjects.length === 0) return true;
        return selectedPlatformObjects.some((p) => p.has_keyword);
    }, [selectedPlatforms, selectedPlatformObjects]);

    const hasHandlesCapability = useMemo(() => {
        if (selectedPlatforms.length === 0 || selectedPlatformObjects.length === 0) return true;
        return selectedPlatformObjects.some((p) => p.has_handle);
    }, [selectedPlatforms, selectedPlatformObjects]);

    const hasLanguagesCapability = useMemo(() => {
        if (selectedPlatforms.length === 0 || selectedPlatformObjects.length === 0) return true;
        return selectedPlatformObjects.some((p) => p.has_language !== false);
    }, [selectedPlatforms, selectedPlatformObjects]);

    // Show Truecaller Numbers filter ONLY when Truecaller is explicitly selected
    const isTruecallerSelected = useMemo(() => {
        return selectedPlatforms.includes("truecaller") || selectedPlatforms.includes("truecaller_numbers");
    }, [selectedPlatforms]);

    // 3. Whenever selectedPlatforms changes, fetch dynamic options strictly scoped to selected platforms
    useEffect(() => {
        let mounted = true;
        async function fetchOptions() {
            setLoadingOptions(true);
            try {
                const opts = await getOptions(selectedPlatforms.length > 0 ? selectedPlatforms : undefined);
                if (!mounted) return;
                setOptions(opts);

                // Only clear a filter dimension if platforms have finished loading AND the chosen
                // platform genuinely does not support that dimension. Never wipe URL-redirected
                // keywords/channels/handles/numbers just because they currently have 0 posts.
                if (selectedPlatformObjects.length > 0) {
                    if (!hasChannelsCapability && !opts.has_channels) {
                        setSelectedChannels([]);
                    }
                    if (!hasKeywordsCapability && !opts.has_keywords) {
                        setSelectedKeywords([]);
                    }
                    if (!hasHandlesCapability && !opts.has_handles) {
                        setSelectedHandles([]);
                    }
                    if (!hasLanguagesCapability && opts.has_languages === false) {
                        setSelectedLanguages([]);
                    }
                    if (!isTruecallerSelected) {
                        setSelectedNumbers([]);
                    }
                }
            } catch (err: any) {
                console.error("Failed to load filter options", err);
            } finally {
                if (mounted) setLoadingOptions(false);
            }
        }
        fetchOptions();
        return () => {
            mounted = false;
        };
    }, [selectedPlatforms, hasChannelsCapability, hasKeywordsCapability, hasHandlesCapability, hasLanguagesCapability, isTruecallerSelected]);

    // 4. Fetch posts based on current filters and page
    const executeQuery = useCallback(
        async (targetPage = 1) => {
            setLoadingPosts(true);
            setError(null);
            try {
                const res = await queryPosts({
                    tables: selectedPlatforms.length > 0 ? selectedPlatforms : undefined,
                    handles: selectedHandles.length > 0 ? selectedHandles : undefined,
                    keywords: selectedKeywords.length > 0 ? selectedKeywords : undefined,
                    channels: selectedChannels.length > 0 ? selectedChannels : undefined,
                    languages: selectedLanguages.length > 0 ? selectedLanguages : undefined,
                    numbers: isTruecallerSelected && selectedNumbers.length > 0 ? selectedNumbers : undefined,
                    search: searchQuery.trim(),
                    from_date: fromDate,
                    to_date: toDate,
                    page: targetPage,
                    page_size: pageSize,
                });
                setPosts(res.posts);
                setTotalRows(res.total_rows);
                setTotalPages(res.total_pages);
                setPage(res.page);
            } catch (err: any) {
                setError(err.response?.data?.detail || err.message || "Failed to load posts.");
            } finally {
                setLoadingPosts(false);
            }
        },
        [
            selectedPlatforms,
            selectedHandles,
            selectedKeywords,
            selectedChannels,
            selectedLanguages,
            selectedNumbers,
            isTruecallerSelected,
            searchQuery,
            fromDate,
            toDate,
            pageSize,
        ]
    );

    // Sync URL query params if the user navigates to /post-viewer with new filter params
    useEffect(() => {
        const nextKey = searchParams.toString();
        if (nextKey === urlSyncKeyRef.current) return;
        urlSyncKeyRef.current = nextKey;
        setSelectedPlatforms(parseParamList(searchParams, "platform", "tables"));
        setSelectedChannels(parseParamList(searchParams, "channels", "channel"));
        setSelectedKeywords(parseParamList(searchParams, "keywords", "keyword"));
        setSelectedHandles(parseParamList(searchParams, "handles", "handle"));
        setSelectedLanguages(parseParamList(searchParams, "languages", "lang"));
        setSelectedNumbers(parseParamList(searchParams, "numbers", "number"));
        setSearchQuery(searchParams.get("search") || "");
        setFromDate(searchParams.get("from_date") || "");
        setToDate(searchParams.get("to_date") || "");
        setPage(1);
    }, [searchParams]);

    // Trigger search when page, pageSize, or primary deep-linked filter arrays change
    useEffect(() => {
        executeQuery(page);
    }, [page, pageSize, selectedPlatforms, selectedNumbers, selectedKeywords, selectedChannels, selectedHandles]); // eslint-disable-line react-hooks/exhaustive-deps

    // Handler for Manual Search / Apply button
    const handleApplyFilters = () => {
        setPage(1);
        executeQuery(1);
    };

    // Handler to Reset All Filters
    const handleResetFilters = () => {
        setSelectedPlatforms([]);
        setSelectedChannels([]);
        setSelectedKeywords([]);
        setSelectedHandles([]);
        setSelectedLanguages([]);
        setSelectedNumbers([]);
        setSearchQuery("");
        setFromDate("");
        setToDate("");
        setPage(1);
    };

    // Inline translation editing
    const handleOpenEditModal = (table: string, postId: any, field: string, currentText: string) => {
        setEditingPost({ table, postId, field, text: currentText });
        setEditText(currentText || "");
        setEditModalOpen(true);
    };

    const handleSaveTranslation = async () => {
        if (!editingPost) return;
        setSavingTranslation(true);
        try {
            await updateTranslation(editingPost.table, editingPost.postId, editingPost.field, editText);
            setPosts((prev) =>
                prev.map((p) => {
                    if (p._id === editingPost.postId && p._table === editingPost.table) {
                        return { ...p, [editingPost.field]: editText };
                    }
                    return p;
                })
            );
            setEditModalOpen(false);
        } catch (err: any) {
            alert("Failed to save translation: " + (err.response?.data?.detail || err.message));
        } finally {
            setSavingTranslation(false);
        }
    };

    return (
        <Box sx={{ width: "100%", minHeight: "100%", display: "flex", flexDirection: "column" }}>
            {/* Top Overview Banner */}
            <Box
                sx={{
                    mb: 2.5,
                    p: 2,
                    bgcolor: "rgba(13, 22, 41, 0.7)",
                    border: "1px solid rgba(255, 255, 255, 0.08)",
                    borderRadius: 2,
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    flexWrap: "wrap",
                    gap: 2,
                }}
            >
                <Box sx={{ display: "flex", alignItems: "center", gap: 1.5 }}>
                    <FilterList sx={{ fontSize: 28, color: "primary.main" }} />
                    <Box>
                        <Typography variant="h6" sx={{ fontWeight: 700, lineHeight: 1.2 }}>
                            Post Viewer & Intelligence Feed
                        </Typography>
                        <Typography variant="caption" color="text.secondary">
                            Cross-platform multi-dimensional filter search across {platforms.length || "all"} monitored platforms
                        </Typography>
                    </Box>
                </Box>
                <Box sx={{ display: "flex", alignItems: "center", gap: 2 }}>
                    <Chip
                        label={`Total Database Rows: ${totalDbRows.toLocaleString()}`}
                        size="medium"
                        sx={{
                            bgcolor: "rgba(59, 130, 246, 0.12)",
                            color: "primary.light",
                            fontWeight: 700,
                            border: "1px solid rgba(59, 130, 246, 0.3)",
                        }}
                    />
                    <Tooltip title="Refresh Platform Counts">
                        <IconButton
                            size="small"
                            onClick={() => {
                                getPlatforms(true).then((d) => {
                                    setPlatforms(d.platforms);
                                    setTotalDbRows(d.total_posts);
                                });
                            }}
                            sx={{ color: "text.secondary", "&:hover": { color: "primary.main" } }}
                        >
                            <Refresh fontSize="small" />
                        </IconButton>
                    </Tooltip>
                </Box>
            </Box>

            {/* Error Message */}
            {error && (
                <Alert severity="error" sx={{ mb: 2 }} onClose={() => setError(null)}>
                    {error}
                </Alert>
            )}

            {/* Main 2-Column Layout: Left Filters + Right Text/Posts */}
            <Box
                sx={{
                    display: "flex",
                    flexDirection: { xs: "column", md: "row" },
                    gap: 2.5,
                    width: "100%",
                    alignItems: "flex-start",
                }}
            >
                {/* ============================================================
                    LEFT COLUMN: FILTER PANEL (Width ~330px)
                    ============================================================ */}
                <Card
                    sx={{
                        width: { xs: "100%", md: 270, lg: 305, xl: 340 },
                        flexShrink: 0,
                        bgcolor: "rgba(13, 22, 41, 0.85)",
                        border: "1px solid rgba(255, 255, 255, 0.08)",
                        borderRadius: 2,
                        position: { md: "sticky" },
                        top: 16,
                        maxHeight: { md: "calc(100vh - 110px)" },
                        overflowY: "auto",
                    }}
                >
                    <CardContent sx={{ p: 2.5, display: "flex", flexDirection: "column", gap: 2 }}>
                        {/* Filter Panel Header */}
                        <Box sx={{ display: "flex", alignItems: "center", justifyContent: "space-between", pb: 1, borderBottom: "1px solid rgba(255, 255, 255, 0.08)" }}>
                            <Box sx={{ display: "flex", alignItems: "center", gap: 1 }}>
                                <FilterList fontSize="small" sx={{ color: "primary.main" }} />
                                <Typography variant="subtitle1" sx={{ fontWeight: 700 }}>
                                    Filter Options
                                </Typography>
                            </Box>
                            <Button
                                size="small"
                                onClick={handleResetFilters}
                                startIcon={<Clear fontSize="small" />}
                                sx={{ textTransform: "none", fontSize: "0.75rem", color: "text.secondary" }}
                            >
                                Reset All
                            </Button>
                        </Box>

                        {/* 1. Free-Text Search */}
                        <Box>
                            <Typography variant="caption" color="text.secondary" sx={{ fontWeight: 600, mb: 0.5, display: "block" }}>
                                SEARCH CONTENT
                            </Typography>
                            <TextField
                                fullWidth
                                size="small"
                                placeholder="Search keywords in text..."
                                value={searchQuery}
                                onChange={(e) => setSearchQuery(e.target.value)}
                                onKeyDown={(e) => e.key === "Enter" && handleApplyFilters()}
                                slotProps={{
                                    input: {
                                        startAdornment: <Search fontSize="small" sx={{ color: "text.secondary", mr: 1 }} />,
                                    },
                                }}
                            />
                        </Box>

                        {/* 2. Platforms Filter (Multi-Select Dropdown, default ALL) */}
                        <Box>
                            <Box sx={{ display: "flex", justifyContent: "space-between", alignItems: "center", mb: 0.5 }}>
                                <Typography variant="caption" color="text.secondary" sx={{ fontWeight: 600 }}>
                                    PLATFORMS ({selectedPlatforms.length === 0 ? `All ${platforms.length}` : `${selectedPlatforms.length} / ${platforms.length}`})
                                </Typography>
                                <Typography
                                    variant="caption"
                                    color="primary.main"
                                    sx={{ cursor: "pointer", fontSize: "0.7rem", "&:hover": { textDecoration: "underline" } }}
                                    onClick={() => setSelectedPlatforms([])}
                                >
                                    {selectedPlatforms.length === 0 ? "All Active" : "Show All"}
                                </Typography>
                            </Box>
                            <Autocomplete
                                multiple
                                disableCloseOnSelect
                                size="small"
                                options={platforms}
                                getOptionLabel={(option) => `${option.icon} ${option.label}`}
                                value={platforms.filter((p) => selectedPlatforms.includes(p.table))}
                                onChange={(_, newValue) => {
                                    setSelectedPlatforms(newValue.map((v) => v.table));
                                }}
                                renderOption={(props, option, { selected }) => (
                                    <li {...props} key={option.table}>
                                        <Checkbox size="small" checked={selected} sx={{ mr: 1 }} />
                                        <Box sx={{ display: "flex", alignItems: "center", justifyContent: "space-between", width: "100%" }}>
                                            <Typography variant="body2">
                                                {option.icon} {option.label}
                                            </Typography>
                                            <Typography variant="caption" color="text.secondary">
                                                {option.count > 1000 ? `${(option.count / 1000).toFixed(1)}k` : option.count}
                                            </Typography>
                                        </Box>
                                    </li>
                                )}
                                renderInput={(params) => (
                                    <TextField
                                        {...params}
                                        placeholder={selectedPlatforms.length === 0 ? "All Platforms Selected" : "Select Platforms..."}
                                    />
                                )}
                            />
                        </Box>

                        {/* 2b. Truecaller Phone Numbers Filter (only shown when Truecaller is explicitly selected) */}
                        {isTruecallerSelected && (
                            <Box>
                                <Typography variant="caption" color="text.secondary" sx={{ fontWeight: 600, mb: 0.5, display: "flex", alignItems: "center", gap: 0.5 }}>
                                    <Phone sx={{ fontSize: 14, color: "primary.main" }} />
                                    NUMBERS ({(options.numbers ?? []).length} in DB)
                                </Typography>
                                <Autocomplete
                                    multiple
                                    disableCloseOnSelect
                                    size="small"
                                    disabled={loadingOptions}
                                    options={options.numbers ?? []}
                                    getOptionLabel={(option) => option.label || option.value}
                                    value={(options.numbers ?? []).filter((n) => selectedNumbers.includes(n.value))}
                                    onChange={(_, newValue) => setSelectedNumbers(newValue.map((v) => v.value))}
                                    renderOption={(props, option, { selected }) => (
                                        <li {...props} key={option.value}>
                                            <Checkbox size="small" checked={selected} sx={{ mr: 1 }} />
                                            <Box sx={{ minWidth: 0 }}>
                                                <Typography variant="body2" noWrap sx={{ fontWeight: 600 }}>
                                                    {option.value}
                                                </Typography>
                                                {(option.caller_name || option.country_name || option.carrier) && (
                                                    <Typography variant="caption" color="text.secondary" noWrap sx={{ display: "block" }}>
                                                        {[option.caller_name, option.carrier, option.country_name].filter(Boolean).join(" • ")}
                                                    </Typography>
                                                )}
                                            </Box>
                                        </li>
                                    )}
                                    renderInput={(params) => (
                                        <TextField
                                            {...params}
                                            placeholder={selectedNumbers.length === 0 ? "All Truecaller Numbers" : "Select Numbers..."}
                                        />
                                    )}
                                />
                            </Box>
                        )}

                        {/* 3. Channels Filter */}
                        <Box>
                            <Typography variant="caption" color="text.secondary" sx={{ fontWeight: 600, mb: 0.5, display: "flex", alignItems: "center", gap: 0.5 }}>
                                <Forum sx={{ fontSize: 14, color: hasChannelsCapability ? "info.main" : "text.disabled" }} />
                                CHANNELS {!hasChannelsCapability && "(N/A for selected platform)"}
                            </Typography>
                            <Autocomplete
                                multiple
                                disableCloseOnSelect
                                size="small"
                                disabled={!hasChannelsCapability || loadingOptions}
                                options={Array.from(new Set([...selectedChannels, ...options.channels]))}
                                value={selectedChannels}
                                onChange={(_, newValue) => setSelectedChannels(newValue)}
                                renderOption={(props, option, { selected }) => (
                                    <li {...props} key={option}>
                                        <Checkbox size="small" checked={selected} sx={{ mr: 1 }} />
                                        <Typography variant="body2">{option}</Typography>
                                    </li>
                                )}
                                renderInput={(params) => (
                                    <TextField
                                        {...params}
                                        placeholder={
                                            !hasChannelsCapability
                                                ? "Channels disabled for this platform"
                                                : selectedChannels.length === 0
                                                ? "All Channels"
                                                : "Filter Channels..."
                                        }
                                    />
                                )}
                            />
                        </Box>

                        {/* 4. Keywords / Topics Filter */}
                        <Box>
                            <Typography variant="caption" color="text.secondary" sx={{ fontWeight: 600, mb: 0.5, display: "flex", alignItems: "center", gap: 0.5 }}>
                                <Tag sx={{ fontSize: 14, color: hasKeywordsCapability ? "warning.main" : "text.disabled" }} />
                                KEYWORDS / TOPICS {!hasKeywordsCapability && "(N/A for selected platform)"}
                            </Typography>
                            <Autocomplete
                                multiple
                                disableCloseOnSelect
                                size="small"
                                disabled={!hasKeywordsCapability || loadingOptions}
                                options={Array.from(new Set([...selectedKeywords, ...options.keywords]))}
                                value={selectedKeywords}
                                onChange={(_, newValue) => setSelectedKeywords(newValue)}
                                renderOption={(props, option, { selected }) => (
                                    <li {...props} key={option}>
                                        <Checkbox size="small" checked={selected} sx={{ mr: 1 }} />
                                        <Typography variant="body2">{option}</Typography>
                                    </li>
                                )}
                                renderInput={(params) => (
                                    <TextField
                                        {...params}
                                        placeholder={
                                            !hasKeywordsCapability
                                                ? "Keywords disabled for this platform"
                                                : selectedKeywords.length === 0
                                                ? "All Keywords"
                                                : "Filter Keywords..."
                                        }
                                    />
                                )}
                            />
                        </Box>

                        {/* 5. Profiles / Handles Filter */}
                        <Box>
                            <Typography variant="caption" color="text.secondary" sx={{ fontWeight: 600, mb: 0.5, display: "flex", alignItems: "center", gap: 0.5 }}>
                                <Person sx={{ fontSize: 14, color: hasHandlesCapability ? "success.main" : "text.disabled" }} />
                                PROFILES / HANDLES {!hasHandlesCapability && "(N/A for selected platform)"}
                            </Typography>
                            <Autocomplete
                                multiple
                                disableCloseOnSelect
                                size="small"
                                disabled={!hasHandlesCapability || loadingOptions}
                                options={Array.from(new Set([...selectedHandles, ...options.handles]))}
                                value={selectedHandles}
                                onChange={(_, newValue) => setSelectedHandles(newValue)}
                                renderOption={(props, option, { selected }) => (
                                    <li {...props} key={option}>
                                        <Checkbox size="small" checked={selected} sx={{ mr: 1 }} />
                                        <Typography variant="body2">@{option.replace(/^@/, "")}</Typography>
                                    </li>
                                )}
                                renderInput={(params) => (
                                    <TextField
                                        {...params}
                                        placeholder={
                                            !hasHandlesCapability
                                                ? "Handles disabled for this platform"
                                                : selectedHandles.length === 0
                                                ? "All Handles / Authors"
                                                : "Filter Handles..."
                                        }
                                    />
                                )}
                            />
                        </Box>

                        {/* 6. Languages Filter */}
                        <Box>
                            <Typography variant="caption" color="text.secondary" sx={{ fontWeight: 600, mb: 0.5, display: "flex", alignItems: "center", gap: 0.5 }}>
                                <LanguageIcon sx={{ fontSize: 14, color: hasLanguagesCapability ? "secondary.main" : "text.disabled" }} />
                                LANGUAGES {!hasLanguagesCapability && "(N/A for selected platform)"}
                            </Typography>
                            <Autocomplete
                                multiple
                                disableCloseOnSelect
                                size="small"
                                disabled={!hasLanguagesCapability || loadingOptions}
                                options={options.languages}
                                getOptionLabel={(option) => `${option.name} (${option.code})`}
                                value={options.languages.filter((l) => selectedLanguages.includes(l.code))}
                                onChange={(_, newValue) => setSelectedLanguages(newValue.map((v) => v.code))}
                                renderOption={(props, option, { selected }) => (
                                    <li {...props} key={option.code}>
                                        <Checkbox size="small" checked={selected} sx={{ mr: 1 }} />
                                        <Typography variant="body2">
                                            {option.name} ({option.code})
                                        </Typography>
                                    </li>
                                )}
                                renderInput={(params) => (
                                    <TextField
                                        {...params}
                                        placeholder={
                                            !hasLanguagesCapability
                                                ? "Languages disabled for this platform"
                                                : selectedLanguages.length === 0
                                                ? "All Languages"
                                                : "Filter Languages..."
                                        }
                                    />
                                )}
                            />
                        </Box>

                        {/* 7. Date Range Filter with Future Dates Disabled */}
                        <Box>
                            <Typography variant="caption" color="text.secondary" sx={{ fontWeight: 600, mb: 0.5, display: "flex", alignItems: "center", gap: 0.5 }}>
                                <CalendarMonth sx={{ fontSize: 14 }} />
                                DATE RANGE (MAX: TODAY)
                            </Typography>
                            <Box sx={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 1 }}>
                                <DateInputDDMMYYYY
                                    variant="mui"
                                    fullWidth
                                    value={fromDate}
                                    max={toDate || todayStr}
                                    placeholder="From (dd/mm/yyyy)"
                                    onChange={(val) => setFromDate(val)}
                                />
                                <DateInputDDMMYYYY
                                    variant="mui"
                                    fullWidth
                                    value={toDate}
                                    max={todayStr}
                                    min={fromDate || undefined}
                                    placeholder="To (dd/mm/yyyy)"
                                    onChange={(val) => setToDate(val)}
                                />
                            </Box>
                        </Box>

                        {/* Apply Button */}
                        <Button
                            variant="contained"
                            color="primary"
                            fullWidth
                            startIcon={<Search />}
                            onClick={handleApplyFilters}
                            sx={{ mt: 1, py: 1, fontWeight: 700, textTransform: "none" }}
                        >
                            Apply Filters
                        </Button>
                    </CardContent>
                </Card>

                {/* ============================================================
                    RIGHT COLUMN: FILTERED RESULTS / POST FEED (Width 100%)
                    ============================================================ */}
                <Box sx={{ flexGrow: 1, minWidth: 0, width: "100%" }}>
                    {/* Results Status Header */}
                    <Box
                        sx={{
                            mb: 2,
                            p: 2,
                            bgcolor: "rgba(13, 22, 41, 0.7)",
                            border: "1px solid rgba(255, 255, 255, 0.08)",
                            borderRadius: 2,
                            display: "flex",
                            alignItems: "center",
                            justifyContent: "space-between",
                            flexWrap: "wrap",
                            gap: 2,
                        }}
                    >
                        <Box sx={{ display: "flex", alignItems: "center", gap: 1.5, flexWrap: "wrap" }}>
                            <Typography variant="subtitle2" sx={{ fontWeight: 700 }}>
                                Found{" "}
                                <span style={{ color: "#3b82f6" }}>{totalRows.toLocaleString()}</span>{" "}
                                posts
                            </Typography>
                            {selectedPlatforms.length > 0 ? (
                                <Chip
                                    size="small"
                                    label={`Platforms (${selectedPlatforms.length})`}
                                    color="primary"
                                    variant="outlined"
                                    onDelete={() => setSelectedPlatforms([])}
                                />
                            ) : (
                                <Chip
                                    size="small"
                                    label="All Platforms (23)"
                                    color="primary"
                                    variant="filled"
                                    sx={{ bgcolor: "rgba(59, 130, 246, 0.15)", color: "primary.light" }}
                                />
                            )}
                            {selectedChannels.length > 0 && (
                                <Chip
                                    size="small"
                                    label={`Channels: ${selectedChannels.join(", ")}`}
                                    color="info"
                                    variant="outlined"
                                    onDelete={() => setSelectedChannels([])}
                                />
                            )}
                            {selectedKeywords.length > 0 && (
                                <Chip
                                    size="small"
                                    label={`Keywords: ${selectedKeywords.join(", ")}`}
                                    color="warning"
                                    variant="outlined"
                                    onDelete={() => setSelectedKeywords([])}
                                />
                            )}
                            {selectedHandles.length > 0 && (
                                <Chip
                                    size="small"
                                    label={`Handles: ${selectedHandles.join(", ")}`}
                                    color="success"
                                    variant="outlined"
                                    onDelete={() => setSelectedHandles([])}
                                />
                            )}
                            {selectedLanguages.length > 0 && (
                                <Chip
                                    size="small"
                                    label={`Langs: ${selectedLanguages.map(getLanguageLabel).join(", ")}`}
                                    color="secondary"
                                    variant="outlined"
                                    onDelete={() => setSelectedLanguages([])}
                                />
                            )}
                            {selectedNumbers.length > 0 && (
                                <Chip
                                    size="small"
                                    label={`Numbers: ${selectedNumbers.length}`}
                                    color="primary"
                                    variant="outlined"
                                    onDelete={() => setSelectedNumbers([])}
                                />
                            )}
                            {(fromDate || toDate) && (
                                <Chip
                                    size="small"
                                    label={`Date: ${fromDate || "Any"} to ${toDate || "Today"}`}
                                    variant="outlined"
                                    onDelete={() => {
                                        setFromDate("");
                                        setToDate("");
                                    }}
                                />
                            )}
                            {searchQuery && (
                                <Chip
                                    size="small"
                                    label={`"${searchQuery}"`}
                                    variant="outlined"
                                    onDelete={() => setSearchQuery("")}
                                />
                            )}
                        </Box>

                        <Box sx={{ display: "flex", alignItems: "center", gap: 2 }}>
                            {/* Page size selector */}
                            <FormControl size="small" sx={{ minWidth: 100 }}>
                                <InputLabel>Per Page</InputLabel>
                                <Select
                                    value={pageSize}
                                    label="Per Page"
                                    onChange={(e) => {
                                        setPageSize(Number(e.target.value));
                                        setPage(1);
                                    }}
                                >
                                    <MenuItem value={25}>25</MenuItem>
                                    <MenuItem value={50}>50</MenuItem>
                                    <MenuItem value={100}>100</MenuItem>
                                </Select>
                            </FormControl>
                        </Box>
                    </Box>

                    {/* Posts Feed */}
                    <Box sx={{ position: "relative" }}>
                        {loadingPosts && (
                            <Box sx={{ width: "100%", mb: 1.5, borderRadius: 1, overflow: "hidden" }}>
                                <LinearProgress color="primary" sx={{ height: 3 }} />
                            </Box>
                        )}

                        {loadingPosts && posts.length === 0 ? (
                            <Box sx={{ display: "flex", justifyContent: "center", py: 8 }}>
                                <CircularProgress color="primary" />
                            </Box>
                        ) : posts.length === 0 ? (
                            <Card
                                sx={{
                                    p: 6,
                                    textAlign: "center",
                                    bgcolor: "rgba(13, 22, 41, 0.5)",
                                    border: "1px dashed rgba(255, 255, 255, 0.15)",
                                    borderRadius: 2,
                                }}
                            >
                                <Typography variant="h6" color="text.secondary" gutterBottom>
                                    No posts found matching the selected filter criteria.
                                </Typography>
                                <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
                                    Try broadening your search or resetting channel/keyword filters.
                                </Typography>
                                <Button variant="outlined" size="small" onClick={handleResetFilters}>
                                    Reset Filters
                                </Button>
                            </Card>
                        ) : (
                            <Box
                                sx={{
                                    display: "flex",
                                    flexDirection: "column",
                                    gap: 2,
                                    opacity: loadingPosts ? 0.6 : 1,
                                    transition: "opacity 0.2s ease",
                                    pointerEvents: loadingPosts ? "none" : "auto",
                                }}
                            >
                            {posts.map((post) => {
                                const secondaryLabel = SECONDARY_TEXT_LABEL[post._table] || "DETAILS";
                                const primaryText = post._text_0 || "";
                                const secondaryText = post._text_1 && post._text_1 !== post._text_0 ? post._text_1 : "";
                                const origText = primaryText || secondaryText;
                                const showSecondaryOrig = !!(primaryText && secondaryText);
                                const primaryTrans = post._translated_0 || "";
                                const secondaryTrans = post._translated_1 && post._translated_1 !== post._translated_0 ? post._translated_1 : "";
                                const transText = primaryTrans || secondaryTrans;
                                const showSecondaryTrans = !!(primaryTrans && secondaryTrans);
                                const commentKey = `${post._table}_${post._id}`;
                                const commentsAvailable = Number(post._comments_available || 0);
                                const isReplyLabel = REPLY_LABEL_TABLES.has(post._table);
                                const fbCaptions: string[] = Array.isArray(post._extra?.attachment_captions)
                                    ? post._extra.attachment_captions.filter((c: any) => typeof c === "string" && c.trim())
                                    : [];
                                const tr = transcripts[String(post._id)];
                                const rawLang = post.detected_language || post.language || "";
                                const fullLangName = getLanguageLabel(rawLang);

                                return (
                                    <Card
                                        key={`${post._table}_${post._id}`}
                                        sx={{
                                            bgcolor: "rgba(13, 22, 41, 0.8)",
                                            border: "1px solid rgba(255, 255, 255, 0.08)",
                                            borderRadius: 2,
                                            transition: "border-color 0.2s ease",
                                            "&:hover": {
                                                borderColor: "rgba(59, 130, 246, 0.4)",
                                            },
                                        }}
                                    >
                                        <CardContent sx={{ p: 2.5 }}>
                                            {/* Post Card Header */}
                                            <Box
                                                sx={{
                                                    display: "flex",
                                                    alignItems: "center",
                                                    justifyContent: "space-between",
                                                    flexWrap: "wrap",
                                                    gap: 1.5,
                                                    mb: 2,
                                                }}
                                            >
                                                <Box sx={{ display: "flex", alignItems: "center", gap: 1.5 }}>
                                                    {/* Platform Badge */}
                                                    <Chip
                                                        icon={<span style={{ marginRight: -4 }}>{post._platform_icon}</span>}
                                                        label={post._platform_label}
                                                        size="small"
                                                        sx={{
                                                            bgcolor: "rgba(59, 130, 246, 0.15)",
                                                            color: "primary.light",
                                                            fontWeight: 700,
                                                            fontSize: "0.75rem",
                                                        }}
                                                    />

                                                    {/* Author / Channel / Profile Badge */}
                                                    {(post._author || post._channel) && (
                                                        <Typography variant="subtitle2" color="text.primary" sx={{ fontWeight: 700 }}>
                                                            {post._channel ? `📢 ${post._channel}` : `@${post._author?.replace(/^@/, "")}`}
                                                        </Typography>
                                                    )}

                                                    <Typography variant="caption" color="text.secondary">
                                                        ID: {post._id}
                                                    </Typography>
                                                </Box>

                                                <Box sx={{ display: "flex", alignItems: "center", gap: 1.5 }}>
                                                    {/* Full Language Badge */}
                                                    {fullLangName && (
                                                        <Chip
                                                            label={fullLangName}
                                                            size="small"
                                                            sx={{
                                                                height: 24,
                                                                fontSize: "0.75rem",
                                                                fontWeight: 600,
                                                                bgcolor: "rgba(59, 130, 246, 0.12)",
                                                                color: "primary.light",
                                                                border: "1px solid rgba(59, 130, 246, 0.25)",
                                                            }}
                                                        />
                                                    )}

                                                    {/* Timestamp */}
                                                    {post._time && (
                                                        <Typography variant="caption" color="text.secondary">
                                                            {formatDateTime(post._time, "utc")}
                                                        </Typography>
                                                    )}

                                                    {/* Clear Source Link Button */}
                                                    {post._url && (
                                                        <Button
                                                            size="small"
                                                            variant="outlined"
                                                            color="primary"
                                                            href={post._url}
                                                            target="_blank"
                                                            rel="noopener noreferrer"
                                                            startIcon={<OpenInNew sx={{ fontSize: 13 }} />}
                                                            sx={{
                                                                py: 0.2,
                                                                px: 1.2,
                                                                fontSize: "0.72rem",
                                                                fontWeight: 600,
                                                                textTransform: "none",
                                                                borderColor: "rgba(59, 130, 246, 0.4)",
                                                                color: "primary.light",
                                                                borderRadius: 1,
                                                                "&:hover": {
                                                                    borderColor: "primary.main",
                                                                    bgcolor: "rgba(59, 130, 246, 0.12)",
                                                                },
                                                            }}
                                                        >
                                                            Source
                                                        </Button>
                                                    )}
                                                </Box>
                                            </Box>

                                            {/* Post Content: Dedicated Truecaller Number Info OR Original + Translation */}
                                            {post._table === "truecaller_numbers" && post._extra ? (
                                                <Box
                                                    sx={{
                                                        p: 2,
                                                        bgcolor: "rgba(0, 0, 0, 0.3)",
                                                        borderRadius: 1.5,
                                                        border: "1px solid rgba(59, 130, 246, 0.25)",
                                                        mb: 2,
                                                    }}
                                                >
                                                    <Box sx={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 1, mb: 1.5 }}>
                                                        <Typography variant="subtitle1" sx={{ fontWeight: 700, color: "primary.light" }}>
                                                            {post._extra.e164 || post._extra.input_number}
                                                            {post._extra.caller_name ? ` — ${post._extra.caller_name}` : ""}
                                                        </Typography>
                                                        <Box sx={{ display: "flex", gap: 1 }}>
                                                            <Chip
                                                                size="small"
                                                                label={post._extra.valid ? "Valid Number" : "Invalid"}
                                                                color={post._extra.valid ? "success" : "error"}
                                                                variant="outlined"
                                                            />
                                                            {post._extra.line_type && (
                                                                <Chip size="small" label={post._extra.line_type} variant="outlined" />
                                                            )}
                                                            {post._extra.category && (
                                                                <Chip size="small" label={post._extra.category} color="info" variant="outlined" />
                                                            )}
                                                        </Box>
                                                    </Box>
                                                    <Box
                                                        sx={{
                                                            display: "grid",
                                                            gridTemplateColumns: { xs: "1fr", sm: "1fr 1fr", lg: "repeat(3, 1fr)" },
                                                            gap: 1.5,
                                                        }}
                                                    >
                                                        {[
                                                            ["E.164 Number", post._extra.e164],
                                                            ["Input Number", post._extra.input_number],
                                                            ["Caller Name", post._extra.caller_name || "Unknown"],
                                                            ["Country", [post._extra.country_name, post._extra.country_iso ? `(${post._extra.country_iso})` : null, post._extra.country_code ? `+${String(post._extra.country_code).replace(/^\+/, "")}` : null].filter(Boolean).join(" ")],
                                                            ["Region / Geo", post._extra.region_geo],
                                                            ["Location", post._extra.location],
                                                            ["Carrier", post._extra.carrier],
                                                            ["Line Type", post._extra.line_type],
                                                            ["Category", post._extra.category],
                                                            ["Timezones", post._extra.timezones],
                                                            ["Possible", post._extra.possible == null ? "—" : post._extra.possible ? "Yes" : "No"],
                                                            ["Lookup Count", post._extra.lookup_count ?? 0],
                                                            ["First Collected", post._extra.collected_time ? formatDateTime(post._extra.collected_time, "utc") : "—"],
                                                            ["Last Seen", post._extra.last_seen_time ? formatDateTime(post._extra.last_seen_time, "utc") : "—"],
                                                        ].map(([label, val]) => (
                                                            <Box key={String(label)} sx={{ p: 1, borderRadius: 1, bgcolor: "rgba(255,255,255,0.03)" }}>
                                                                <Typography variant="caption" color="text.secondary" sx={{ display: "block", fontWeight: 600 }}>
                                                                    {label}
                                                                </Typography>
                                                                <Typography variant="body2" sx={{ fontWeight: 500, wordBreak: "break-word" }}>
                                                                    {val !== null && val !== undefined && val !== "" ? String(val) : "—"}
                                                                </Typography>
                                                            </Box>
                                                        ))}
                                                    </Box>
                                                </Box>
                                            ) : (
                                            <Box
                                                sx={{
                                                    display: "grid",
                                                    gridTemplateColumns: { xs: "1fr", lg: transText ? "1fr 1fr" : "1fr" },
                                                    gap: 2,
                                                    mb: 2,
                                                }}
                                            >
                                                {/* Original Text */}
                                                <Box
                                                    sx={{
                                                        p: 2,
                                                        minWidth: 0,
                                                        display: "flex",
                                                        flexDirection: "column",
                                                        bgcolor: "rgba(0, 0, 0, 0.3)",
                                                        borderRadius: 1.5,
                                                        border: "1px solid rgba(255, 255, 255, 0.04)",
                                                    }}
                                                >
                                                    <Typography variant="caption" color="text.secondary" sx={{ fontWeight: 700, mb: 1, display: "block" }}>
                                                        ORIGINAL CONTENT
                                                    </Typography>
                                                    <Box sx={POST_CONTENT_SCROLL_SX}>
                                                        <Typography
                                                            variant="body2"
                                                            sx={{ whiteSpace: "pre-wrap", wordBreak: "break-word", lineHeight: 1.6 }}
                                                        >
                                                            {origText || "(No original text content)"}
                                                        </Typography>
                                                        {showSecondaryOrig && (
                                                            <>
                                                                <Typography variant="caption" color="text.secondary" sx={{ fontWeight: 700, mt: 1.5, display: "block" }}>
                                                                    {secondaryLabel}
                                                                </Typography>
                                                                <Typography variant="body2" sx={{ whiteSpace: "pre-wrap", wordBreak: "break-word", lineHeight: 1.6 }}>
                                                                    {secondaryText}
                                                                </Typography>
                                                            </>
                                                        )}
                                                        {fbCaptions.length > 0 && (
                                                            <>
                                                                <Typography variant="caption" color="text.secondary" sx={{ fontWeight: 700, mt: 1.5, display: "block" }}>
                                                                    ATTACHMENT CAPTIONS
                                                                </Typography>
                                                                {fbCaptions.map((c, ci) => (
                                                                    <Typography key={ci} variant="body2" sx={{ whiteSpace: "pre-wrap", wordBreak: "break-word" }}>
                                                                        {c}
                                                                    </Typography>
                                                                ))}
                                                            </>
                                                        )}
                                                    </Box>
                                                </Box>

                                                {/* Translated Text */}
                                                {transText && (
                                                    <Box
                                                        sx={{
                                                            p: 2,
                                                            minWidth: 0,
                                                            display: "flex",
                                                            flexDirection: "column",
                                                            bgcolor: "rgba(59, 130, 246, 0.04)",
                                                            borderRadius: 1.5,
                                                            border: "1px solid rgba(59, 130, 246, 0.15)",
                                                            position: "relative",
                                                        }}
                                                    >
                                                        <Box sx={{ display: "flex", justifyContent: "space-between", alignItems: "center", mb: 1 }}>
                                                            <Typography variant="caption" color="primary.light" sx={{ fontWeight: 700 }}>
                                                                ENGLISH TRANSLATION
                                                            </Typography>
                                                            <Tooltip title="Edit Translation">
                                                                <IconButton
                                                                    size="small"
                                                                    onClick={() =>
                                                                        handleOpenEditModal(
                                                                            post._table,
                                                                            post._id,
                                                                            post._translated_0 ? "_translated_0" : "_translated_1",
                                                                            transText
                                                                        )
                                                                    }
                                                                    sx={{ color: "text.secondary", p: 0.5, "&:hover": { color: "primary.main" } }}
                                                                >
                                                                    <EditIcon sx={{ fontSize: 16 }} />
                                                                </IconButton>
                                                            </Tooltip>
                                                        </Box>
                                                        <Box sx={POST_CONTENT_SCROLL_SX}>
                                                            <Typography
                                                                variant="body2"
                                                                sx={{ whiteSpace: "pre-wrap", wordBreak: "break-word", lineHeight: 1.6 }}
                                                            >
                                                                {transText}
                                                            </Typography>
                                                            {showSecondaryTrans && (
                                                                <>
                                                                    <Typography variant="caption" color="primary.light" sx={{ fontWeight: 700, mt: 1.5, display: "block" }}>
                                                                        {secondaryLabel} (TRANSLATED)
                                                                    </Typography>
                                                                    <Typography variant="body2" sx={{ whiteSpace: "pre-wrap", wordBreak: "break-word", lineHeight: 1.6 }}>
                                                                        {secondaryTrans}
                                                                    </Typography>
                                                                </>
                                                            )}
                                                        </Box>
                                                    </Box>
                                                )}
                                            </Box>
                                            )}

                                            {/* Post Metrics / Engagement Footer */}
                                            <Box
                                                sx={{
                                                    display: "flex",
                                                    alignItems: "center",
                                                    gap: 3,
                                                    pt: 1.5,
                                                    borderTop: "1px solid rgba(255, 255, 255, 0.05)",
                                                    flexWrap: "wrap",
                                                }}
                                            >
                                                <Box sx={{ display: "flex", alignItems: "center", gap: 0.8, color: "text.secondary" }}>
                                                    <ThumbUp sx={{ fontSize: 14, color: (post._likes || 0) > 0 ? "primary.light" : "text.disabled" }} />
                                                    <Typography variant="caption" sx={{ fontWeight: 600 }}>
                                                        {Number(post._likes || 0).toLocaleString()} Likes
                                                    </Typography>
                                                </Box>

                                                <Box sx={{ display: "flex", alignItems: "center", gap: 0.8, color: "text.secondary" }}>
                                                    <Repeat sx={{ fontSize: 14, color: (post._shares || 0) > 0 ? "success.light" : "text.disabled" }} />
                                                    <Typography variant="caption" sx={{ fontWeight: 600 }}>
                                                        {Number(post._shares || 0).toLocaleString()} Shares / Reposts
                                                    </Typography>
                                                </Box>

                                                <Box
                                                    onClick={commentsAvailable > 0 ? () => setOpenComments((p) => ({ ...p, [commentKey]: !p[commentKey] })) : undefined}
                                                    sx={{
                                                        display: "flex",
                                                        alignItems: "center",
                                                        gap: 0.8,
                                                        color: "text.secondary",
                                                        ...(commentsAvailable > 0 && {
                                                            cursor: "pointer",
                                                            "&:hover": { color: "warning.light", textDecoration: "underline" },
                                                        }),
                                                    }}
                                                >
                                                    <ChatBubbleOutlined sx={{ fontSize: 14, color: (post._comments || 0) > 0 || commentsAvailable > 0 ? "warning.light" : "text.disabled" }} />
                                                    <Typography variant="caption" sx={{ fontWeight: 600 }}>
                                                        {Number(Math.max(post._comments || 0, commentsAvailable)).toLocaleString()} {isReplyLabel ? "Replies" : "Comments"}
                                                        {commentsAvailable > 0 ? (openComments[commentKey] ? " ▴" : " ▾") : ""}
                                                    </Typography>
                                                </Box>

                                                {post._table === "youtube_videos" && post._extra?.has_transcript && (
                                                    <Box
                                                        onClick={() => toggleTranscript(post._id)}
                                                        sx={{ display: "flex", alignItems: "center", gap: 0.8, color: "text.secondary", cursor: "pointer", "&:hover": { color: "info.light", textDecoration: "underline" } }}
                                                    >
                                                        <Typography variant="caption" sx={{ fontWeight: 600 }}>
                                                            Transcript {tr?.open ? "▴" : "▾"}
                                                        </Typography>
                                                    </Box>
                                                )}

                                                <Box sx={{ display: "flex", alignItems: "center", gap: 0.8, color: "text.secondary" }}>
                                                    <Visibility sx={{ fontSize: 14, color: (post._views || 0) > 0 ? "info.light" : "text.disabled" }} />
                                                    <Typography variant="caption" sx={{ fontWeight: 600 }}>
                                                        {Number(post._views || 0).toLocaleString()} Views / Impressions
                                                    </Typography>
                                                </Box>
                                            </Box>
                                            {tr?.open && (
                                                <Box sx={{ mt: 1.5, p: 1.5, borderRadius: 1.5, bgcolor: "rgba(0,0,0,0.25)", border: "1px solid rgba(255,255,255,0.05)", ...POST_CONTENT_SCROLL_SX }}>
                                                    {tr.loading ? (
                                                        <CircularProgress size={18} />
                                                    ) : (
                                                        <Typography variant="body2" sx={{ whiteSpace: "pre-wrap", wordBreak: "break-word", lineHeight: 1.6 }}>
                                                            {tr.text || "(Transcript not available)"}
                                                        </Typography>
                                                    )}
                                                </Box>
                                            )}
                                            {commentsAvailable > 0 && openComments[commentKey] && (
                                                <PostComments table={post._table} postId={post._id} label={isReplyLabel ? "Replies" : "Comments"} />
                                            )}
                                        </CardContent>
                                    </Card>
                                );
                            })}
                        </Box>
                    )}
                    </Box>

                    {/* Pagination Bar */}
                    {totalPages > 1 && (
                        <Box sx={{ mt: 3, display: "flex", justifyContent: "center" }}>
                            <Pagination
                                count={totalPages}
                                page={page}
                                onChange={(_, newPage) => {
                                    setPage(newPage);
                                    window.scrollTo({ top: 0, behavior: "smooth" });
                                }}
                                color="primary"
                                showFirstButton
                                showLastButton
                            />
                        </Box>
                    )}
                </Box>
            </Box>

            {/* Translation Edit Modal */}
            <Dialog open={editModalOpen} onClose={() => setEditModalOpen(false)} maxWidth="sm" fullWidth>
                <DialogTitle>Edit Translation</DialogTitle>
                <DialogContent>
                    <TextField
                        multiline
                        rows={6}
                        fullWidth
                        value={editText}
                        onChange={(e) => setEditText(e.target.value)}
                        sx={{ mt: 1 }}
                    />
                </DialogContent>
                <DialogActions sx={{ p: 2 }}>
                    <Button onClick={() => setEditModalOpen(false)} color="inherit" disabled={savingTranslation}>
                        Cancel
                    </Button>
                    <Button
                        variant="contained"
                        color="primary"
                        onClick={handleSaveTranslation}
                        disabled={savingTranslation}
                    >
                        {savingTranslation ? "Saving..." : "Save Changes"}
                    </Button>
                </DialogActions>
            </Dialog>
        </Box>
    );
}
