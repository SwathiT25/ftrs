// components/dashboard/TranslationStatsCard.tsx
// A premium dashboard card that shows translation pipeline statistics:
//  – Platform dropdown filter (All / Telegram / YouTube / Facebook / Instagram / LinkedIn / Reddit / Pinterest)
//  – Top summary metric tiles (rows, chars, words, latency, success rate)
//  – Source-language breakdown table
//  – Recent translation log entries table (last 10)

import { formatDateTime as formatIst } from "../../utils/dateTime";
import type { ReactNode } from "react";
import { useState } from "react";

import {
    Box,
    Card,
    CardContent,
    Chip,
    Divider,
    FormControl,
    Grid,
    InputLabel,
    LinearProgress,
    MenuItem,
    Select,
    type SelectChangeEvent,
    Skeleton,
    Stack,
    Table,
    TableBody,
    TableCell,
    TableContainer,
    TableHead,
    TableRow,
    Tooltip,
    Typography,
} from "@mui/material";

import {
    TranslateRounded as TranslateIcon,
    CheckCircleRounded as CheckIcon,
    ErrorRounded as ErrorIcon,
    SpeedRounded as SpeedIcon,
    TextFieldsRounded as CharsIcon,
    AbcRounded as WordsIcon,
    LanguageRounded as LangIcon,
    FilterListRounded as FilterIcon,
} from "@mui/icons-material";

import { useQuery } from "@tanstack/react-query";

import {
    getTranslationStats,
    getLanguageBreakdown,
    getRecentTranslationLogs,
} from "../../services/translationService";

import type { TranslationStats, LanguageBreakdownItem, TranslationLogEntry } from "../../types/translation";

// ─────────────────────────────────────────────────────────────────────────────
// Platform Options
// ─────────────────────────────────────────────────────────────────────────────

const PLATFORMS = [
    { value: "all",         label: "All Platforms" },
    { value: "telegram",    label: "Telegram" },
    { value: "youtube",     label: "YouTube" },
    { value: "facebook",    label: "Facebook" },
    { value: "instagram",   label: "Instagram" },
    { value: "linkedin",    label: "LinkedIn" },
    { value: "twitter",     label: "Twitter / X" },
    { value: "reddit",      label: "Reddit" },
    { value: "pinterest",   label: "Pinterest" },
    { value: "snapchat",    label: "Snapchat" },
    { value: "whatsapp",    label: "WhatsApp" },
    { value: "tiktok",      label: "TikTok" },
    { value: "mastodon",    label: "Mastodon" },
    { value: "baidu_tieba", label: "Baidu Tieba" },
    { value: "baidu_video", label: "Baidu Video" },
    { value: "baidu_image", label: "Baidu Image" },
    { value: "discord",     label: "Discord" },
    { value: "truthsocial", label: "TruthSocial" },
    { value: "weibo",       label: "Weibo" },
    { value: "chirpwire",   label: "ChirpWire" },
    { value: "element",     label: "Element" },
    { value: "rocketchat",  label: "Rocket.Chat" },
    { value: "truecaller",  label: "Truecaller" },
    { value: "wechat",      label: "WeChat" },
];

// ─────────────────────────────────────────────────────────────────────────────
// Helpers
// ─────────────────────────────────────────────────────────────────────────────

function formatNumber(n: number): string {
    if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
    if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`;
    return String(n);
}

function formatDate(iso: string | null | undefined): string {
    return formatIst(iso, "utc", "—");
}

function formatMs(ms: number): string {
    if (ms >= 60_000) return `${(ms / 60_000).toFixed(1)} min`;
    if (ms >= 1_000) return `${(ms / 1_000).toFixed(1)} s`;
    return `${Math.round(ms)} ms`;
}

function formatPercent(count: number, total: number): string {
    const pct = (count / total) * 100;
    if (pct > 0 && pct < 0.1) return "<0.1%";
    return `${pct.toFixed(1)}%`;
}

// ─────────────────────────────────────────────────────────────────────────────
// Sub-components
// ─────────────────────────────────────────────────────────────────────────────

interface StatTileProps {
    label: string;
    value: string;
    icon: ReactNode;
    color: string;
    subtitle?: string;
}

function StatTile({ label, value, color, subtitle }: Omit<StatTileProps, "icon">) {
    return (
        <Box
            sx={{
                p: 2,
                borderRadius: 1.25,
                bgcolor: `${color}12`,
                border: `1.5px solid ${color}30`,
                display: "flex",
                flexDirection: "column",
                gap: 0.5,
                minWidth: 0,
                width: "100%",
                height: "100%",
                boxSizing: "border-box",
            }}
        >
            <Typography variant="h5" sx={{ fontWeight: 800, lineHeight: 1 }}>
                {value}
            </Typography>

            <Typography variant="caption" color="text.secondary" sx={{ fontWeight: 700, textTransform: "uppercase", letterSpacing: 0.5 }}>
                {label}
            </Typography>

            {subtitle && (
                <Typography variant="caption" color="text.disabled">
                    {subtitle}
                </Typography>
            )}
        </Box>
    );
}

// ─────────────────────────────────────────────────────────────────────────────
// Language Breakdown table
// ─────────────────────────────────────────────────────────────────────────────

function LanguageBreakdownTable({ data }: { data: LanguageBreakdownItem[] }) {
    const total = data.reduce((sum, r) => sum + r.row_count, 0) || 1;

    return (
        <TableContainer>
            <Table size="small">
                <TableHead>
                    <TableRow>
                        <TableCell sx={{ fontWeight: 700, color: "text.secondary", fontSize: 12 }}>Detected Language</TableCell>
                        <TableCell sx={{ fontWeight: 700, color: "text.secondary", fontSize: 12 }}>Rows Translated</TableCell>
                        <TableCell sx={{ fontWeight: 700, color: "text.secondary", fontSize: 12, width: "40%" }}>Distribution Percentage</TableCell>
                    </TableRow>
                </TableHead>
                <TableBody>
                    {data.length === 0 ? (
                        <TableRow>
                            <TableCell colSpan={3} align="center" sx={{ py: 3, color: "text.disabled" }}>
                                No translation data yet
                            </TableCell>
                        </TableRow>
                    ) : (
                        data.map(row => (
                            <TableRow key={row.source_language} hover>
                                <TableCell>
                                    <Stack direction="row" spacing={1} sx={{ alignItems: "center" }}>
                                        <LangIcon sx={{ fontSize: 16, color: "text.secondary" }} />
                                        <Typography variant="body2" sx={{ fontWeight: 600, textTransform: "capitalize" }}>
                                            {row.source_language}
                                        </Typography>
                                    </Stack>
                                </TableCell>
                                <TableCell>
                                    <Typography variant="body2" sx={{ fontWeight: 700 }}>
                                        {formatNumber(row.row_count)}
                                    </Typography>
                                </TableCell>
                                <TableCell>
                                    <Box sx={{ display: "flex", alignItems: "center", gap: 1 }}>
                                        <LinearProgress
                                            variant="determinate"
                                            value={(row.row_count / total) * 100}
                                            sx={{
                                                flexGrow: 1,
                                                height: 6,
                                                borderRadius: 1.25,
                                                bgcolor: "action.hover",
                                                "& .MuiLinearProgress-bar": { borderRadius: 1.25, bgcolor: "#6366f1" },
                                            }}
                                        />
                                        <Typography variant="caption" color="text.secondary" sx={{ minWidth: 40 }}>
                                            {formatPercent(row.row_count, total)}
                                        </Typography>
                                    </Box>
                                </TableCell>
                            </TableRow>
                        ))
                    )}
                </TableBody>
            </Table>
        </TableContainer>
    );
}

// ─────────────────────────────────────────────────────────────────────────────
// Recent Logs table
// ─────────────────────────────────────────────────────────────────────────────

function RecentLogsTable({ data }: { data: TranslationLogEntry[] }) {
    return (
        <TableContainer sx={{ maxHeight: 320, overflowY: "auto", overflowX: "auto" }}>
            <Table size="small" stickyHeader>
                <TableHead>
                    <TableRow>
                        <TableCell sx={{ fontWeight: 700, color: "text.secondary", fontSize: 12 }}>Time</TableCell>
                        <TableCell sx={{ fontWeight: 700, color: "text.secondary", fontSize: 12 }}>Detected → Target</TableCell>
                        <TableCell sx={{ fontWeight: 700, color: "text.secondary", fontSize: 12 }}>Rows</TableCell>
                        <TableCell sx={{ fontWeight: 700, color: "text.secondary", fontSize: 12 }}>Chars</TableCell>
                        <TableCell sx={{ fontWeight: 700, color: "text.secondary", fontSize: 12 }}>Words</TableCell>
                        <TableCell sx={{ fontWeight: 700, color: "text.secondary", fontSize: 12 }}>Latency</TableCell>
                        <TableCell sx={{ fontWeight: 700, color: "text.secondary", fontSize: 12 }}>Status</TableCell>
                    </TableRow>
                </TableHead>
                <TableBody>
                    {data.length === 0 ? (
                        <TableRow>
                            <TableCell colSpan={7} align="center" sx={{ py: 3, color: "text.disabled" }}>
                                No log entries yet
                            </TableCell>
                        </TableRow>
                    ) : (
                        data.map(entry => (
                            <TableRow key={entry.id} hover>
                                <TableCell>
                                    <Tooltip title={formatIst(entry.created_at, "utc", "")} placement="top">
                                        <Typography variant="caption" color="text.secondary">
                                            {formatDate(entry.created_at)}
                                        </Typography>
                                    </Tooltip>
                                </TableCell>
                                <TableCell>
                                    <Typography variant="caption" sx={{ fontWeight: 600, textTransform: "capitalize" }}>
                                        {entry.source_language ?? "auto"} → {entry.target_language}
                                    </Typography>
                                </TableCell>
                                <TableCell>
                                    <Typography variant="body2" sx={{ fontWeight: 700 }}>
                                        {entry.rows_translated}
                                    </Typography>
                                </TableCell>
                                <TableCell>
                                    <Typography variant="caption">
                                        {formatNumber(entry.characters_count)}
                                    </Typography>
                                </TableCell>
                                <TableCell>
                                    <Typography variant="caption">
                                        {formatNumber(entry.words_count)}
                                    </Typography>
                                </TableCell>
                                <TableCell>
                                    <Typography variant="caption">
                                        {formatMs(entry.latency_ms)}
                                    </Typography>
                                </TableCell>
                                <TableCell>
                                    <Chip
                                        size="small"
                                        label={entry.status}
                                        color={entry.status === "success" ? "success" : "error"}
                                        icon={entry.status === "success" ? <CheckIcon /> : <ErrorIcon />}
                                        sx={{ fontWeight: 700, fontSize: 11, height: 22 }}
                                    />
                                </TableCell>
                            </TableRow>
                        ))
                    )}
                </TableBody>
            </Table>
        </TableContainer>
    );
}

// ─────────────────────────────────────────────────────────────────────────────
// Main export
// ─────────────────────────────────────────────────────────────────────────────

export default function TranslationStatsCard() {

    // ── Platform filter state ───────────────────────────────────────────────
    const [platform, setPlatform] = useState<string>("all");

    const handlePlatformChange = (e: SelectChangeEvent) => {
        setPlatform(e.target.value);
    };

    // ── Data queries (all re-run when platform changes) ─────────────────────
    const {
        data: stats,
        isLoading: statsLoading,
    } = useQuery<TranslationStats>({
        queryKey: ["translation-stats", platform],
        queryFn: () => getTranslationStats(platform),
        refetchInterval: 30_000,
    });

    const {
        data: langBreakdown = [],
        isLoading: langLoading,
    } = useQuery<LanguageBreakdownItem[]>({
        queryKey: ["translation-language-breakdown", platform],
        queryFn: () => getLanguageBreakdown(platform),
        refetchInterval: 30_000,
    });

    const {
        data: recentLogs = [],
        isLoading: logsLoading,
    } = useQuery<TranslationLogEntry[]>({
        queryKey: ["translation-recent-logs", platform],
        queryFn: () => getRecentTranslationLogs(10, 0, platform),
        refetchInterval: 30_000,
    });

    const ALLOWED_LANG_CODES = new Set([
        // English excluded — passthrough rows are not real translations
        "zh", "chinese", "zh-cn", "zh-tw", "zh-hk", "zh-hn", "zh-hans", "zh-hant", "zh_cn", "zho", "chi",
        "as", "assamese", "hi", "hindi", "ne", "nepali",
        "ru", "russian", "pa", "punjabi", "ar", "arabic", "ur", "urdu",
        "mni", "manipuri", "ta", "tamil", "te", "telugu", "bn", "bengali",
        "kn", "kannada", "my", "burmese", "bal", "baluchi", "ps", "pashto",
        "ml", "malayalam"
    ]);

    const filteredRecentLogs = recentLogs.filter(entry => {
        // Reject null / "auto" source — these are English passthrough rows
        if (!entry.source_language) return false;
        const srcLower = entry.source_language.toLowerCase();
        if (srcLower === "auto" || srcLower === "en" || srcLower === "english") return false;
        // Also reject zero-char/zero-word entries (English dumped via SQL)
        if ((entry.characters_count ?? 0) === 0 && (entry.words_count ?? 0) === 0) return false;
        const baseCode = srcLower.split("-")[0].split("_")[0];
        return ALLOWED_LANG_CODES.has(srcLower) || ALLOWED_LANG_CODES.has(baseCode);
    });

    const isLoading = statsLoading || langLoading || logsLoading;

    // ── Summary tiles data ──────────────────────────────────────────────────
    const tiles: StatTileProps[] = [
        {
            label: "Rows Translated",
            value: isLoading ? "—" : formatNumber(stats?.total_rows_translated ?? 0),
            icon: <TranslateIcon />,
            color: "#6366f1",
            subtitle: stats?.last_run ? `Last run: ${formatDate(stats.last_run)}` : undefined,
        },
        {
            label: "Characters",
            value: isLoading ? "—" : formatNumber(stats?.total_characters ?? 0),
            icon: <CharsIcon />,
            color: "#6366f1",
        },
        {
            label: "Words",
            value: isLoading ? "—" : formatNumber(stats?.total_words ?? 0),
            icon: <WordsIcon />,
            color: "#6366f1",
        },
        {
            label: "Avg Latency",
            value: isLoading ? "—" : formatMs(stats?.avg_latency_ms ?? 0),
            icon: <SpeedIcon />,
            color: "#6366f1",
            subtitle: "per batch",
        },
        {
            label: "Success Rate",
            value: isLoading ? "—" : `${stats?.success_rate ?? 0}%`,
            icon: <CheckIcon />,
            color: "#6366f1",
            subtitle: stats
                ? `${stats.success_count} ok · ${stats.failed_count} failed`
                : undefined,
        },
    ];

    const selectedLabel = PLATFORMS.find(p => p.value === platform)?.label ?? "All Platforms";

    return (
        <Card
            elevation={0}
            sx={{
                border: 1,
                borderColor: "divider",
                borderRadius: 1.25,
            }}
        >
            <CardContent sx={{ p: 3 }}>

                {/* ── Header ──────────────────────────────────────────────── */}
                <Stack direction="row" sx={{ alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 2, mb: 3, width: "100%" }}>
                    <Stack direction="row" spacing={1.5} sx={{ alignItems: "center", flex: "1 1 260px", minWidth: 0 }}>
                        <Box>
                            <Typography variant="h4" sx={{ fontWeight: 800, fontSize: { xs: "1.25rem", sm: "1.45rem", md: "1.65rem" } }}>
                                Translation Pipeline Overview
                            </Typography>
                        </Box>
                    </Stack>

                    {/* ── Platform Dropdown ─────────────────────────────────── */}
                    <FormControl size="small" sx={{ minWidth: { xs: "100%", sm: 180 }, flexShrink: 0 }}>
                        <InputLabel id="platform-select-label" sx={{ fontSize: 13, display: "flex", alignItems: "center", gap: 0.5 }}>
                            <FilterIcon sx={{ fontSize: 14 }} /> Platform
                        </InputLabel>
                        <Select
                            labelId="platform-select-label"
                            id="platform-select"
                            value={platform}
                            label="Platform"
                            onChange={handlePlatformChange}
                            sx={{ fontSize: 13, borderRadius: 1 }}
                        >
                            {PLATFORMS.map(p => (
                                <MenuItem key={p.value} value={p.value} sx={{ fontSize: 13 }}>
                                    {p.label}
                                </MenuItem>
                            ))}
                        </Select>
                    </FormControl>
                </Stack>

                {/* ── Platform Badge ───────────────────────────────────────── */}
                {platform !== "all" && (
                    <Box sx={{ mb: 2 }}>
                        <Chip
                            label={`Showing: ${selectedLabel}`}
                            size="small"
                            color="primary"
                            variant="outlined"
                            sx={{ fontWeight: 600, fontSize: 12 }}
                            onDelete={() => setPlatform("all")}
                        />
                    </Box>
                )}

                {/* ── Summary tiles ────────────────────────────────────────── */}
                {isLoading ? (
                    <Grid container spacing={2} sx={{ mb: 3 }}>
                        {Array.from({ length: 5 }).map((_, i) => (
                            <Grid key={i} size={{ xs: 12, sm: 6, md: 4, lg: 2.4 }}>
                                <Skeleton variant="rounded" height={110} />
                            </Grid>
                        ))}
                    </Grid>
                ) : (
                    <Grid container spacing={2} sx={{ mb: 3 }}>
                        {tiles.map(tile => (
                            <Grid key={tile.label} size={{ xs: 12, sm: 6, md: 4, lg: 2.4 }} sx={{ display: "flex" }}>
                                <StatTile {...tile} />
                            </Grid>
                        ))}
                    </Grid>
                )}

                <Divider sx={{ mb: 3 }} />

                {/* ── Language Breakdown + Recent Logs ─────────────────────── */}
                <Grid container spacing={3}>

                    {/* Language Breakdown */}
                    <Grid size={{ xs: 12, md: 5 }}>
                        <Typography
                            variant="subtitle2"
                            sx={{ fontWeight: 700, mb: 1.5, display: "flex", alignItems: "center", gap: 0.75 }}
                        >
                            Top detected Language Breakdown
                        </Typography>

                        {langLoading ? (
                            <Stack spacing={1}>
                                {Array.from({ length: 4 }).map((_, i) => (
                                    <Skeleton key={i} variant="rounded" height={36} />
                                ))}
                            </Stack>
                        ) : (
                            <LanguageBreakdownTable data={langBreakdown} />
                        )}
                    </Grid>

                    {/* Recent Logs */}
                    <Grid size={{ xs: 12, md: 7 }}>
                        <Typography
                            variant="subtitle2"
                            sx={{ fontWeight: 700, mb: 1.5, display: "flex", alignItems: "center", gap: 0.75 }}
                        >
                            Active Translation Logs
                            <Chip
                                label="live"
                                size="small"
                                color="success"
                                sx={{ ml: 1, height: 18, fontSize: 10, fontWeight: 700 }}
                            />
                        </Typography>

                        {logsLoading ? (
                            <Stack spacing={1}>
                                {Array.from({ length: 5 }).map((_, i) => (
                                    <Skeleton key={i} variant="rounded" height={36} />
                                ))}
                            </Stack>
                        ) : (
                            <RecentLogsTable data={filteredRecentLogs} />
                        )}
                    </Grid>

                </Grid>

            </CardContent>
        </Card>
    );
}
