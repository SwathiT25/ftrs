import { useState, useMemo, useEffect, useRef } from "react";
import {
    Box,
    Typography,
    TextField,
    Button,
    Chip,
    Table,
    TableHead,
    TableBody,
    TableRow,
    TableCell,
    Dialog,
    IconButton,
    Tooltip,
} from "@mui/material";
import {
    MenuBookRounded,
    Search as SearchIcon,
    Clear as ClearIcon,
    Close as CloseIcon,
    InfoOutlined,
    LightbulbOutlined,
    WarningAmberOutlined,
    CheckCircleOutlined,
    OpenInFull,
} from "@mui/icons-material";
import { HELP_INDEX, HELP_SECTIONS } from "./helpData";
import type { ContentBlockImage, ContentBlockCallout } from "./helpData";

export default function HelpPage() {
    const [searchQuery, setSearchQuery] = useState("");
    const [activeSectionId, setActiveSectionId] = useState(HELP_INDEX[0]?.id || "intro");
    const [selectedModalImage, setSelectedModalImage] = useState<{ src: string; caption: string } | null>(null);
    const contentRef = useRef<HTMLDivElement>(null);

    // Scroll to section on click from Table of Contents
    const handleScrollTo = (sectionId: string, subId: string | null = null) => {
        const targetId = subId ? `sub-${subId}` : `sec-${sectionId}`;
        const el = document.getElementById(targetId);
        if (el) {
            el.scrollIntoView({ behavior: "smooth", block: "start" });
            setActiveSectionId(sectionId);
        }
    };

    // Filter sections based on search query
    const filteredSections = useMemo(() => {
        const q = searchQuery.trim().toLowerCase();
        if (!q) return HELP_SECTIONS;

        return HELP_SECTIONS.map((sec) => {
            const matchSec = sec.title.toLowerCase().includes(q) || sec.badge.toLowerCase().includes(q);
            const filteredSubs = sec.subsections.filter((sub) => {
                const matchTitle = sub.title.toLowerCase().includes(q);
                const matchPurpose = sub.purpose?.toLowerCase().includes(q);
                const matchWhy = sub.whyItIsThere?.toLowerCase().includes(q);
                const matchHow = sub.howToUse?.some((h) => h.toLowerCase().includes(q));
                const matchContent = sub.content?.some((p) => {
                    if (typeof p === "string") return p.toLowerCase().includes(q);
                    if (p && typeof p === "object") {
                        if ("text" in p) return p.text.toLowerCase().includes(q);
                        if ("caption" in p) return p.caption.toLowerCase().includes(q);
                    }
                    return false;
                });
                const matchTable = sub.table?.rows.some((row) =>
                    row.some((cell) => typeof cell === "string" && cell.toLowerCase().includes(q))
                );
                return matchTitle || matchPurpose || matchWhy || matchHow || matchContent || matchTable;
            });

            if (matchSec || filteredSubs.length > 0) {
                return {
                    ...sec,
                    subsections: matchSec ? sec.subsections : filteredSubs,
                };
            }
            return null;
        }).filter(Boolean) as typeof HELP_SECTIONS;
    }, [searchQuery]);

    // Track scroll position to update active TOC section
    useEffect(() => {
        const handleScroll = () => {
            if (!contentRef.current) return;
            const headers = contentRef.current.querySelectorAll<HTMLElement>("[data-section-id]");
            let currentId = HELP_INDEX[0]?.id;
            const scrollPos = contentRef.current.scrollTop + 140;

            headers.forEach((header) => {
                const top = header.offsetTop;
                if (scrollPos >= top) {
                    const id = header.getAttribute("data-section-id");
                    if (id) currentId = id;
                }
            });
            if (currentId) {
                setActiveSectionId(currentId);
            }
        };

        const container = contentRef.current;
        if (container) {
            container.addEventListener("scroll", handleScroll, { passive: true });
            return () => container.removeEventListener("scroll", handleScroll);
        }
    }, []);

    // Text highlight helper
    const renderHighlightedText = (text?: string) => {
        if (!text) return null;
        if (!searchQuery.trim()) return text;
        const parts = text.split(new RegExp(`(${searchQuery.replace(/[-/\\^$*+?.()|[\]{}]/g, "\\$&")})`, "gi"));
        return parts.map((part, i) =>
            part.toLowerCase() === searchQuery.trim().toLowerCase() ? (
                <Box
                    component="mark"
                    key={i}
                    sx={{
                        bgcolor: "rgba(234, 179, 8, 0.3)",
                        color: "#fef08a",
                        px: 0.5,
                        borderRadius: "2px",
                        fontWeight: 700,
                    }}
                >
                    {part}
                </Box>
            ) : (
                part
            )
        );
    };

    return (
        <Box
            sx={{
                height: "100%",
                width: "100%",
                display: "flex",
                flexDirection: "column",
                overflow: "hidden",
                bgcolor: (theme) => (theme.palette.mode === "dark" ? "#04080B" : "grey.50"),
                color: (theme) => (theme.palette.mode === "dark" ? "#EEEEF5" : "grey.900"),
                fontFamily: '"Inter", system-ui, sans-serif',
            }}
        >
            {/* ── TOP HEADER BAR ── */}
            <Box
                component="header"
                sx={{
                    flexShrink: 0,
                    px: 3,
                    py: 1.75,
                    borderBottom: 1,
                    borderColor: (theme) => (theme.palette.mode === "dark" ? "#1A2C4D" : "divider"),
                    bgcolor: (theme) => (theme.palette.mode === "dark" ? "rgba(10, 19, 40, 0.95)" : "rgba(255, 255, 255, 0.95)"),
                    backdropFilter: "blur(8px)",
                    display: "flex",
                    flexWrap: "wrap",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: 2,
                    zIndex: 20,
                }}
            >
                {/* Title & Icon */}
                <Box sx={{ display: "flex", alignItems: "center", gap: 1.75 }}>
                    <Box
                        sx={{
                            width: 38,
                            height: 38,
                            borderRadius: "10px",
                            background: "linear-gradient(135deg, #2563EB 0%, #4F46E5 100%)",
                            display: "flex",
                            alignItems: "center",
                            justifyContent: "center",
                            color: "#fff",
                            boxShadow: "0 4px 12px rgba(37, 99, 235, 0.25)",
                        }}
                    >
                        <MenuBookRounded sx={{ fontSize: 22 }} />
                    </Box>
                    <Box>
                        <Typography
                            variant="h6"
                            sx={{
                                fontWeight: 700,
                                fontFamily: "monospace",
                                letterSpacing: "0.04em",
                                fontSize: "1.1rem",
                                lineHeight: 1.2,
                            }}
                        >
                            FORTRESS Social Monitoring Documentation
                        </Typography>
                        <Typography variant="caption" sx={{ color: "text.secondary", fontSize: "0.75rem" }}>
                            MOD-10 Intelligence Platform • End-to-End Operational Manual & Playbooks
                        </Typography>
                    </Box>
                </Box>

                {/* Search & Actions */}
                <Box sx={{ display: "flex", alignItems: "center", gap: 2 }}>
                    <TextField
                        size="small"
                        placeholder="Search guide (e.g. Emergence, Virality, Entity)..."
                        value={searchQuery}
                        onChange={(e) => setSearchQuery(e.target.value)}
                        slotProps={{
                            input: {
                                startAdornment: <SearchIcon sx={{ fontSize: 18, color: "text.secondary", mr: 1 }} />,
                                endAdornment: searchQuery ? (
                                    <IconButton size="small" onClick={() => setSearchQuery("")}>
                                        <ClearIcon sx={{ fontSize: 16 }} />
                                    </IconButton>
                                ) : null,
                            },
                        }}
                        sx={{
                            width: { xs: 220, sm: 320 },
                            "& .MuiOutlinedInput-root": {
                                bgcolor: (theme) => (theme.palette.mode === "dark" ? "#060B18" : "#fff"),
                                borderRadius: "8px",
                                fontSize: "0.825rem",
                                borderColor: (theme) => (theme.palette.mode === "dark" ? "#1A2C4D" : "divider"),
                            },
                        }}
                    />
                </Box>
            </Box>

            {/* ── MAIN WORKSPACE: TOC & CONTENT ── */}
            <Box sx={{ flexGrow: 1, display: "flex", overflow: "hidden" }}>
                {/* ── TABLE OF CONTENTS (LEFT PANE) ── */}
                <Box
                    component="nav"
                    sx={{
                        width: { xs: 240, md: 300 },
                        flexShrink: 0,
                        borderRight: 1,
                        borderColor: (theme) => (theme.palette.mode === "dark" ? "#1A2C4D" : "divider"),
                        bgcolor: (theme) => (theme.palette.mode === "dark" ? "#060B18" : "#fff"),
                        display: "flex",
                        flexDirection: "column",
                        overflowY: "auto",
                        p: 2,
                    }}
                >
                    <Box sx={{ display: "flex", alignItems: "center", justifyContent: "space-between", mb: 1.5, px: 0.5 }}>
                        <Typography
                            variant="overline"
                            sx={{
                                fontFamily: "monospace",
                                fontWeight: 700,
                                letterSpacing: "0.15em",
                                color: "primary.main",
                                fontSize: "0.75rem",
                            }}
                        >
                            TABLE OF CONTENTS
                        </Typography>
                        <Chip
                            label={`${HELP_INDEX.length} SECTIONS`}
                            size="small"
                            sx={{
                                height: 20,
                                fontSize: "0.65rem",
                                fontWeight: 700,
                                fontFamily: "monospace",
                                bgcolor: (theme) => (theme.palette.mode === "dark" ? "rgba(37, 99, 235, 0.15)" : "rgba(37, 99, 235, 0.08)"),
                                color: "primary.main",
                            }}
                        />
                    </Box>

                    {/* Section links */}
                    <Box sx={{ display: "flex", flexDirection: "column", gap: 0.5 }}>
                        {HELP_INDEX.map((sec) => {
                            const isActive = activeSectionId === sec.id;
                            return (
                                <Box key={sec.id} sx={{ display: "flex", flexDirection: "column" }}>
                                    <Box
                                        onClick={() => handleScrollTo(sec.id)}
                                        sx={{
                                            py: 0.8,
                                            px: 1.25,
                                            borderRadius: "6px",
                                            cursor: "pointer",
                                            display: "flex",
                                            alignItems: "center",
                                            gap: 1,
                                            transition: "all 0.15s ease",
                                            bgcolor: isActive
                                                ? (theme) => (theme.palette.mode === "dark" ? "rgba(37, 99, 235, 0.18)" : "rgba(37, 99, 235, 0.1)")
                                                : "transparent",
                                            color: isActive ? "primary.main" : "text.primary",
                                            fontWeight: isActive ? 700 : 500,
                                            "&:hover": {
                                                bgcolor: (theme) => (theme.palette.mode === "dark" ? "rgba(255, 255, 255, 0.04)" : "grey.100"),
                                            },
                                        }}
                                    >
                                        <Typography
                                            variant="caption"
                                            sx={{
                                                fontFamily: "monospace",
                                                fontWeight: 700,
                                                color: isActive ? "primary.main" : "text.secondary",
                                                minWidth: 18,
                                            }}
                                        >
                                            {sec.num}.
                                        </Typography>
                                        <Typography variant="body2" sx={{ fontSize: "0.8rem", flexGrow: 1 }} noWrap>
                                            {sec.title}
                                        </Typography>
                                    </Box>

                                    {/* Subsections under active section */}
                                    {isActive && (
                                        <Box sx={{ display: "flex", flexDirection: "column", pl: 3.5, my: 0.5, borderLeft: 1, borderColor: "primary.main", ml: 1.5 }}>
                                            {sec.subsections.map((sub) => (
                                                <Box
                                                    key={sub.id}
                                                    onClick={() => handleScrollTo(sec.id, sub.id)}
                                                    sx={{
                                                        py: 0.4,
                                                        px: 1,
                                                        borderRadius: "4px",
                                                        cursor: "pointer",
                                                        fontSize: "0.75rem",
                                                        color: "text.secondary",
                                                        "&:hover": {
                                                            color: "primary.main",
                                                            bgcolor: (theme) => (theme.palette.mode === "dark" ? "rgba(255, 255, 255, 0.04)" : "grey.100"),
                                                        },
                                                    }}
                                                >
                                                    <Typography variant="caption" sx={{ fontFamily: "monospace", mr: 0.75, opacity: 0.8 }}>
                                                        {sub.num}
                                                    </Typography>
                                                    {sub.title}
                                                </Box>
                                            ))}
                                        </Box>
                                    )}
                                </Box>
                            );
                        })}
                    </Box>
                </Box>

                {/* ── MAIN READING VIEW (RIGHT PANE) ── */}
                <Box
                    ref={contentRef}
                    sx={{
                        flexGrow: 1,
                        overflowY: "auto",
                        p: { xs: 2.5, md: 4 },
                        scrollBehavior: "smooth",
                    }}
                >
                    {filteredSections.length === 0 ? (
                        <Box sx={{ textAlign: "center", py: 8 }}>
                            <Typography variant="h6" sx={{ color: "text.secondary", mb: 1 }}>
                                No results found for &quot;{searchQuery}&quot;
                            </Typography>
                            <Button variant="outlined" size="small" onClick={() => setSearchQuery("")}>
                                Clear Search Filter
                            </Button>
                        </Box>
                    ) : (
                        filteredSections.map((sec) => (
                            <Box
                                key={sec.id}
                                id={`sec-${sec.id}`}
                                data-section-id={sec.id}
                                sx={{
                                    mb: 6,
                                    p: { xs: 2, md: 3.5 },
                                    borderRadius: "14px",
                                    border: 1,
                                    borderColor: (theme) => (theme.palette.mode === "dark" ? "#1A2C4D" : "divider"),
                                    bgcolor: (theme) => (theme.palette.mode === "dark" ? "#0A1128" : "#fff"),
                                    boxShadow: "0 4px 20px rgba(0, 0, 0, 0.05)",
                                }}
                            >
                                {/* Section Header */}
                                <Box sx={{ display: "flex", alignItems: "center", gap: 1.5, mb: 1 }}>
                                    <Chip
                                        label={`SECTION ${sec.num.padStart(2, "0")}`}
                                        size="small"
                                        sx={{
                                            height: 22,
                                            fontSize: "0.65rem",
                                            fontWeight: 700,
                                            fontFamily: "monospace",
                                            letterSpacing: "0.1em",
                                            bgcolor: "rgba(37, 99, 235, 0.2)",
                                            color: "primary.main",
                                            border: 1,
                                            borderColor: "rgba(37, 99, 235, 0.4)",
                                        }}
                                    />
                                    <Chip
                                        label={sec.badge}
                                        size="small"
                                        sx={{
                                            height: 22,
                                            fontSize: "0.65rem",
                                            fontWeight: 600,
                                            bgcolor: (theme) => (theme.palette.mode === "dark" ? "#16223A" : "grey.200"),
                                            color: "text.secondary",
                                        }}
                                    />
                                </Box>

                                <Typography
                                    variant="h5"
                                    sx={{
                                        fontWeight: 800,
                                        mb: 3,
                                        fontSize: { xs: "1.25rem", md: "1.5rem" },
                                        color: "text.primary",
                                        borderBottom: 1,
                                        borderColor: (theme) => (theme.palette.mode === "dark" ? "#1A2C4D" : "divider"),
                                        pb: 1.5,
                                    }}
                                >
                                    {sec.num}. {renderHighlightedText(sec.title)}
                                </Typography>

                                {/* Subsections */}
                                <Box sx={{ display: "flex", flexDirection: "column", gap: 4 }}>
                                    {sec.subsections.map((sub) => (
                                        <Box key={sub.id} id={`sub-${sub.id}`} sx={{ scrollMarginTop: "24px" }}>
                                            <Typography
                                                variant="h6"
                                                sx={{
                                                    fontWeight: 700,
                                                    fontSize: "1.1rem",
                                                    mb: 1.5,
                                                    color: "primary.main",
                                                    display: "flex",
                                                    alignItems: "center",
                                                    gap: 1,
                                                }}
                                            >
                                                <Box
                                                    component="span"
                                                    sx={{
                                                        fontFamily: "monospace",
                                                        px: 1,
                                                        py: 0.2,
                                                        borderRadius: "4px",
                                                        bgcolor: (theme) => (theme.palette.mode === "dark" ? "rgba(37, 99, 235, 0.15)" : "rgba(37, 99, 235, 0.08)"),
                                                        fontSize: "0.85rem",
                                                    }}
                                                >
                                                    {sub.num}
                                                </Box>
                                                {renderHighlightedText(sub.title)}
                                            </Typography>

                                            {/* Purpose Box */}
                                            {sub.purpose && (
                                                <Box
                                                    sx={{
                                                        p: 2,
                                                        mb: 2,
                                                        borderRadius: "8px",
                                                        bgcolor: (theme) => (theme.palette.mode === "dark" ? "rgba(37, 99, 235, 0.08)" : "rgba(37, 99, 235, 0.04)"),
                                                        borderLeft: 4,
                                                        borderColor: "primary.main",
                                                    }}
                                                >
                                                    <Typography
                                                        variant="caption"
                                                        sx={{
                                                            fontWeight: 700,
                                                            fontFamily: "monospace",
                                                            letterSpacing: "0.1em",
                                                            color: "primary.main",
                                                            display: "flex",
                                                            alignItems: "center",
                                                            gap: 0.75,
                                                            mb: 0.5,
                                                        }}
                                                    >
                                                        <InfoOutlined sx={{ fontSize: 16 }} /> OPERATIONAL PURPOSE
                                                    </Typography>
                                                    <Typography variant="body2" sx={{ color: "text.primary", lineHeight: 1.6 }}>
                                                        {renderHighlightedText(sub.purpose)}
                                                    </Typography>
                                                </Box>
                                            )}

                                            {/* Why It Is There Box */}
                                            {sub.whyItIsThere && (
                                                <Box
                                                    sx={{
                                                        p: 2,
                                                        mb: 2,
                                                        borderRadius: "8px",
                                                        bgcolor: (theme) => (theme.palette.mode === "dark" ? "rgba(139, 92, 246, 0.08)" : "rgba(139, 92, 246, 0.04)"),
                                                        borderLeft: 4,
                                                        borderColor: "secondary.main",
                                                    }}
                                                >
                                                    <Typography
                                                        variant="caption"
                                                        sx={{
                                                            fontWeight: 700,
                                                            fontFamily: "monospace",
                                                            letterSpacing: "0.1em",
                                                            color: "secondary.main",
                                                            display: "flex",
                                                            alignItems: "center",
                                                            gap: 0.75,
                                                            mb: 0.5,
                                                        }}
                                                    >
                                                        <LightbulbOutlined sx={{ fontSize: 16 }} /> WHY IT IS THERE
                                                    </Typography>
                                                    <Typography variant="body2" sx={{ color: "text.primary", lineHeight: 1.6 }}>
                                                        {renderHighlightedText(sub.whyItIsThere)}
                                                    </Typography>
                                                </Box>
                                            )}

                                            {/* Content Paragraphs / Callouts / Images */}
                                            {sub.content?.map((item, idx) => {
                                                if (typeof item === "string") {
                                                    return (
                                                        <Typography
                                                            key={idx}
                                                            variant="body2"
                                                            sx={{
                                                                color: "text.secondary",
                                                                lineHeight: 1.7,
                                                                mb: 1.5,
                                                                fontSize: "0.875rem",
                                                            }}
                                                        >
                                                            {renderHighlightedText(item)}
                                                        </Typography>
                                                    );
                                                }

                                                if (item.type === "callout") {
                                                    const callout = item as ContentBlockCallout;
                                                    return (
                                                        <Box
                                                            key={idx}
                                                            sx={{
                                                                p: 2,
                                                                my: 2,
                                                                borderRadius: "8px",
                                                                bgcolor: (theme) => (theme.palette.mode === "dark" ? "#0F1A2E" : "grey.100"),
                                                                border: 1,
                                                                borderColor: (theme) => (theme.palette.mode === "dark" ? "#1A2C4D" : "divider"),
                                                                display: "flex",
                                                                alignItems: "flex-start",
                                                                gap: 1.5,
                                                            }}
                                                        >
                                                            {callout.kind === "warning" ? (
                                                                <WarningAmberOutlined sx={{ color: "warning.main", mt: 0.2 }} />
                                                            ) : (
                                                                <InfoOutlined sx={{ color: "info.main", mt: 0.2 }} />
                                                            )}
                                                            <Typography variant="body2" sx={{ lineHeight: 1.6 }}>
                                                                {renderHighlightedText(callout.text)}
                                                            </Typography>
                                                        </Box>
                                                    );
                                                }

                                                if (item.type === "image") {
                                                    const img = item as ContentBlockImage;
                                                    return (
                                                        <Box
                                                            key={idx}
                                                            sx={{
                                                                my: 2.5,
                                                                p: 1.5,
                                                                borderRadius: "10px",
                                                                bgcolor: (theme) => (theme.palette.mode === "dark" ? "#060B18" : "grey.100"),
                                                                border: 1,
                                                                borderColor: (theme) => (theme.palette.mode === "dark" ? "#1A2C4D" : "divider"),
                                                            }}
                                                        >
                                                            <Box
                                                                sx={{
                                                                    position: "relative",
                                                                    cursor: "pointer",
                                                                    borderRadius: "6px",
                                                                    overflow: "hidden",
                                                                    "&:hover .zoom-pill": { opacity: 1 },
                                                                }}
                                                                onClick={() => setSelectedModalImage({ src: img.src, caption: img.caption })}
                                                            >
                                                                <Box
                                                                    component="img"
                                                                    src={img.src}
                                                                    alt={img.alt}
                                                                    sx={{
                                                                        width: "100%",
                                                                        maxHeight: 460,
                                                                        objectFit: "contain",
                                                                        display: "block",
                                                                        borderRadius: "6px",
                                                                    }}
                                                                />
                                                                <Box
                                                                    className="zoom-pill"
                                                                    sx={{
                                                                        position: "absolute",
                                                                        right: 12,
                                                                        bottom: 12,
                                                                        bgcolor: "rgba(0, 0, 0, 0.75)",
                                                                        backdropFilter: "blur(4px)",
                                                                        color: "#fff",
                                                                        px: 1.25,
                                                                        py: 0.5,
                                                                        borderRadius: "6px",
                                                                        display: "flex",
                                                                        alignItems: "center",
                                                                        gap: 0.5,
                                                                        fontSize: "0.75rem",
                                                                        opacity: 0.8,
                                                                        transition: "opacity 0.2s ease",
                                                                    }}
                                                                >
                                                                    <OpenInFull sx={{ fontSize: 14 }} /> Click to enlarge
                                                                </Box>
                                                            </Box>
                                                            <Typography
                                                                variant="caption"
                                                                sx={{
                                                                    display: "block",
                                                                    textAlign: "center",
                                                                    color: "text.secondary",
                                                                    mt: 1,
                                                                    fontStyle: "italic",
                                                                }}
                                                            >
                                                                {img.caption}
                                                            </Typography>
                                                        </Box>
                                                    );
                                                }

                                                return null;
                                            })}

                                            {/* How To Use Steps */}
                                            {sub.howToUse && sub.howToUse.length > 0 && (
                                                <Box
                                                    sx={{
                                                        p: 2,
                                                        my: 2,
                                                        borderRadius: "8px",
                                                        bgcolor: (theme) => (theme.palette.mode === "dark" ? "#0A1328" : "grey.50"),
                                                        border: 1,
                                                        borderColor: (theme) => (theme.palette.mode === "dark" ? "#1A2C4D" : "divider"),
                                                    }}
                                                >
                                                    <Typography
                                                        variant="caption"
                                                        sx={{
                                                            fontWeight: 700,
                                                            fontFamily: "monospace",
                                                            letterSpacing: "0.1em",
                                                            color: "primary.main",
                                                            display: "flex",
                                                            alignItems: "center",
                                                            gap: 0.75,
                                                            mb: 1.5,
                                                        }}
                                                    >
                                                        <CheckCircleOutlined sx={{ fontSize: 16 }} /> HOW TO USE: STEP-BY-STEP INSTRUCTIONS
                                                    </Typography>
                                                    <Box component="ol" sx={{ m: 0, pl: 2.5, display: "flex", flexDirection: "column", gap: 1 }}>
                                                        {sub.howToUse.map((step, sIdx) => (
                                                            <Box component="li" key={sIdx} sx={{ color: "text.primary", fontSize: "0.85rem", lineHeight: 1.6 }}>
                                                                {renderHighlightedText(step)}
                                                            </Box>
                                                        ))}
                                                    </Box>
                                                </Box>
                                            )}

                                            {/* Structured Data Table */}
                                            {sub.table && (
                                                <Box
                                                    sx={{
                                                        my: 2.5,
                                                        overflowX: "auto",
                                                        borderRadius: "8px",
                                                        border: 1,
                                                        borderColor: (theme) => (theme.palette.mode === "dark" ? "#1A2C4D" : "divider"),
                                                    }}
                                                >
                                                    <Table size="small">
                                                        <TableHead>
                                                            <TableRow sx={{ bgcolor: (theme) => (theme.palette.mode === "dark" ? "#060B18" : "grey.100") }}>
                                                                {sub.table.headers.map((h, hIdx) => (
                                                                    <TableCell
                                                                        key={hIdx}
                                                                        sx={{
                                                                            fontWeight: 700,
                                                                            fontFamily: "monospace",
                                                                            fontSize: "0.75rem",
                                                                            color: "text.primary",
                                                                            borderColor: (theme) => (theme.palette.mode === "dark" ? "#1A2C4D" : "divider"),
                                                                        }}
                                                                    >
                                                                        {h}
                                                                    </TableCell>
                                                                ))}
                                                            </TableRow>
                                                        </TableHead>
                                                        <TableBody>
                                                            {sub.table.rows.map((row, rIdx) => (
                                                                <TableRow
                                                                    key={rIdx}
                                                                    sx={{
                                                                        "&:nth-of-type(even)": {
                                                                            bgcolor: (theme) => (theme.palette.mode === "dark" ? "rgba(255,255,255,0.015)" : "grey.50"),
                                                                        },
                                                                    }}
                                                                >
                                                                    {row.map((cell, cIdx) => (
                                                                        <TableCell
                                                                            key={cIdx}
                                                                            sx={{
                                                                                fontSize: "0.8rem",
                                                                                color: "text.secondary",
                                                                                borderColor: (theme) => (theme.palette.mode === "dark" ? "#1A2C4D" : "divider"),
                                                                            }}
                                                                        >
                                                                            {typeof cell === "string" ? renderHighlightedText(cell) : cell}
                                                                        </TableCell>
                                                                    ))}
                                                                </TableRow>
                                                            ))}
                                                        </TableBody>
                                                    </Table>
                                                </Box>
                                            )}

                                            {/* Key Takeaways */}
                                            {sub.keyTakeaways && sub.keyTakeaways.length > 0 && (
                                                <Box sx={{ mt: 1.5, pl: 2 }}>
                                                    <Typography variant="caption" sx={{ fontWeight: 700, color: "text.secondary", textTransform: "uppercase" }}>
                                                        Key Takeaways:
                                                    </Typography>
                                                    <Box component="ul" sx={{ m: 0, pl: 2, mt: 0.5 }}>
                                                        {sub.keyTakeaways.map((kt, kIdx) => (
                                                            <Box component="li" key={kIdx} sx={{ color: "text.secondary", fontSize: "0.8rem", mb: 0.5 }}>
                                                                {kt}
                                                            </Box>
                                                        ))}
                                                    </Box>
                                                </Box>
                                            )}
                                        </Box>
                                    ))}
                                </Box>
                            </Box>
                        ))
                    )}
                </Box>
            </Box>

            {/* ── IMAGE MODAL DIALOG ── */}
            <Dialog
                open={Boolean(selectedModalImage)}
                onClose={() => setSelectedModalImage(null)}
                maxWidth="lg"
                fullWidth
                slotProps={{
                    paper: {
                        sx: {
                            bgcolor: (theme) => (theme.palette.mode === "dark" ? "#060B18" : "#fff"),
                            backgroundImage: "none",
                            borderRadius: "12px",
                            border: 1,
                            borderColor: (theme) => (theme.palette.mode === "dark" ? "#1A2C4D" : "divider"),
                            p: 2,
                        },
                    },
                }}
            >
                {selectedModalImage && (
                    <Box sx={{ position: "relative" }}>
                        <Box sx={{ display: "flex", justifyContent: "space-between", alignItems: "center", mb: 1.5 }}>
                            <Typography variant="subtitle2" sx={{ fontWeight: 700 }}>
                                {selectedModalImage.caption}
                            </Typography>
                            <Tooltip title="Close (Esc)">
                                <IconButton size="small" onClick={() => setSelectedModalImage(null)}>
                                    <CloseIcon sx={{ fontSize: 20 }} />
                                </IconButton>
                            </Tooltip>
                        </Box>
                        <Box
                            component="img"
                            src={selectedModalImage.src}
                            alt={selectedModalImage.caption}
                            sx={{
                                width: "100%",
                                maxHeight: "80vh",
                                objectFit: "contain",
                                borderRadius: "8px",
                            }}
                        />
                    </Box>
                )}
            </Dialog>
        </Box>
    );
}
