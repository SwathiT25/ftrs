import React, { useState, useEffect } from "react";
import "../ExploreTheme.css";
import DateInputDDMMYYYY from "../../../components/common/DateInputDDMMYYYY";
import { formatDateTime } from "../../../utils/dateTime";
import {
    fetchTrendingTopics,
    searchTopicTrend,
} from "../../../services/socialSignal";
import type {
    TrendingTopicItem,
    WhyTrendingItem,
    SearchTrendResponse,
} from "../../../services/socialSignal";
import type { PlatformInfo } from "../../../services/postViewer";
import { SECURITY_THEMES, SUBTOPICS_CATALOG } from "../taxonomy";

interface TrendingTopicsViewProps {
    platforms: PlatformInfo[];
    onOpenDrilldown: (view: string, key: string, title: string) => void;
}

const getTodayIso = () => new Date().toISOString().split("T")[0];
const getDaysAgoIso = (days: number) => {
    const d = new Date();
    d.setDate(d.getDate() - days);
    return d.toISOString().split("T")[0];
};
const formatIsoToDDMMYYYY = (iso: string) => {
    const [y, m, d] = iso.split("-");
    return y && m && d ? `${d}/${m}/${y}` : iso;
};

export const TrendingTopicsView: React.FC<TrendingTopicsViewProps> = ({
    platforms,
    onOpenDrilldown,
}) => {
    // Filter states matching Image 1
    const [datePreset, setDatePreset] = useState<number>(7);
    const [fromDate, setFromDate] = useState<string>(() => getDaysAgoIso(6));
    const [toDate, setToDate] = useState<string>(() => getTodayIso());
    const [selectedPlatforms, setSelectedPlatforms] = useState<Record<string, boolean>>({});
    const [platformMenuOpen, setPlatformMenuOpen] = useState<boolean>(false);
    const [searchQuery, setSearchQuery] = useState<string>("");
    const [selectedTheme, setSelectedTheme] = useState<string>("");
    const [selectedSubtopic, setSelectedSubtopic] = useState<string>("");
    const [includeNotRelevant, setIncludeNotRelevant] = useState<boolean>(false);
    const [includeNeedsReview, setIncludeNeedsReview] = useState<boolean>(false);
    const [showTop, setShowTop] = useState<number>(25);

    // Data states
    const [loading, setLoading] = useState<boolean>(false);
    const [topics, setTopics] = useState<TrendingTopicItem[]>([]);
    const [whyTrending, setWhyTrending] = useState<WhyTrendingItem[]>([]);
    const [searchResult, setSearchResult] = useState<SearchTrendResponse | null>(null);
    const [searchLoading, setSearchLoading] = useState<boolean>(false);

    const activePlatCount = Object.values(selectedPlatforms).filter(Boolean).length;
    const activePlatList = Object.keys(selectedPlatforms).filter((p) => selectedPlatforms[p]);

    // Active filters tracking for instant visibility under filter card
    const activeFilters: Array<{ id: string; label: string; onRemove: () => void }> = [];
    if (datePreset > 0) {
        activeFilters.push({
            id: "preset",
            label: `Window: Last ${datePreset}d (${fromDate} – ${toDate})`,
            onRemove: () => handlePreset(7),
        });
    } else {
        activeFilters.push({
            id: "dates",
            label: `Dates: ${fromDate} – ${toDate}`,
            onRemove: () => handlePreset(7),
        });
    }
    if (activePlatCount > 0) {
        activeFilters.push({
            id: "plats",
            label: `Platforms (${activePlatCount}): ${activePlatList.slice(0, 3).join(", ")}${activePlatCount > 3 ? "..." : ""}`,
            onRemove: () => {
                setSelectedPlatforms({});
            },
        });
    }
    if (searchQuery.trim()) {
        activeFilters.push({
            id: "q",
            label: `Search: "${searchQuery}"`,
            onRemove: () => {
                setSearchQuery("");
                setSearchResult(null);
                loadData();
            },
        });
    }
    if (selectedTheme) {
        const tMatch = SECURITY_THEMES.find((t) => t.id === selectedTheme);
        activeFilters.push({
            id: "theme",
            label: `Theme: ${tMatch ? tMatch.label : selectedTheme}`,
            onRemove: () => handleThemeChange(""),
        });
    }
    if (selectedSubtopic) {
        const sMatch = SUBTOPICS_CATALOG.find((s) => s.id === selectedSubtopic);
        activeFilters.push({
            id: "subtopic",
            label: `Subtopic: ${sMatch ? sMatch.label : selectedSubtopic}`,
            onRemove: () => setSelectedSubtopic(""),
        });
    }
    if (includeNotRelevant) {
        activeFilters.push({
            id: "not_rel",
            label: "+ Not Relevant",
            onRemove: () => setIncludeNotRelevant(false),
        });
    }
    if (includeNeedsReview) {
        activeFilters.push({
            id: "needs_rev",
            label: "+ Needs Review",
            onRemove: () => setIncludeNeedsReview(false),
        });
    }
    if (showTop !== 25) {
        activeFilters.push({
            id: "top",
            label: `Limit: ${showTop}`,
            onRemove: () => setShowTop(25),
        });
    }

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

    const availableSubtopics = selectedTheme
        ? SUBTOPICS_CATALOG.filter((s) => s.themeId === selectedTheme.slice(0, 3))
        : SUBTOPICS_CATALOG;

    const handleThemeChange = (newTheme: string) => {
        setSelectedTheme(newTheme);
        if (newTheme && selectedSubtopic && !selectedSubtopic.startsWith(newTheme.slice(0, 3))) {
            setSelectedSubtopic("");
        }
    };

    const loadData = async (refresh: boolean = false) => {
        setLoading(true);
        try {
            const isSub = Boolean(selectedSubtopic);
            const res = await fetchTrendingTopics({
                from_date: fromDate || undefined,
                to_date: toDate || undefined,
                platforms: activePlatList.length > 0 ? activePlatList.join(",") : undefined,
                grain: isSub ? "subtopic" : "theme",
                theme: selectedTheme ? selectedTheme.slice(0, 3) : undefined,
                subtopic: selectedSubtopic || undefined,
                limit: showTop,
                refresh,
            });
            let items = res.topics || [];
            // Strictly enforce the 9 macro security themes or official subtopics (+ checkboxes)
            items = items.filter((t) => {
                if (t.topic === "Not Relevant") return includeNotRelevant;
                if (t.topic === "Needs Review") return includeNeedsReview;
                return t.topic.startsWith("D0");
            });
            if (selectedTheme) {
                const prefix = selectedTheme.slice(0, 3);
                items = items.filter((t) => t.topic.startsWith(prefix));
            }
            if (selectedSubtopic) {
                items = items.filter((t) => t.topic.startsWith(selectedSubtopic) || (t as any).subtopic?.startsWith(selectedSubtopic));
            }
            setTopics(items.slice(0, showTop));
            let whyItems = (res.why_trending || []).filter((w) => {
                if (w.topic === "Not Relevant") return includeNotRelevant;
                if (w.topic === "Needs Review") return includeNeedsReview;
                return w.topic.startsWith("D0");
            });
            setWhyTrending(whyItems);
        } catch (err) {
            console.error("Failed to load trending topics:", err);
        } finally {
            setLoading(false);
        }
    };

    const handleSearch = async () => {
        if (!searchQuery.trim()) {
            setSearchResult(null);
            loadData();
            return;
        }
        setSearchLoading(true);
        try {
            const res = await searchTopicTrend({
                q: searchQuery.trim(),
                from_date: fromDate || undefined,
                to_date: toDate || undefined,
                platforms: activePlatList.length > 0 ? activePlatList.join(",") : undefined,
                limit: showTop,
            });
            setSearchResult(res);
        } catch (err) {
            console.error("Search failed:", err);
        } finally {
            setSearchLoading(false);
        }
    };

    const handleReset = () => {
        setDatePreset(7);
        setFromDate(getDaysAgoIso(6));
        setToDate(getTodayIso());
        setSelectedPlatforms({});
        setSearchQuery("");
        setSelectedTheme("");
        setSelectedSubtopic("");
        setIncludeNotRelevant(false);
        setIncludeNeedsReview(false);
        setShowTop(25);
        setSearchResult(null);
    };

    useEffect(() => {
        if (!searchQuery.trim()) {
            loadData();
        }
    }, [fromDate, toDate, selectedPlatforms, selectedTheme, selectedSubtopic, includeNotRelevant, includeNeedsReview, showTop]);

    const getStageColor = (stage: string) => {
        switch (stage.toLowerCase()) {
            case "rising":
                return "#10b981";
            case "starting":
                return "#3b82f6";
            case "peak":
                return "#f59e0b";
            case "declining":
                return "#ef4444";
            default:
                return "#94a3b8";
        }
    };

    return (
        <div style={{ display: "flex", flexDirection: "column", gap: "1.25rem" }}>
            {/* ══════════════════════════════════════════════════════════════════
                TOP ROW: TWO-COLUMN SIDE-BY-SIDE SPLIT (2/3 POSTS, 1/3 FILTERS)
                LEFT: "Why these are trending (top 5)" showcase with scrollbar (2/3 width)
                RIGHT: Filter controls & active filters banner (1/3 width)
            ══════════════════════════════════════════════════════════════════ */}
            <div style={{ display: "grid", gridTemplateColumns: "minmax(0, 2fr) minmax(0, 1fr)", gap: "1.25rem", alignItems: "stretch" }}>
                {/* Left Side: Trending Topics Showcase (Top 5 stacked vertically with scrollbar) */}
                <div
                    className="ex-card"
                    style={{
                        margin: 0,
                        display: "flex",
                        flexDirection: "column",
                        height: "470px",
                        boxSizing: "border-box",
                        background: "rgba(10, 18, 36, 0.95)",
                    }}
                >
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "0.2rem" }}>
                        <div className="ex-card-t" style={{ margin: 0, fontSize: "0.95rem" }}>
                            Why these are trending (top 5)
                        </div>
                        <span style={{ fontSize: "0.72rem", color: "#60a5fa", fontWeight: 600 }}>
                            {whyTrending.length} {whyTrending.length === 1 ? "Topic" : "Topics"}
                        </span>
                    </div>
                    <div style={{ fontSize: "0.76rem", color: "#64748b", marginBottom: "0.6rem" }}>
                        Emergence leaders ranked by period-over-period acceleration.
                    </div>

                    <div
                        style={{
                            flex: 1,
                            overflowY: "auto",
                            display: "flex",
                            flexDirection: "column",
                            gap: "0.65rem",
                            paddingRight: "0.35rem",
                        }}
                    >
                        {whyTrending.length === 0 ? (
                            <div style={{ padding: "2rem", textAlign: "center", color: "#94a3b8", fontSize: "0.85rem" }}>
                                {loading ? "Evaluating emergence signals..." : "No trending topics detected for this window."}
                            </div>
                        ) : (
                            whyTrending.map((w) => (
                                <div
                                    key={w.rank}
                                    style={{
                                        background: "rgba(15, 23, 42, 0.75)",
                                        border: "1px solid rgba(59, 130, 246, 0.22)",
                                        borderRadius: "6px",
                                        padding: "0.65rem 0.8rem",
                                        display: "flex",
                                        flexDirection: "column",
                                        gap: "0.35rem",
                                    }}
                                >
                                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: "0.5rem" }}>
                                        <div style={{ fontWeight: 700, color: "#ffffff", fontSize: "0.85rem", lineHeight: 1.3 }}>
                                            {w.rank}. {w.topic}
                                        </div>
                                        <span
                                            className="ex-chip"
                                            style={{
                                                color: getStageColor(w.stage),
                                                borderColor: getStageColor(w.stage),
                                                fontSize: "0.68rem",
                                                fontWeight: 700,
                                                padding: "0.1rem 0.4rem",
                                                whiteSpace: "nowrap",
                                            }}
                                        >
                                            {w.stage || "TOO LITTLE DATA"}
                                        </span>
                                    </div>
                                    <ul style={{ margin: "0.2rem 0 0.35rem 1rem", padding: 0, fontSize: "0.76rem", color: "#94a3b8", lineHeight: 1.4 }}>
                                        {w.bullets.map((b, idx) => (
                                            <li key={idx} style={{ marginBottom: "0.15rem" }}>{b}</li>
                                        ))}
                                    </ul>
                                    <div style={{ display: "flex", justifyContent: "flex-end" }}>
                                        <button
                                            type="button"
                                            className="df-preset-btn"
                                            style={{ padding: "0.15rem 0.5rem", fontSize: "0.72rem" }}
                                            onClick={() => onOpenDrilldown("topic", w.topic, w.topic)}
                                        >
                                            Inspect Posts →
                                        </button>
                                    </div>
                                </div>
                            ))
                        )}
                    </div>
                </div>

                {/* Right Side: Filters Container */}
                <div
                    className="ex-ctl"
                    style={{
                        margin: 0,
                        display: "flex",
                        flexDirection: "column",
                        height: "470px",
                        boxSizing: "border-box",
                        overflowY: "auto",
                        gap: "0.65rem",
                        justifyContent: "flex-start",
                    }}
                >
                    {/* Data freshness notice */}
                    <details className="ex-warn" style={{ margin: 0 }}>
                        <summary style={{ cursor: "pointer", fontWeight: 600, fontSize: "0.78rem" }}>
                            <span>Data freshness notice ({formatIsoToDDMMYYYY(getTodayIso())} is live)</span>
                            <span className="ex-explain-hint"> — click to see notice</span>
                        </summary>
                        <div style={{ marginTop: "0.35rem", fontSize: "0.75rem" }}>
                            {formatIsoToDDMMYYYY(getTodayIso())} is an ongoing live collection window. Analytics metrics refresh automatically every 1 minute for new posts and every 5 minutes for cross-platform spread, entity rollups, and risk profiles.
                        </div>
                    </details>

                    {/* Row 1: Date Range Presets & Inputs */}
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

                    {/* Row 2: Platforms & Search Topic/Text */}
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
                            onKeyDown={(e) => e.key === "Enter" && handleSearch()}
                        />
                    </div>

                    {/* Row 3: Security Theme & Review Toggles */}
                    <div className="ex-row">
                        <select
                            className="ex-top"
                            value={selectedTheme}
                            onChange={(e) => handleThemeChange(e.target.value)}
                        >
                            {SECURITY_THEMES.map((t) => (
                                <option key={t.id} value={t.id}>
                                    {t.label}
                                </option>
                            ))}
                        </select>

                        <select
                            className="ex-top"
                            value={selectedSubtopic}
                            onChange={(e) => setSelectedSubtopic(e.target.value)}
                        >
                            <option value="">Any subtopic</option>
                            {availableSubtopics.map((s) => (
                                <option key={s.id} value={s.id}>
                                    {s.label}
                                </option>
                            ))}
                        </select>

                        <label className="ex-plat-opt">
                            <input
                                type="checkbox"
                                checked={includeNotRelevant}
                                onChange={(e) => setIncludeNotRelevant(e.target.checked)}
                            />
                            <span> Include Not Relevant</span>
                        </label>

                        <label className="ex-plat-opt">
                            <input
                                type="checkbox"
                                checked={includeNeedsReview}
                                onChange={(e) => setIncludeNeedsReview(e.target.checked)}
                            />
                            <span> Include Needs Review</span>
                        </label>
                    </div>

                    {/* Row 4: Page Size, Search, Reset */}
                    <div className="ex-row">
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
                            onClick={handleSearch}
                            disabled={searchLoading}
                        >
                            {searchLoading ? "Searching..." : "Search"}
                        </button>

                        <button
                            type="button"
                            className="df-preset-btn"
                            onClick={handleReset}
                        >
                            Reset
                        </button>
                    </div>

                    {/* Active Filters Strip inside the filter box */}
                    {activeFilters.length > 0 && (
                        <div style={{ marginTop: "auto", display: "flex", flexWrap: "wrap", alignItems: "center", gap: "0.4rem", padding: "0.4rem 0.6rem", background: "rgba(15, 23, 42, 0.6)", borderRadius: "6px", border: "1px solid rgba(59, 130, 246, 0.25)", fontSize: "0.75rem" }}>
                            <span style={{ fontWeight: 600, color: "#60a5fa", display: "flex", alignItems: "center", gap: "0.2rem" }}>
                                Filters ({activeFilters.length}):
                            </span>
                            {activeFilters.map((af) => (
                                <span key={af.id} style={{ display: "inline-flex", alignItems: "center", gap: "0.25rem", padding: "0.1rem 0.4rem", borderRadius: "4px", background: "rgba(59, 130, 246, 0.15)", border: "1px solid rgba(59, 130, 246, 0.3)", color: "#e2e8f0" }}>
                                    <span>{af.label}</span>
                                    <button
                                        type="button"
                                        onClick={af.onRemove}
                                        style={{ background: "none", border: "none", color: "#94a3b8", cursor: "pointer", padding: "0 0.1rem", fontSize: "0.85rem", lineHeight: 1 }}
                                        title="Remove filter"
                                    >
                                        ×
                                    </button>
                                </span>
                            ))}
                            <button
                                type="button"
                                onClick={handleReset}
                                style={{ marginLeft: "auto", background: "none", border: "none", color: "#60a5fa", textDecoration: "underline", cursor: "pointer", fontSize: "0.72rem" }}
                            >
                                Reset all
                            </button>
                        </div>
                    )}
                </div>
            </div>

            {/* ══════════════════════════════════════════════════════════════════
                BOTTOM SECTION: TRENDING SECURITY THEMES FULL-WIDTH TABLE
            ══════════════════════════════════════════════════════════════════ */}
            <div className="ex-card">
                <div className="ex-card-t">Trending Topics</div>

                {/* Collapsible Methodology Explanation */}
                <details className="ex-explain">
                    <summary>
                        <span>Trending topics</span>
                        <span className="ex-explain-hint"> — click to see explanation</span>
                    </summary>
                    <p>
                        Security themes (D01–D09) ranked by growth against the previous period (the selected days against the same number of days just before; shown only with enough posts in both), not by post volume; more posts break ties. Shows posts, growth, multi-platform presence, and a stage (starting / rising / peak / steady / declining). Rising or declining is called only when the change is statistically clear across observed channels (q &lt; 0.05); otherwise the stage is peak or steady. Click any row or Inspect button to examine underlying live telemetry posts.
                    </p>
                </details>

                {/* Subheading row matching Image 1 */}
                <div style={{ fontSize: "0.78rem", color: "#64748b", margin: "0.6rem 0 0.8rem", fontWeight: 600 }}>
                    • TRENDING SECURITY THEMES ({topics.length}) — {topics.length} ROWS
                </div>

                {/* Keyword Search Result Mode */}
                {searchResult ? (
                    <div style={{ marginTop: "0.5rem" }}>
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "0.75rem" }}>
                            <div style={{ fontWeight: 600, color: "#ffffff", fontSize: "0.95rem" }}>
                                Trend Timeline for &ldquo;{searchResult.query}&rdquo; ({searchResult.total_matches.toLocaleString()} matches)
                            </div>
                            <button
                                type="button"
                                className="df-preset-btn"
                                onClick={() => {
                                    setSearchResult(null);
                                    setSearchQuery("");
                                    loadData();
                                }}
                            >
                                ← Back to Macro Themes
                            </button>
                        </div>

                        <div className="ex-chips">
                            {Object.entries(searchResult.platform_totals).map(([plat, cnt]) => (
                                <span key={plat} className="ex-chip">
                                    {plat}: {cnt.toLocaleString()} posts
                                </span>
                            ))}
                        </div>

                        <div style={{ marginTop: "1rem" }}>
                            {searchResult.sample_posts.map((p) => (
                                <div key={p.post_uid} className="ex-post">
                                    <div className="ex-post-top">
                                        <span className="ex-chip">{p.platform}</span>
                                        <span>{p.posted_at ? formatDateTime(p.posted_at, "utc") : "Date N/A"}</span>
                                    </div>
                                    <div className="ex-post-text">
                                        <strong>{p.topic}</strong> / {p.subtopic}
                                    </div>
                                    <div className="ex-why-act">
                                        <button
                                            type="button"
                                            className="df-preset-btn"
                                            onClick={() => onOpenDrilldown("post", p.post_uid, `Post ${p.native_id}`)}
                                        >
                                            Inspect Post
                                        </button>
                                    </div>
                                </div>
                            ))}
                        </div>
                    </div>
                ) : (
                    <div className="ex-table-wrap">
                        <table className="ex-table">
                            <thead>
                                <tr>
                                    <th>Theme</th>
                                    <th className="num">Posts</th>
                                    <th className="num">Growth</th>
                                    <th className="num">Emergence</th>
                                    <th className="num">Min q</th>
                                    <th className="num">Alert days</th>
                                    <th className="num">Burst days</th>
                                    <th className="num">Momentum</th>
                                    <th className="num">Platforms</th>
                                    <th style={{ textAlign: "center" }}>Stage</th>
                                    <th style={{ textAlign: "right" }}>Actions</th>
                                </tr>
                            </thead>
                            <tbody>
                                {loading ? (
                                    <tr>
                                        <td colSpan={11} style={{ textAlign: "center", padding: "2rem" }}>
                                            Computing live emergence metrics from PostgreSQL...
                                        </td>
                                    </tr>
                                ) : topics.length === 0 ? (
                                    <tr>
                                        <td colSpan={11} style={{ textAlign: "center", padding: "2rem", color: "#94a3b8" }}>
                                            No topics match the selected filter combination.
                                        </td>
                                    </tr>
                                ) : (
                                    topics.map((t) => (
                                        <tr key={t.topic}>
                                            <td style={{ fontWeight: 600 }}>{t.topic}</td>
                                            <td className="num" style={{ fontWeight: 700 }}>
                                                {t.posts.toLocaleString()}
                                            </td>
                                            <td
                                                className="num"
                                                style={{
                                                    color: t.growth != null && t.growth >= 0 ? "#10b981" : "#ef4444",
                                                    fontWeight: 700,
                                                }}
                                            >
                                                {t.growth != null
                                                    ? `${t.growth >= 0 ? "+" : ""}${t.growth_pct}%`
                                                    : "—"}
                                            </td>
                                            <td className="num" style={{ color: "#60a5fa" }}>
                                                {t.emergence.toFixed(2)}
                                            </td>
                                            <td className="num">
                                                {t.min_q < 0.001 ? "<0.001" : t.min_q.toFixed(3)}
                                            </td>
                                            <td className="num" style={{ color: t.alert_days > 0 ? "#f59e0b" : "#94a3b8" }}>
                                                {t.alert_days}
                                            </td>
                                            <td className="num">{t.burst_days}</td>
                                            <td className="num">
                                                {t.momentum >= 0 ? "+" : ""}
                                                {t.momentum.toFixed(2)}
                                            </td>
                                            <td className="num">{t.platforms}</td>
                                            <td style={{ textAlign: "center" }}>
                                                <span
                                                    className="ex-chip"
                                                    style={{
                                                        color: getStageColor(t.stage),
                                                        borderColor: getStageColor(t.stage),
                                                        fontWeight: 600,
                                                    }}
                                                >
                                                    {t.stage}
                                                </span>
                                            </td>
                                            <td style={{ textAlign: "right" }}>
                                                <button
                                                    type="button"
                                                    className="df-preset-btn"
                                                    style={{ padding: "0.15rem 0.5rem", fontSize: "0.72rem" }}
                                                    onClick={() => onOpenDrilldown("topic", t.topic, t.topic)}
                                                >
                                                    Posts
                                                </button>
                                            </td>
                                        </tr>
                                    ))
                                )}
                            </tbody>
                        </table>
                    </div>
                )}
            </div>
        </div>
    );
};
