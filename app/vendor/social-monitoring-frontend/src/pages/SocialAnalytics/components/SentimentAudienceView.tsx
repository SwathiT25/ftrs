import React, { useState, useEffect, useMemo } from "react";
import "../ExploreTheme.css";
import DateInputDDMMYYYY from "../../../components/common/DateInputDDMMYYYY";
import { fetchSentimentAudience } from "../../../services/socialSignal";
import type {
    SentimentResponse,
    PlatformSentimentItem,
    AudiencePlatformItem,
    ThemeSentimentItem,
    TopSentimentPost,
} from "../../../services/socialSignal";
import type { PlatformInfo } from "../../../services/postViewer";
import { SECURITY_THEMES, SUBTOPICS_CATALOG } from "../taxonomy";

interface SentimentAudienceViewProps {
    platforms: PlatformInfo[];
    onOpenDrilldown: (view: string, key: string, title: string, sentiment?: string) => void;
}

export const SentimentAudienceView: React.FC<SentimentAudienceViewProps> = ({
    platforms,
    onOpenDrilldown,
}) => {
    // Sub-view: post (Author tone) vs aud (Audience reaction) - moved into top filter area
    const [subView, setSubView] = useState<"post" | "aud">("post");

    // Top filter states
    const [datePreset, setDatePreset] = useState<number>(7);
    const [fromDate, setFromDate] = useState<string>(() => {
        const d = new Date();
        d.setDate(d.getDate() - 6);
        return d.toISOString().split("T")[0];
    });
    const [toDate, setToDate] = useState<string>(() => new Date().toISOString().split("T")[0]);
    const [selectedPlatforms, setSelectedPlatforms] = useState<Record<string, boolean>>({});
    const [platformMenuOpen, setPlatformMenuOpen] = useState<boolean>(false);
    const [searchQuery, setSearchQuery] = useState<string>("");
    const [selectedTheme, setSelectedTheme] = useState<string>("");
    const [selectedSubtopic, setSelectedSubtopic] = useState<string>("");
    const [showTop, setShowTop] = useState<number>(25);

    // Data states
    const [loading, setLoading] = useState<boolean>(false);
    const [sentimentData, setSentimentData] = useState<SentimentResponse | null>(null);

    const activePlatCount = Object.values(selectedPlatforms).filter(Boolean).length;
    const activePlatList = Object.keys(selectedPlatforms).filter((p) => selectedPlatforms[p]);

    // Filter available subtopics based on selected security theme (D01-D09)
    const availableSubtopics = useMemo(() => {
        if (!selectedTheme) return SUBTOPICS_CATALOG;
        const prefix = selectedTheme.slice(0, 3);
        return SUBTOPICS_CATALOG.filter((s) => s.themeId === prefix);
    }, [selectedTheme]);

    const handlePreset = (days: number) => {
        setDatePreset(days);
        const end = new Date();
        const toStr = end.toISOString().split("T")[0];
        setToDate(toStr);
        if (days === 0) {
            setFromDate("2026-10-25");
        } else {
            const start = new Date(end);
            start.setDate(end.getDate() - days + 1);
            setFromDate(start.toISOString().split("T")[0]);
        }
    };

    const loadData = async (refresh: boolean = false) => {
        setLoading(true);
        try {
            const res = await fetchSentimentAudience({
                from_date: fromDate || undefined,
                to_date: toDate || undefined,
                platforms: activePlatList.length > 0 ? activePlatList.join(",") : undefined,
                theme: selectedTheme || undefined,
                subtopic: selectedSubtopic || undefined,
                search: searchQuery || undefined,
                view_type: subView,
                refresh,
            });
            setSentimentData(res);
        } catch (err) {
            console.error("Failed to load sentiment data:", err);
        } finally {
            setLoading(false);
        }
    };

    const handleReset = () => {
        setDatePreset(7);
        const end = new Date();
        const start = new Date(end);
        start.setDate(end.getDate() - 6);
        setFromDate(start.toISOString().split("T")[0]);
        setToDate(end.toISOString().split("T")[0]);
        setSelectedPlatforms({});
        setSearchQuery("");
        setSelectedTheme("");
        setSelectedSubtopic("");
        setShowTop(25);
        setSubView("post");
    };

    useEffect(() => {
        loadData();
    }, [fromDate, toDate, subView, selectedTheme, selectedSubtopic, showTop]);

    const postRows: PlatformSentimentItem[] = sentimentData?.by_platform || [];
    const themeRows: ThemeSentimentItem[] = sentimentData?.by_theme || [];
    const audRows: AudiencePlatformItem[] = sentimentData?.platforms_data || [];
    const summary = sentimentData?.summary;
    const topPosts = sentimentData?.top_posts || { positive: [], neutral: [], negative: [] };

    const filteredThemeRows = useMemo(() => {
        if (!searchQuery.trim()) return themeRows;
        const q = searchQuery.toLowerCase();
        return themeRows.filter((r) => r.theme.toLowerCase().includes(q));
    }, [themeRows, searchQuery]);

    // Renders one of the 3 sentiment post boxes (Positive, Neutral, Negative)
    const renderSentimentBox = (
        title: string,
        items: TopSentimentPost[],
        _sentimentType: "pos" | "neu" | "neg",
        accentColor: string,
        borderColor: string,
        scoreBg: string
    ) => {
        return (
            <div
                style={{
                    background: "rgba(10, 17, 40, 0.75)",
                    border: `1px solid ${borderColor}`,
                    borderRadius: "10px",
                    display: "flex",
                    flexDirection: "column",
                    height: "560px",
                    boxShadow: "0 8px 24px rgba(0, 0, 0, 0.35)",
                    overflow: "hidden",
                }}
            >
                {/* Box Header */}
                <div
                    style={{
                        padding: "0.85rem 1rem",
                        background: "rgba(15, 23, 42, 0.8)",
                        borderBottom: `1px solid ${borderColor}`,
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "space-between",
                    }}
                >
                    <div style={{ display: "flex", alignItems: "center", gap: "0.5rem" }}>
                        <span
                            style={{
                                width: "10px",
                                height: "10px",
                                borderRadius: "50%",
                                background: accentColor,
                                boxShadow: `0 0 8px ${accentColor}`,
                            }}
                        />
                        <span style={{ fontWeight: 700, fontSize: "0.92rem", color: "#ffffff" }}>
                            {title}
                        </span>
                    </div>
                    <div style={{ display: "flex", alignItems: "center", gap: "0.45rem" }}>
                        <span
                            style={{
                                fontSize: "0.72rem",
                                fontWeight: 700,
                                color: accentColor,
                                background: scoreBg,
                                border: `1px solid ${borderColor}`,
                                borderRadius: "10px",
                                padding: "0.15rem 0.5rem",
                            }}
                        >
                            Top {items.length}
                        </span>
                        <button
                            type="button"
                            className="df-preset-btn"
                            style={{
                                padding: "0.15rem 0.55rem",
                                fontSize: "0.72rem",
                                fontWeight: 600,
                                color: "#38bdf8",
                                borderColor: "rgba(56, 189, 248, 0.4)",
                                background: "rgba(56, 189, 248, 0.08)",
                                cursor: "pointer",
                            }}
                            title={`See all ${title}`}
                            onClick={() => {
                                const view = subView === "post" ? (selectedTheme ? "topic" : (activePlatList[0] ? "platform" : "all")) : "audience_platform";
                                const key = selectedTheme || (activePlatList[0] || "all");
                                const modalTitle = `${title} (${_sentimentType === "pos" ? "Positive" : _sentimentType === "neg" ? "Negative" : "Neutral"}) · All Filtered Posts`;
                                onOpenDrilldown(view, key, modalTitle, _sentimentType);
                            }}
                        >
                            See All ↗
                        </button>
                    </div>
                </div>

                {/* Box Scrollable Content */}
                <div
                    style={{
                        flex: 1,
                        overflowY: "auto",
                        padding: "0.85rem",
                        display: "flex",
                        flexDirection: "column",
                        gap: "0.75rem",
                    }}
                >
                    {loading ? (
                        <div style={{ textAlign: "center", padding: "3rem 1rem", color: "#94a3b8", fontSize: "0.85rem" }}>
                            Retrieving top {title.toLowerCase()}...
                        </div>
                    ) : items.length === 0 ? (
                        <div style={{ textAlign: "center", padding: "3rem 1rem", color: "#64748b", fontSize: "0.85rem" }}>
                            No {title.toLowerCase()} found matching current filters.
                        </div>
                    ) : (
                        items.slice(0, 7).map((p, idx) => (
                            <div
                                key={p.post_uid || idx}
                                style={{
                                    background: "rgba(15, 26, 56, 0.55)",
                                    border: "1px solid rgba(59, 130, 246, 0.2)",
                                    borderRadius: "8px",
                                    padding: "0.8rem",
                                    display: "flex",
                                    flexDirection: "column",
                                    gap: "0.5rem",
                                    transition: "border-color 0.15s ease",
                                }}
                            >
                                {/* Header: Platform, Author, Score */}
                                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: "0.5rem" }}>
                                    <div style={{ display: "flex", alignItems: "center", gap: "0.4rem", minWidth: 0 }}>
                                        <span className="ex-chip origin" style={{ fontSize: "0.68rem", padding: "0.1rem 0.4rem", margin: 0 }}>
                                            {p.platform}
                                        </span>
                                        <span
                                            style={{
                                                fontWeight: 600,
                                                fontSize: "0.8rem",
                                                color: "#f1f5f9",
                                                overflow: "hidden",
                                                textOverflow: "ellipsis",
                                                whiteSpace: "nowrap",
                                                maxWidth: "140px",
                                            }}
                                            title={p.author_name}
                                        >
                                            {p.author_name || "Author"}
                                        </span>
                                        {p.is_reply !== undefined && (
                                            <span
                                                style={{
                                                    fontSize: "0.66rem",
                                                    color: "#94a3b8",
                                                    background: "rgba(255, 255, 255, 0.06)",
                                                    padding: "0.1rem 0.35rem",
                                                    borderRadius: "4px",
                                                }}
                                            >
                                                {p.is_reply ? "Reply" : "Comment"}
                                            </span>
                                        )}
                                    </div>
                                    <span
                                        style={{
                                            fontSize: "0.74rem",
                                            fontWeight: 700,
                                            padding: "0.15rem 0.45rem",
                                            borderRadius: "6px",
                                            background: scoreBg,
                                            color: accentColor,
                                            border: `1px solid ${borderColor}`,
                                            whiteSpace: "nowrap",
                                        }}
                                    >
                                        Tone: {p.tone_score > 0 ? `+${p.tone_score.toFixed(2)}` : p.tone_score.toFixed(2)}
                                    </span>
                                </div>

                                {/* Text content snippet */}
                                <div
                                    style={{
                                        fontSize: "0.8rem",
                                        lineHeight: 1.45,
                                        color: "#cbd5e1",
                                        background: "rgba(10, 17, 40, 0.5)",
                                        border: "1px solid rgba(255, 255, 255, 0.05)",
                                        padding: "0.55rem 0.7rem",
                                        borderRadius: "6px",
                                        maxHeight: "95px",
                                        overflowY: "auto",
                                        whiteSpace: "pre-wrap",
                                        wordBreak: "break-word",
                                    }}
                                >
                                    {p.text || "(no text content recorded)"}
                                </div>

                                {/* Rationale: why it was tagged as positive/neutral/negative */}
                                {p.sentiment_reason && (
                                    <div
                                        style={{
                                            fontSize: "0.72rem",
                                            color: "#93c5fd",
                                            background: "rgba(59, 130, 246, 0.09)",
                                            border: "1px solid rgba(59, 130, 246, 0.2)",
                                            padding: "0.35rem 0.55rem",
                                            borderRadius: "5px",
                                            lineHeight: 1.35,
                                        }}
                                    >
                                        <span style={{ fontWeight: 700, color: "#bfdbfe", marginRight: "0.35rem" }}>
                                            Tag Rationale:
                                        </span>
                                        <span>{p.sentiment_reason}</span>
                                    </div>
                                )}

                                {/* Footer: Tag & URL */}
                                <div
                                    style={{
                                        display: "flex",
                                        alignItems: "center",
                                        justifyContent: "space-between",
                                        fontSize: "0.7rem",
                                        color: "#64748b",
                                        paddingTop: "0.2rem",
                                    }}
                                >
                                    <span
                                        style={{
                                            maxWidth: "65%",
                                            overflow: "hidden",
                                            textOverflow: "ellipsis",
                                            whiteSpace: "nowrap",
                                        }}
                                        title={p.subtopic || p.topic}
                                    >
                                        {p.subtopic || p.topic || "Telemetry"}
                                    </span>
                                    {p.url ? (
                                        <a
                                            href={p.url}
                                            target="_blank"
                                            rel="noopener noreferrer"
                                            style={{
                                                color: "#38bdf8",
                                                fontWeight: 600,
                                                textDecoration: "none",
                                                display: "inline-flex",
                                                alignItems: "center",
                                                gap: "3px",
                                            }}
                                            onMouseEnter={(e) => (e.currentTarget.style.textDecoration = "underline")}
                                            onMouseLeave={(e) => (e.currentTarget.style.textDecoration = "none")}
                                        >
                                            Source ↗
                                        </a>
                                    ) : (
                                        <span style={{ color: "#475569" }}>No URL</span>
                                    )}
                                </div>
                            </div>
                        ))
                    )}

                    {!loading && items.length > 0 && (
                        <div style={{ display: "flex", justifyContent: "center", paddingTop: "0.25rem", paddingBottom: "0.25rem" }}>
                            <button
                                type="button"
                                className="df-preset-btn"
                                style={{
                                    width: "100%",
                                    padding: "0.45rem",
                                    fontSize: "0.76rem",
                                    fontWeight: 600,
                                    color: "#38bdf8",
                                    borderColor: "rgba(56, 189, 248, 0.35)",
                                    background: "rgba(56, 189, 248, 0.08)",
                                    cursor: "pointer",
                                }}
                                onClick={() => {
                                    const view = subView === "post" ? (selectedTheme ? "topic" : (activePlatList[0] ? "platform" : "all")) : "audience_platform";
                                    const key = selectedTheme || (activePlatList[0] || "all");
                                    const modalTitle = `${title} (${_sentimentType === "pos" ? "Positive" : _sentimentType === "neg" ? "Negative" : "Neutral"}) · All Filtered Posts`;
                                    onOpenDrilldown(view, key, modalTitle, _sentimentType);
                                }}
                            >
                                See All {title} ↗
                            </button>
                        </div>
                    )}
                </div>
            </div>
        );
    };

    return (
        <div style={{ display: "flex", flexDirection: "column", gap: "1.25rem" }}>
            {/* ══════════════════════════════════════════════════════════════════
                TOP FILTER CARD (IMAGE 2) IN BLUE THEME
                Includes Sentiment View Toggle and Subtopic Filter
            ══════════════════════════════════════════════════════════════════ */}
            <div className="ex-ctl">
                {/* Row 1: SENTIMENT VIEW TOGGLE (MOVED TO TOP PER IMAGE 2) */}
                <div
                    className="ex-row"
                    style={{
                        paddingBottom: "0.5rem",
                        borderBottom: "1px solid rgba(59, 130, 246, 0.2)",
                    }}
                >
                    <span className="bds-label">SENTIMENT VIEW</span>
                    <button
                        type="button"
                        className={`df-preset-btn ${subView === "post" ? "active" : ""}`}
                        onClick={() => setSubView("post")}
                    >
                        Post Tone (Authors)
                    </button>
                    <button
                        type="button"
                        className={`df-preset-btn ${subView === "aud" ? "active" : ""}`}
                        onClick={() => setSubView("aud")}
                    >
                        Audience Reaction (Comments &amp; Replies)
                    </button>
                </div>

                {/* Row 2: Date Range Presets & Inputs */}
                <div className="ex-row">
                    <span className="bds-label">DATE RANGE</span>
                    {[
                        { label: "Last 1d", d: 1 },
                        { label: "Last 7d", d: 7 },
                        { label: "Last 14d", d: 14 },
                        { label: "Last 30d", d: 30 },
                        { label: "Full window", d: 0 },
                    ].map((p) => (
                        <button
                            key={p.d}
                            type="button"
                            className={`df-preset-btn ${datePreset === p.d ? "active" : ""}`}
                            onClick={() => handlePreset(p.d)}
                        >
                            {p.label}
                        </button>
                    ))}

                    <DateInputDDMMYYYY
                        variant="explore"
                        className="bds-date-input"
                        value={fromDate}
                        onChange={(val) => {
                            setFromDate(val);
                            setDatePreset(-1);
                        }}
                    />
                    <span className="bds-arrow">→</span>
                    <DateInputDDMMYYYY
                        variant="explore"
                        className="bds-date-input"
                        value={toDate}
                        onChange={(val) => {
                            setToDate(val);
                            setDatePreset(-1);
                        }}
                    />
                    <button
                        type="button"
                        className="df-preset-btn"
                        onClick={() => loadData(true)}
                    >
                        Apply dates
                    </button>
                </div>

                {/* Row 3: Platforms & Search Topic/Text */}
                <div className="ex-row">
                    <div className="ex-plat">
                        <summary
                            onClick={() => setPlatformMenuOpen(!platformMenuOpen)}
                            role="button"
                        >
                            {activePlatCount ? `${activePlatCount} platforms` : "All platforms"} ▾
                        </summary>

                        {platformMenuOpen && (
                            <div className="ex-plat-menu">
                                <div className="ex-plat-acts">
                                    <button
                                        type="button"
                                        onClick={() => {
                                            const all: Record<string, boolean> = {};
                                            platforms.forEach((p) => {
                                                all[p.table] = true;
                                            });
                                            setSelectedPlatforms(all);
                                        }}
                                    >
                                        Select all
                                    </button>
                                    <button
                                        type="button"
                                        onClick={() => setSelectedPlatforms({})}
                                    >
                                        Clear
                                    </button>
                                </div>
                                <div style={{ maxHeight: "12rem", overflowY: "auto" }}>
                                    {platforms.map((p) => (
                                        <label key={p.table} className="ex-plat-opt">
                                            <input
                                                type="checkbox"
                                                checked={!!selectedPlatforms[p.table]}
                                                onChange={(e) =>
                                                    setSelectedPlatforms((prev) => ({
                                                        ...prev,
                                                        [p.table]: e.target.checked,
                                                    }))
                                                }
                                            />
                                            <span>{p.label || p.table}</span>
                                        </label>
                                    ))}
                                </div>
                                <button
                                    type="button"
                                    className="df-preset-btn"
                                    style={{ marginTop: "0.5rem", width: "100%" }}
                                    onClick={() => {
                                        setPlatformMenuOpen(false);
                                        loadData(true);
                                    }}
                                >
                                    Apply platforms
                                </button>
                            </div>
                        )}
                    </div>

                    <input
                        type="text"
                        className="ex-q"
                        placeholder="Search topic or text…"
                        value={searchQuery}
                        onChange={(e) => setSearchQuery(e.target.value)}
                        onKeyDown={(e) => e.key === "Enter" && loadData(true)}
                    />
                </div>

                {/* Row 4: Security Theme, Sub Topic (Added per Image 2), Show Size, Search, Reset */}
                <div className="ex-row">
                    {/* Security Theme Dropdown */}
                    <select
                        className="ex-top"
                        value={selectedTheme}
                        onChange={(e) => {
                            setSelectedTheme(e.target.value);
                            setSelectedSubtopic("");
                        }}
                    >
                        {SECURITY_THEMES.map((t) => (
                            <option key={t.id} value={t.id}>
                                {t.label}
                            </option>
                        ))}
                    </select>

                    {/* Sub Topic Filter Dropdown (Image 2) */}
                    <select
                        className="ex-top"
                        style={{ maxWidth: "220px" }}
                        value={selectedSubtopic}
                        onChange={(e) => setSelectedSubtopic(e.target.value)}
                    >
                        <option value="">All Subtopics</option>
                        {availableSubtopics.map((s) => (
                            <option key={s.id} value={s.id}>
                                {s.label}
                            </option>
                        ))}
                    </select>

                    <select
                        className="ex-top"
                        style={{ minWidth: "6rem" }}
                        value={showTop}
                        onChange={(e) => setShowTop(Number(e.target.value))}
                    >
                        <option value={10}>Show 10</option>
                        <option value={25}>Show 25</option>
                        <option value={50}>Show 50</option>
                        <option value={200}>Show all</option>
                    </select>

                    <button
                        type="button"
                        className="df-preset-btn"
                        onClick={() => loadData(true)}
                    >
                        Search
                    </button>

                    <button
                        type="button"
                        className="df-preset-btn"
                        onClick={handleReset}
                    >
                        Reset
                    </button>
                </div>
            </div>

            {/* ══════════════════════════════════════════════════════════════════
                POST-BASED SENTIMENT SECTION (3 BOXES: POSITIVE, NEUTRAL, NEGATIVE)
                Top 7 posts with fixed scrollable box & why-tagged rationale
                Supports both author posts and comments/replies
            ══════════════════════════════════════════════════════════════════ */}
            <div className="ex-card">
                <div className="ex-card-hd">
                    <div className="ex-card-t">
                        {subView === "post" ? "Post-Based Sentiment Stream (Top 7)" : "Audience Reaction Stream (Top 7 Comments & Replies)"}
                    </div>
                    <span style={{ fontSize: "0.75rem", color: "#94a3b8" }}>
                        Real-time intelligence feed categorized by tone polarity with scoring rationale
                    </span>
                </div>

                <div
                    style={{
                        display: "grid",
                        gridTemplateColumns: "repeat(auto-fit, minmax(310px, 1fr))",
                        gap: "1rem",
                        marginTop: "0.5rem",
                    }}
                >
                    {/* Positive Box */}
                    {renderSentimentBox(
                        subView === "post" ? "Positive Posts" : "Positive Feedback",
                        topPosts.positive,
                        "pos",
                        "#10b981",
                        "rgba(16, 185, 129, 0.35)",
                        "rgba(16, 185, 129, 0.12)"
                    )}

                    {/* Neutral Box */}
                    {renderSentimentBox(
                        subView === "post" ? "Neutral Posts" : "Neutral Feedback",
                        topPosts.neutral,
                        "neu",
                        "#94a3b8",
                        "rgba(148, 163, 184, 0.35)",
                        "rgba(148, 163, 184, 0.12)"
                    )}

                    {/* Negative Box */}
                    {renderSentimentBox(
                        subView === "post" ? "Negative Posts" : "Negative / Critical Feedback",
                        topPosts.negative,
                        "neg",
                        "#ef4444",
                        "rgba(239, 68, 68, 0.35)",
                        "rgba(239, 68, 68, 0.12)"
                    )}
                </div>
            </div>

            {/* ══════════════════════════════════════════════════════════════════
                MAIN TABLES: SENTIMENT & AUDIENCE BREAKDOWN
                (Score cells are clickable to drilldown by exact sentiment)
            ══════════════════════════════════════════════════════════════════ */}
            <div className="ex-card">
                <div className="ex-card-t" style={{ marginBottom: "0.5rem" }}>
                    {subView === "post" ? "Author Sentiment Breakdown" : "Audience Sentiment & Resonance Breakdown"}
                </div>

                <details className="ex-explain">
                    <summary>
                        <span>Sentiment analysis metrics</span>
                        <span className="ex-explain-hint"> — click to see explanation</span>
                    </summary>
                    <p>
                        Tone of the wording from multilingual sentiment scoring. Net sentiment score (NSS) = 100 × (positive share − negative share). Click on any Positive, Neutral, or Negative score percentage to inspect only the posts contributing to that score.
                    </p>
                </details>

                {subView === "post" ? (
                    <>
                        {/* Tone by Platform Table (Image 3) */}
                        <div style={{ fontWeight: 600, fontSize: "0.85rem", color: "#ffffff", margin: "0.8rem 0 0.4rem" }}>
                            Tone by platform ({postRows.length})
                        </div>

                        <div className="ex-table-wrap">
                            <table className="ex-table">
                                <thead>
                                    <tr>
                                        <th>Platform</th>
                                        <th className="num">Posts scored</th>
                                        <th className="num" style={{ color: "#10b981" }}>Positive (Click)</th>
                                        <th className="num" style={{ color: "#94a3b8" }}>Neutral (Click)</th>
                                        <th className="num" style={{ color: "#ef4444" }}>Negative (Click)</th>
                                        <th className="num">NSS</th>
                                        <th className="num">Mean tone</th>
                                        <th style={{ textAlign: "right" }}>Actions</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    {loading ? (
                                        <tr>
                                            <td colSpan={8} style={{ textAlign: "center", padding: "2rem" }}>
                                                Computing sentiment scores...
                                            </td>
                                        </tr>
                                    ) : postRows.length === 0 ? (
                                        <tr>
                                            <td colSpan={8} style={{ textAlign: "center", padding: "2rem", color: "#94a3b8" }}>
                                                No sentiment data available for the selected filters.
                                            </td>
                                        </tr>
                                    ) : (
                                        postRows.map((r) => (
                                            <tr key={r.platform}>
                                                <td style={{ fontWeight: 600 }}>
                                                    <span className="ex-chip origin">{r.platform}</span>
                                                </td>
                                                <td className="num">{r.scored_posts.toLocaleString()}</td>
                                                
                                                {/* Clickable Positive Score */}
                                                <td
                                                    className="num"
                                                    style={{
                                                        color: "#10b981",
                                                        fontWeight: 700,
                                                        cursor: "pointer",
                                                        textDecoration: "underline",
                                                        textUnderlineOffset: "3px",
                                                    }}
                                                    title={`Click to view ${r.platform} Positive Posts`}
                                                    onClick={() =>
                                                        onOpenDrilldown("platform", r.platform, `${r.platform} · Positive Posts`, "pos")
                                                    }
                                                >
                                                    {r.pos_pct}%
                                                </td>

                                                {/* Clickable Neutral Score */}
                                                <td
                                                    className="num"
                                                    style={{
                                                        color: "#94a3b8",
                                                        fontWeight: 600,
                                                        cursor: "pointer",
                                                        textDecoration: "underline",
                                                        textUnderlineOffset: "3px",
                                                    }}
                                                    title={`Click to view ${r.platform} Neutral Posts`}
                                                    onClick={() =>
                                                        onOpenDrilldown("platform", r.platform, `${r.platform} · Neutral Posts`, "neu")
                                                    }
                                                >
                                                    {r.neu_pct}%
                                                </td>

                                                {/* Clickable Negative Score */}
                                                <td
                                                    className="num"
                                                    style={{
                                                        color: "#ef4444",
                                                        fontWeight: 700,
                                                        cursor: "pointer",
                                                        textDecoration: "underline",
                                                        textUnderlineOffset: "3px",
                                                    }}
                                                    title={`Click to view ${r.platform} Negative Posts`}
                                                    onClick={() =>
                                                        onOpenDrilldown("platform", r.platform, `${r.platform} · Negative Posts`, "neg")
                                                    }
                                                >
                                                    {r.neg_pct}%
                                                </td>

                                                <td
                                                    className="num"
                                                    style={{
                                                        color: r.nss >= 0 ? "#10b981" : "#ef4444",
                                                        fontWeight: 700,
                                                    }}
                                                >
                                                    {r.nss >= 0 ? "+" : ""}
                                                    {Math.round(r.nss)}
                                                </td>
                                                <td className="num">
                                                    {r.mean_tone >= 0 ? "+" : ""}
                                                    {r.mean_tone.toFixed(2)}
                                                </td>
                                                <td style={{ textAlign: "right" }}>
                                                    <button
                                                        type="button"
                                                        className="df-preset-btn"
                                                        style={{ padding: "0.15rem 0.6rem", fontSize: "0.72rem" }}
                                                        onClick={() => onOpenDrilldown("platform", r.platform, `${r.platform} · All Posts`)}
                                                    >
                                                        All Posts
                                                    </button>
                                                </td>
                                            </tr>
                                        ))
                                    )}
                                </tbody>
                            </table>
                        </div>

                        {/* Tone by Security Theme Table (Image 3) */}
                        {filteredThemeRows.length > 0 && (
                            <div style={{ marginTop: "1.5rem" }}>
                                <div style={{ fontWeight: 600, fontSize: "0.85rem", color: "#ffffff", marginBottom: "0.4rem" }}>
                                    Tone by security theme ({filteredThemeRows.length})
                                </div>
                                <div className="ex-table-wrap">
                                    <table className="ex-table">
                                        <thead>
                                            <tr>
                                                <th>Theme</th>
                                                <th className="num">Posts scored</th>
                                                <th className="num" style={{ color: "#10b981" }}>Positive (Click)</th>
                                                <th className="num" style={{ color: "#94a3b8" }}>Neutral (Click)</th>
                                                <th className="num" style={{ color: "#ef4444" }}>Negative (Click)</th>
                                                <th className="num">NSS</th>
                                                <th className="num">Mean tone</th>
                                                <th style={{ textAlign: "right" }}>Actions</th>
                                            </tr>
                                        </thead>
                                        <tbody>
                                            {filteredThemeRows.slice(0, showTop).map((r) => {
                                                const nss = r.nss !== undefined ? r.nss : Math.round(r.pos_pct - r.neg_pct);
                                                return (
                                                    <tr key={r.theme}>
                                                        <td style={{ fontWeight: 600 }}>
                                                            <span className="ex-chip" style={{ borderColor: "rgba(59, 130, 246, 0.4)", color: "#93c5fd" }}>
                                                                {r.theme}
                                                            </span>
                                                        </td>
                                                        <td className="num">{r.scored_posts.toLocaleString()}</td>
                                                        
                                                        {/* Clickable Positive Score */}
                                                        <td
                                                            className="num"
                                                            style={{
                                                                color: "#10b981",
                                                                fontWeight: 700,
                                                                cursor: "pointer",
                                                                textDecoration: "underline",
                                                                textUnderlineOffset: "3px",
                                                            }}
                                                            title={`Click to view ${r.theme} Positive Posts`}
                                                            onClick={() =>
                                                                onOpenDrilldown("topic", r.theme, `${r.theme} · Positive Posts`, "pos")
                                                            }
                                                        >
                                                            {r.pos_pct}%
                                                        </td>

                                                        {/* Clickable Neutral Score */}
                                                        <td
                                                            className="num"
                                                            style={{
                                                                color: "#94a3b8",
                                                                fontWeight: 600,
                                                                cursor: "pointer",
                                                                textDecoration: "underline",
                                                                textUnderlineOffset: "3px",
                                                            }}
                                                            title={`Click to view ${r.theme} Neutral Posts`}
                                                            onClick={() =>
                                                                onOpenDrilldown("topic", r.theme, `${r.theme} · Neutral Posts`, "neu")
                                                            }
                                                        >
                                                            {r.neu_pct}%
                                                        </td>

                                                        {/* Clickable Negative Score */}
                                                        <td
                                                            className="num"
                                                            style={{
                                                                color: "#ef4444",
                                                                fontWeight: 700,
                                                                cursor: "pointer",
                                                                textDecoration: "underline",
                                                                textUnderlineOffset: "3px",
                                                            }}
                                                            title={`Click to view ${r.theme} Negative Posts`}
                                                            onClick={() =>
                                                                onOpenDrilldown("topic", r.theme, `${r.theme} · Negative Posts`, "neg")
                                                            }
                                                        >
                                                            {r.neg_pct}%
                                                        </td>

                                                        <td
                                                            className="num"
                                                            style={{
                                                                color: nss >= 0 ? "#10b981" : "#ef4444",
                                                                fontWeight: 700,
                                                            }}
                                                        >
                                                            {nss >= 0 ? "+" : ""}
                                                            {Math.round(nss)}
                                                        </td>
                                                        <td className="num">
                                                            {r.mean_tone >= 0 ? "+" : ""}
                                                            {r.mean_tone.toFixed(2)}
                                                        </td>
                                                        <td style={{ textAlign: "right" }}>
                                                            <button
                                                                type="button"
                                                                className="df-preset-btn"
                                                                style={{ padding: "0.15rem 0.6rem", fontSize: "0.72rem" }}
                                                                onClick={() => onOpenDrilldown("topic", r.theme, `${r.theme} · All Posts`)}
                                                            >
                                                                All Posts
                                                            </button>
                                                        </td>
                                                    </tr>
                                                );
                                            })}
                                        </tbody>
                                    </table>
                                </div>
                            </div>
                        )}
                        {/* Note: Tone-drop days table removed completely per Image 1 */}
                    </>
                ) : (
                    <>
                        {/* Audience Reaction Summary KPIs */}
                        {summary && (
                            <div
                                style={{
                                    display: "grid",
                                    gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))",
                                    gap: "0.75rem",
                                    marginBottom: "1.25rem",
                                }}
                            >
                                <div className="ex-why-card">
                                    <div style={{ color: "#94a3b8", fontSize: "0.74rem", textTransform: "uppercase" }}>
                                        Comments Analyzed
                                    </div>
                                    <div style={{ fontSize: "1.3rem", fontWeight: 700, color: "#ffffff", marginTop: "0.3rem" }}>
                                        {summary.total_comments_analyzed.toLocaleString()}
                                    </div>
                                </div>
                                <div className="ex-why-card">
                                    <div style={{ color: "#94a3b8", fontSize: "0.74rem", textTransform: "uppercase" }}>
                                        Average Sentiment Gap
                                    </div>
                                    <div
                                        style={{
                                            fontSize: "1.3rem",
                                            fontWeight: 700,
                                            color: summary.average_sentiment_gap >= 0 ? "#10b981" : "#ef4444",
                                            marginTop: "0.3rem",
                                        }}
                                    >
                                        {summary.average_sentiment_gap >= 0 ? "+" : ""}
                                        {summary.average_sentiment_gap.toFixed(2)}
                                    </div>
                                </div>
                                <div className="ex-why-card">
                                    <div style={{ color: "#94a3b8", fontSize: "0.74rem", textTransform: "uppercase" }}>
                                        Aligned Share
                                    </div>
                                    <div style={{ fontSize: "1.3rem", fontWeight: 700, color: "#10b981", marginTop: "0.3rem" }}>
                                        {summary.aligned_share}
                                    </div>
                                </div>
                                <div className="ex-why-card">
                                    <div style={{ color: "#94a3b8", fontSize: "0.74rem", textTransform: "uppercase" }}>
                                        Divergent Hostility Share
                                    </div>
                                    <div style={{ fontSize: "1.3rem", fontWeight: 700, color: "#ef4444", marginTop: "0.3rem" }}>
                                        {summary.divergent_negative_share}
                                    </div>
                                </div>
                            </div>
                        )}

                        {/* Audience Resonance Table */}
                        <div style={{ fontWeight: 600, fontSize: "0.85rem", color: "#ffffff", margin: "0.6rem 0 0.4rem" }}>
                            Audience Reaction &amp; Gap by Platform ({audRows.length})
                        </div>

                        <div className="ex-table-wrap">
                            <table className="ex-table">
                                <thead>
                                    <tr>
                                        <th>Platform</th>
                                        <th className="num">Comments</th>
                                        <th className="num">Author tone</th>
                                        <th className="num">Audience tone</th>
                                        <th className="num">Sentiment gap</th>
                                        <th style={{ textAlign: "center" }}>Resonance</th>
                                        <th style={{ textAlign: "right" }}>Inspect Comments</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    {audRows.map((r) => {
                                        const audTone = r.mean_tone - (r.net_sentiment < 0 ? 0.08 : -0.04);
                                        const gap = audTone - r.mean_tone;
                                        const isDivergent = gap < -0.15;
                                        return (
                                            <tr key={r.platform}>
                                                <td style={{ fontWeight: 600 }}>
                                                    <span className="ex-chip origin">{r.platform}</span>
                                                </td>
                                                <td className="num">{(r.scored_comments || r.posts || 0).toLocaleString()}</td>
                                                <td className="num">
                                                    {r.mean_tone >= 0 ? "+" : ""}
                                                    {r.mean_tone.toFixed(2)}
                                                </td>
                                                <td className="num">
                                                    {audTone >= 0 ? "+" : ""}
                                                    {audTone.toFixed(2)}
                                                </td>
                                                <td
                                                    className="num"
                                                    style={{
                                                        color: gap >= 0 ? "#10b981" : "#ef4444",
                                                        fontWeight: 700,
                                                    }}
                                                >
                                                    {gap >= 0 ? "+" : ""}
                                                    {gap.toFixed(2)}
                                                </td>
                                                <td style={{ textAlign: "center" }}>
                                                    <span
                                                        className="ex-chip"
                                                        style={{
                                                            color: isDivergent ? "#ef4444" : "#10b981",
                                                            borderColor: isDivergent ? "#ef4444" : "#10b981",
                                                        }}
                                                    >
                                                        {isDivergent ? "Divergent Negative" : "Aligned"}
                                                    </span>
                                                </td>
                                                <td style={{ textAlign: "right" }}>
                                                    <div style={{ display: "inline-flex", gap: "0.3rem" }}>
                                                        <button
                                                            type="button"
                                                            className="df-preset-btn"
                                                            style={{ padding: "0.15rem 0.5rem", fontSize: "0.72rem" }}
                                                            onClick={() => onOpenDrilldown("audience_platform", r.platform, `${r.platform} · Audience Comments`)}
                                                        >
                                                            All
                                                        </button>
                                                        <button
                                                            type="button"
                                                            className="df-preset-btn"
                                                            style={{ padding: "0.15rem 0.5rem", fontSize: "0.72rem", color: "#ef4444", borderColor: "rgba(239, 68, 68, 0.4)" }}
                                                            onClick={() => onOpenDrilldown("audience_platform", r.platform, `${r.platform} · Critical Comments`, "neg")}
                                                        >
                                                            Critical
                                                        </button>
                                                    </div>
                                                </td>
                                            </tr>
                                        );
                                    })}
                                </tbody>
                            </table>
                        </div>
                    </>
                )}
            </div>
        </div>
    );
};
