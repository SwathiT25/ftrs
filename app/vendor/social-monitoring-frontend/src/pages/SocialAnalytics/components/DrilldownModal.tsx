import React, { useEffect, useState } from "react";
import {
    Dialog,
    DialogTitle,
    DialogContent,
    DialogActions,
    Button,
    Box,
    Typography,
    Chip,
    CircularProgress,
    IconButton,
    Alert,
} from "@mui/material";
import { Close, Whatshot, Tag, AccessTime, ExpandMore, Translate } from "@mui/icons-material";
import { fetchDrilldownPosts } from "../../../services/socialSignal";
import type { DrilldownPost } from "../../../services/socialSignal";
import { formatDateTime } from "../../../utils/dateTime";

interface DrilldownModalProps {
    open: boolean;
    onClose: () => void;
    view: string;
    drillKey: string;
    title: string;
    fromDate?: string;
    toDate?: string;
    sentiment?: string;
}

export const DrilldownModal: React.FC<DrilldownModalProps> = ({
    open,
    onClose,
    view,
    drillKey,
    title,
    fromDate,
    toDate,
    sentiment,
}) => {
    const [loading, setLoading] = useState<boolean>(false);
    const [loadingMore, setLoadingMore] = useState<boolean>(false);
    const [posts, setPosts] = useState<DrilldownPost[]>([]);
    const [hasMore, setHasMore] = useState<boolean>(true);
    const [error, setError] = useState<string | null>(null);
    const [expandedTranslations, setExpandedTranslations] = useState<Record<string, boolean>>({});

    const toggleTranslation = (key: string) => {
        setExpandedTranslations((prev) => ({ ...prev, [key]: !prev[key] }));
    };

    useEffect(() => {
        if (!open || !drillKey) return;

        setLoading(true);
        setError(null);
        setHasMore(true);
        setExpandedTranslations({});

        fetchDrilldownPosts({
            view: view || "topics",
            key: drillKey,
            from_date: fromDate,
            to_date: toDate,
            sentiment: sentiment,
            limit: 50,
            offset: 0,
        })
            .then((res) => {
                const fetched = res.posts || [];
                setPosts(fetched);
                setHasMore(fetched.length >= 50);
            })
            .catch((err) => {
                console.error("Failed to fetch drilldown posts:", err);
                setError(err.response?.data?.detail || "Could not load posts for this target.");
            })
            .finally(() => setLoading(false));
    }, [open, view, drillKey, fromDate, toDate, sentiment]);

    const handleShowMore = () => {
        if (loadingMore || !hasMore) return;
        setLoadingMore(true);

        fetchDrilldownPosts({
            view: view || "topics",
            key: drillKey,
            from_date: fromDate,
            to_date: toDate,
            sentiment: sentiment,
            limit: 50,
            offset: posts.length,
        })
            .then((res) => {
                const newPosts = res.posts || [];
                setPosts((prev) => [...prev, ...newPosts]);
                setHasMore(newPosts.length >= 50);
            })
            .catch((err) => {
                console.error("Failed to fetch more drilldown posts:", err);
            })
            .finally(() => setLoadingMore(false));
    };

    return (
        <Dialog
            open={open}
            onClose={onClose}
            maxWidth="md"
            fullWidth
            slotProps={{
                paper: {
                    sx: {
                        bgcolor: "#0A1128",
                        color: "#f8fafc",
                        border: "1px solid rgba(59, 130, 246, 0.35)",
                        borderRadius: 2.5,
                        boxShadow: "0 25px 50px -12px rgba(0, 0, 0, 0.75)",
                    },
                },
            }}
        >
            <DialogTitle
                sx={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    borderBottom: "1px solid rgba(59, 130, 246, 0.2)",
                    pb: 1.5,
                }}
            >
                <Box>
                    <Typography sx={{ fontWeight: 700, fontSize: "1.1rem", color: "#ffffff" }}>
                        {title || `Posts for: ${drillKey}`}
                    </Typography>
                    <Typography sx={{ fontSize: "0.75rem", color: "#94a3b8", mt: 0.25 }}>
                        Inspecting verified posts from production intelligence stream ({posts.length} loaded)
                    </Typography>
                </Box>
                <IconButton onClick={onClose} sx={{ color: "#94a3b8", "&:hover": { color: "#ffffff" } }}>
                    <Close fontSize="small" />
                </IconButton>
            </DialogTitle>

            <DialogContent sx={{ p: 2.5, maxHeight: "65vh" }}>
                {loading ? (
                    <Box sx={{ display: "flex", flexDirection: "column", alignItems: "center", py: 8, gap: 1.5 }}>
                        <CircularProgress size={36} sx={{ color: "#3B82F6" }} />
                        <Typography sx={{ fontSize: "0.85rem", color: "#94a3b8" }}>
                            Retrieving live telemetry posts...
                        </Typography>
                    </Box>
                ) : error ? (
                    <Alert severity="error" sx={{ bgcolor: "rgba(239, 68, 68, 0.15)", color: "#fca5a5" }}>
                        {error}
                    </Alert>
                ) : posts.length === 0 ? (
                    <Box sx={{ py: 6, textAlign: "center" }}>
                        <Typography sx={{ color: "#94a3b8", fontSize: "0.9rem" }}>
                            No individual posts found matching the specified parameters.
                        </Typography>
                    </Box>
                ) : (
                    <Box sx={{ display: "flex", flexDirection: "column", gap: 1.5 }}>
                        {posts.map((p, idx) => (
                            <Box
                                key={p.post_uid ? `${p.post_uid}-${idx}` : idx}
                                sx={{
                                    p: 2,
                                    borderRadius: 2,
                                    bgcolor: "rgba(15, 26, 56, 0.5)",
                                    border: "1px solid rgba(59, 130, 246, 0.2)",
                                    transition: "all 0.15s ease",
                                    "&:hover": {
                                        borderColor: "rgba(59, 130, 246, 0.4)",
                                        bgcolor: "rgba(15, 26, 56, 0.75)",
                                    },
                                }}
                            >
                                {/* Top Header: Platform, Author, Timestamp, Tone Badge */}
                                <Box sx={{ display: "flex", alignItems: "center", justifyContent: "space-between", mb: 1 }}>
                                    <Box sx={{ display: "flex", alignItems: "center", gap: 1 }}>
                                        <Chip
                                            label={p.platform.toUpperCase()}
                                            size="small"
                                            sx={{
                                                bgcolor: "rgba(59, 130, 246, 0.15)",
                                                color: "#60a5fa",
                                                fontWeight: 700,
                                                fontSize: "0.7rem",
                                                height: 20,
                                                border: "1px solid rgba(59, 130, 246, 0.3)",
                                            }}
                                        />
                                        <Typography sx={{ fontWeight: 600, fontSize: "0.85rem", color: "#f8fafc" }}>
                                            {p.author_name || "Unknown Author"}
                                        </Typography>
                                        {p.virality_percentile > 0.8 && (
                                            <Chip
                                                icon={<Whatshot sx={{ "&&": { color: "#f59e0b", fontSize: 13 } }} />}
                                                label="Viral Breakout"
                                                size="small"
                                                sx={{
                                                    bgcolor: "rgba(245, 158, 11, 0.15)",
                                                    color: "#f59e0b",
                                                    fontWeight: 600,
                                                    fontSize: "0.68rem",
                                                    height: 18,
                                                }}
                                            />
                                        )}
                                    </Box>

                                    <Box sx={{ display: "flex", alignItems: "center", gap: 1 }}>
                                        {p.posted_at && (
                                            <Box sx={{ display: "flex", alignItems: "center", gap: 0.5, color: "#94a3b8", fontSize: "0.72rem" }}>
                                                <AccessTime sx={{ fontSize: 13 }} />
                                                {formatDateTime(p.posted_at, "utc")}
                                            </Box>
                                        )}
                                    </Box>
                                </Box>

                                {/* Metrics Summary */}
                                <Box sx={{ display: "flex", gap: 2, mb: 1, color: "#94a3b8", fontSize: "0.75rem" }}>
                                    {p.views !== null && p.views !== undefined && (
                                        <span>Views: <strong style={{ color: "#e2e8f0" }}>{p.views.toLocaleString()}</strong></span>
                                    )}
                                    {p.likes !== null && p.likes !== undefined && (
                                        <span>Likes: <strong style={{ color: "#e2e8f0" }}>{p.likes.toLocaleString()}</strong></span>
                                    )}
                                    {p.comments !== null && p.comments !== undefined && (
                                        <span>Comments: <strong style={{ color: "#e2e8f0" }}>{p.comments.toLocaleString()}</strong></span>
                                    )}
                                    {p.engagement > 0 && (
                                        <span>Engagement: <strong style={{ color: "#38bdf8" }}>{p.engagement.toLocaleString()}</strong></span>
                                    )}
                                </Box>

                                {/* Topic & Subtopic Tag */}
                                {p.topic && (
                                    <Box sx={{ display: "flex", alignItems: "center", gap: 0.5, color: "#cbd5e1", fontSize: "0.78rem", mb: 1 }}>
                                        <Tag sx={{ fontSize: 14, color: "#3B82F6" }} />
                                        <span style={{ fontWeight: 600 }}>{p.topic}</span>
                                        {p.subtopic && <span style={{ color: "#94a3b8" }}>/ {p.subtopic}</span>}
                                    </Box>
                                )}

                                {/* Full Post Text + View Translation Toggle */}
                                {p.text ? (
                                    <Box sx={{ my: 1 }}>
                                        <Box
                                            sx={{
                                                p: 1.35,
                                                borderRadius: 1.5,
                                                bgcolor: "rgba(10, 17, 40, 0.65)",
                                                border: "1px solid rgba(255, 255, 255, 0.08)",
                                                color: "#e2e8f0",
                                                fontSize: "0.85rem",
                                                lineHeight: 1.55,
                                                whiteSpace: "pre-wrap",
                                                wordBreak: "break-word",
                                                maxHeight: 260,
                                                overflowY: "auto",
                                            }}
                                        >
                                            {p.text}
                                        </Box>

                                        {/* View Translation Button & Collapsible Translation Panel */}
                                        {(() => {
                                            const rowKey = p.post_uid ? `${p.post_uid}-${idx}` : String(idx);
                                            const isOpen = !!expandedTranslations[rowKey];
                                            const hasTranslation = Boolean(p.translated_text && p.translated_text.trim());
                                            return (
                                                <Box sx={{ mt: 0.85 }}>
                                                    <Button
                                                        size="small"
                                                        variant={isOpen ? "contained" : "outlined"}
                                                        startIcon={<Translate sx={{ fontSize: 15 }} />}
                                                        onClick={() => toggleTranslation(rowKey)}
                                                        sx={{
                                                            textTransform: "none",
                                                            fontSize: "0.75rem",
                                                            fontWeight: 600,
                                                            py: 0.25,
                                                            px: 1.25,
                                                            borderRadius: 1.5,
                                                            color: isOpen ? "#ffffff" : "#38bdf8",
                                                            borderColor: "rgba(56, 189, 248, 0.4)",
                                                            bgcolor: isOpen ? "#0284c7" : "rgba(56, 189, 248, 0.08)",
                                                            "&:hover": {
                                                                bgcolor: isOpen ? "#0369a1" : "rgba(56, 189, 248, 0.18)",
                                                                borderColor: "#38bdf8",
                                                            },
                                                        }}
                                                    >
                                                        {isOpen ? "Hide Translation" : "View Translation"}
                                                    </Button>

                                                    {isOpen && (
                                                        <Box
                                                            sx={{
                                                                mt: 0.85,
                                                                p: 1.35,
                                                                borderRadius: 1.5,
                                                                bgcolor: "rgba(2, 132, 199, 0.12)",
                                                                border: "1px solid rgba(56, 189, 248, 0.35)",
                                                                color: "#f0f9ff",
                                                                fontSize: "0.84rem",
                                                                lineHeight: 1.55,
                                                                whiteSpace: "pre-wrap",
                                                                wordBreak: "break-word",
                                                                maxHeight: 260,
                                                                overflowY: "auto",
                                                            }}
                                                        >
                                                            <Typography
                                                                sx={{
                                                                    fontSize: "0.68rem",
                                                                    fontWeight: 700,
                                                                    letterSpacing: "0.06em",
                                                                    color: "#38bdf8",
                                                                    textTransform: "uppercase",
                                                                    mb: 0.5,
                                                                }}
                                                            >
                                                                English Translation
                                                            </Typography>
                                                            {hasTranslation
                                                                ? p.translated_text
                                                                : "No separate translation available (post may already be in English or pending translation)."}
                                                        </Box>
                                                    )}
                                                </Box>
                                            );
                                        })()}
                                    </Box>
                                ) : (
                                    <Typography sx={{ fontStyle: "italic", color: "#64748b", fontSize: "0.8rem", my: 0.5 }}>
                                        (no text content captured for this record)
                                    </Typography>
                                )}

                                {/* Source URL Link */}
                                {p.url && (
                                    <Box sx={{ mt: 1, mb: 0.5 }}>
                                        <a
                                            href={p.url}
                                            target="_blank"
                                            rel="noopener noreferrer"
                                            style={{
                                                color: "#38bdf8",
                                                fontSize: "0.78rem",
                                                fontWeight: 600,
                                                textDecoration: "none",
                                                display: "inline-flex",
                                                alignItems: "center",
                                                gap: "4px",
                                            }}
                                            onMouseEnter={(e) => (e.currentTarget.style.textDecoration = "underline")}
                                            onMouseLeave={(e) => (e.currentTarget.style.textDecoration = "none")}
                                        >
                                            Open source ↗
                                        </a>
                                    </Box>
                                )}

                                <Box sx={{ display: "flex", alignItems: "center", justifyContent: "space-between", mt: 1, pt: 1, borderTop: "1px solid rgba(255, 255, 255, 0.05)" }}>
                                    <Typography sx={{ fontSize: "0.72rem", color: "#64748b", fontFamily: "monospace" }}>
                                        UID: {p.post_uid || p.native_id}
                                    </Typography>
                                    <Typography sx={{ fontSize: "0.72rem", color: p.tone_score > 0 ? "#4ade80" : p.tone_score < 0 ? "#f87171" : "#94a3b8" }}>
                                        Tone: {Number(p.tone_score).toFixed(2)}
                                    </Typography>
                                </Box>
                            </Box>
                        ))}

                        {/* Show More Button at bottom of post list */}
                        {hasMore && (
                            <Box sx={{ display: "flex", justifyContent: "center", py: 2 }}>
                                <Button
                                    onClick={handleShowMore}
                                    disabled={loadingMore}
                                    variant="outlined"
                                    startIcon={loadingMore ? <CircularProgress size={16} sx={{ color: "#38bdf8" }} /> : <ExpandMore />}
                                    sx={{
                                        color: "#38bdf8",
                                        borderColor: "rgba(56, 189, 248, 0.4)",
                                        textTransform: "none",
                                        fontWeight: 600,
                                        fontSize: "0.84rem",
                                        px: 3,
                                        py: 0.8,
                                        borderRadius: 2,
                                        bgcolor: "rgba(56, 189, 248, 0.08)",
                                        "&:hover": {
                                            bgcolor: "rgba(56, 189, 248, 0.18)",
                                            borderColor: "#38bdf8",
                                        },
                                    }}
                                >
                                    {loadingMore ? "Loading more posts..." : "Show More Posts (+50)"}
                                </Button>
                            </Box>
                        )}

                        {!hasMore && posts.length > 0 && (
                            <Box sx={{ textAlign: "center", py: 1.5, color: "#64748b", fontSize: "0.78rem" }}>
                                All available posts loaded ({posts.length} total)
                            </Box>
                        )}
                    </Box>
                )}
            </DialogContent>

            <DialogActions sx={{ p: 2, borderTop: "1px solid rgba(59, 130, 246, 0.2)", display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <Box>
                    {hasMore && !loading && (
                        <Button
                            onClick={handleShowMore}
                            disabled={loadingMore}
                            variant="outlined"
                            size="small"
                            sx={{
                                color: "#38bdf8",
                                borderColor: "rgba(56, 189, 248, 0.3)",
                                textTransform: "none",
                                fontWeight: 600,
                                fontSize: "0.8rem",
                                bgcolor: "rgba(56, 189, 248, 0.05)",
                                "&:hover": {
                                    bgcolor: "rgba(56, 189, 248, 0.15)",
                                    borderColor: "#38bdf8",
                                },
                            }}
                        >
                            {loadingMore ? "Loading..." : "Show More (+50)"}
                        </Button>
                    )}
                </Box>
                <Button
                    onClick={onClose}
                    variant="contained"
                    sx={{
                        bgcolor: "#2563eb",
                        color: "#ffffff",
                        textTransform: "none",
                        fontWeight: 600,
                        fontSize: "0.82rem",
                        "&:hover": { bgcolor: "#1d4ed8" },
                    }}
                >
                    Close
                </Button>
            </DialogActions>
        </Dialog>
    );
};
