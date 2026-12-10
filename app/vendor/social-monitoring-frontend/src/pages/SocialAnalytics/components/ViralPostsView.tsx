import React, { useState, useEffect } from "react";
import "../ExploreTheme.css";
import DateInputDDMMYYYY from "../../../components/common/DateInputDDMMYYYY";
import { fetchViralPosts } from "../../../services/socialSignal";
import type { BreakoutGroup, ViralPostItem } from "../../../services/socialSignal";
import type { PlatformInfo } from "../../../services/postViewer";
import { SECURITY_THEMES, SUBTOPICS_CATALOG } from "../taxonomy";

interface ViralPostsViewProps {
    platforms: PlatformInfo[];
    onOpenDrilldown: (view: string, key: string, title: string) => void;
}

export const ViralPostsView: React.FC<ViralPostsViewProps> = ({
    platforms,
    onOpenDrilldown,
}) => {
    // Filter states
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
    const [includeNotRelevant, setIncludeNotRelevant] = useState<boolean>(false);
    const [includeNeedsReview, setIncludeNeedsReview] = useState<boolean>(false);
    const [showTop, setShowTop] = useState<number>(25);

    // Ranking, Activity & Retweet filters matching older application (Image 3)
    const [rankBy, setRankBy] = useState<"views" | "virality">("views");
    const [vorder, setVorder] = useState<string>("biggest");
    const [vshow, setVshow] = useState<number>(0); // 0 = overall, 3 = top 3 per platform
    const [floor, setFloor] = useState<string>("top10");
    const [threshold, setThreshold] = useState<string>("all");
    const [retweets, setRetweets] = useState<string>("include");

    // Data states
    const [loading, setLoading] = useState<boolean>(false);
    const [breakoutGroups, setBreakoutGroups] = useState<BreakoutGroup[]>([]);
    const [viralPosts, setViralPosts] = useState<ViralPostItem[]>([]);
    const [withViews, setWithViews] = useState<ViralPostItem[]>([]);
    const [withoutViews, setWithoutViews] = useState<ViralPostItem[]>([]);
    const [totalMatched, setTotalMatched] = useState<number>(0);

    const activePlatCount = Object.values(selectedPlatforms).filter(Boolean).length;
    const activePlatList = Object.keys(selectedPlatforms).filter((p) => selectedPlatforms[p]);

    const availableSubtopics = selectedTheme
        ? SUBTOPICS_CATALOG.filter((s) => s.themeId === selectedTheme.slice(0, 3))
        : SUBTOPICS_CATALOG;

    const handleThemeChange = (newTheme: string) => {
        setSelectedTheme(newTheme);
        if (newTheme && selectedSubtopic && !selectedSubtopic.startsWith(newTheme.slice(0, 3))) {
            setSelectedSubtopic("");
        }
    };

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
            const res = await fetchViralPosts({
                from_date: fromDate || undefined,
                to_date: toDate || undefined,
                platforms: activePlatList.length > 0 ? activePlatList.join(",") : undefined,
                theme: selectedTheme ? selectedTheme.slice(0, 3) : undefined,
                subtopic: selectedSubtopic || undefined,
                include_not_relevant: includeNotRelevant,
                include_needs_review: includeNeedsReview,
                rank_by: rankBy,
                order: rankBy === "views" ? "biggest" : vorder,
                floor,
                threshold,
                retweets,
                per_platform: vshow,
                q: searchQuery.trim() || undefined,
                limit: showTop,
                refresh,
            });

            // Strictly filter breakout groups to 9 macro themes + review flags
            let bGroups = (res.breakout_groups || []).filter((g) => {
                const top = g.theme || g.topic || "";
                if (top === "Not Relevant") return includeNotRelevant;
                if (top === "Needs Review") return includeNeedsReview;
                return top.startsWith("D0");
            });

            if (selectedTheme) {
                const prefix = selectedTheme.slice(0, 3);
                bGroups = bGroups.filter((g) => g.topic.startsWith(prefix));
            }

            setBreakoutGroups(bGroups.slice(0, showTop));
            setViralPosts(res.posts || []);
            setWithViews(res.with_views || []);
            setWithoutViews(res.without_views || []);
            setTotalMatched(res.total_posts || (res.posts || []).length);
        } catch (err) {
            console.error("Failed to load viral posts:", err);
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
        setIncludeNotRelevant(false);
        setIncludeNeedsReview(false);
        setShowTop(25);
        setRankBy("views");
        setVorder("biggest");
        setVshow(0);
        setFloor("top10");
        setThreshold("all");
        setRetweets("include");
    };

    useEffect(() => {
        loadData();
    }, [fromDate, toDate, selectedPlatforms, selectedTheme, selectedSubtopic, includeNotRelevant, includeNeedsReview, rankBy, vorder, vshow, floor, threshold, retweets, showTop]);

    // Active filters tracking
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
            onRemove: () => setSelectedPlatforms({}),
        });
    }
    if (searchQuery.trim()) {
        activeFilters.push({
            id: "q",
            label: `Search: "${searchQuery}"`,
            onRemove: () => setSearchQuery(""),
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
    if (rankBy !== "views") {
        activeFilters.push({
            id: "rank_by",
            label: "Rank: Viral Ranking",
            onRemove: () => setRankBy("views"),
        });
    }
    if (threshold !== "all") {
        activeFilters.push({
            id: "thresh",
            label: "Threshold: Viral Breakout",
            onRemove: () => setThreshold("all"),
        });
    }
    if (retweets !== "include") {
        activeFilters.push({
            id: "rt",
            label: "Retweets: Original Only",
            onRemove: () => setRetweets("include"),
        });
    }

    // Helper to render post card
    const renderPostCard = (p: ViralPostItem, idx: number) => {
        const hasViews = p.views != null && p.views > 0;
        return (
            <div
                key={p.post_uid || idx}
                style={{
                    background: "rgba(15, 23, 42, 0.75)",
                    border: "1px solid rgba(59, 130, 246, 0.22)",
                    borderRadius: "6px",
                    padding: "0.75rem 0.85rem",
                    display: "flex",
                    flexDirection: "column",
                    gap: "0.4rem",
                }}
            >
                {/* Header Strip */}
                <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: "0.4rem" }}>
                    <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: "0.4rem", fontSize: "0.76rem" }}>
                        <span className="ex-chip origin">{p.platform}</span>
                        {p.is_retweet && (
                            <span className="ex-chip" style={{ background: "rgba(234, 179, 8, 0.15)", color: "#eab308", borderColor: "#ca8a04", fontSize: "0.7rem", padding: "0.05rem 0.35rem" }}>
                                Retweet
                            </span>
                        )}
                        {p.posted_at && (
                            <span style={{ color: "#64748b" }}>
                                {p.posted_at.split("T")[0].split(" ")[0]}
                            </span>
                        )}
                        {p.author_name && (
                            <span style={{ fontWeight: 600, color: "#cbd5e1" }}>
                                @{p.author_name}
                            </span>
                        )}
                    </div>

                    <div style={{ display: "flex", alignItems: "center", gap: "0.5rem", fontSize: "0.76rem" }}>
                        {hasViews ? (
                            <span style={{ fontWeight: 700, color: "#38bdf8" }}>
                                {Number(p.views).toLocaleString()} views
                            </span>
                        ) : p.engagement > 0 ? (
                            <span style={{ fontWeight: 700, color: "#f59e0b" }}>
                                engagement {p.engagement.toLocaleString()}
                            </span>
                        ) : null}

                        {p.attention_mult > 0 && (
                            <span style={{ color: "#94a3b8", fontSize: "0.72rem" }}>
                                (amplification {p.attention_mult_display})
                            </span>
                        )}
                    </div>
                </div>

                {/* Metrics */}
                {((p.likes != null && p.likes > 0) || (p.shares != null && p.shares > 0) || (p.comments != null && p.comments > 0)) && (
                    <div style={{ display: "flex", gap: "0.75rem", fontSize: "0.72rem", color: "#94a3b8" }}>
                        {p.likes != null && <span>{p.likes.toLocaleString()} likes</span>}
                        {p.comments != null && <span>{p.comments.toLocaleString()} comments</span>}
                        {p.shares != null && <span>{p.shares.toLocaleString()} shares</span>}
                    </div>
                )}

                {/* Post Text Content Snippet */}
                {p.text ? (
                    <div
                        style={{
                            margin: "0.2rem 0",
                            padding: "0.5rem 0.65rem",
                            borderRadius: "5px",
                            background: "rgba(10, 16, 32, 0.65)",
                            border: "1px solid rgba(255, 255, 255, 0.05)",
                            color: "#e2e8f0",
                            fontSize: "0.82rem",
                            lineHeight: 1.45,
                            whiteSpace: "pre-wrap",
                            wordBreak: "break-word",
                            maxHeight: "6.5rem",
                            overflowY: "auto",
                        }}
                    >
                        {p.text}
                    </div>
                ) : (
                    <div style={{ fontStyle: "italic", color: "#64748b", fontSize: "0.75rem" }}>
                        (no text content captured for this record)
                    </div>
                )}

                {/* Footer Actions */}
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: "0.15rem" }}>
                    {p.url ? (
                        <a
                            href={p.url}
                            target="_blank"
                            rel="noopener noreferrer"
                            style={{ color: "#38bdf8", fontSize: "0.75rem", textDecoration: "none", fontWeight: 600 }}
                            onMouseEnter={(e) => (e.currentTarget.style.textDecoration = "underline")}
                            onMouseLeave={(e) => (e.currentTarget.style.textDecoration = "none")}
                        >
                            Open source ↗
                        </a>
                    ) : <span />}

                    <button
                        type="button"
                        className="df-preset-btn"
                        style={{ padding: "0.15rem 0.5rem", fontSize: "0.72rem" }}
                        onClick={() => onOpenDrilldown("post", p.post_uid, `Post ${p.native_id || p.post_uid.slice(0, 8)}`)}
                    >
                        Inspect Post
                    </button>
                </div>
            </div>
        );
    };

    return (
        <div style={{ display: "flex", flexDirection: "column", gap: "1.25rem" }}>
            {/* ══════════════════════════════════════════════════════════════════
                TOP ROW: TWO-COLUMN SIDE-BY-SIDE SPLIT (2/3 POSTS, 1/3 FILTERS)
                LEFT: "Top Viral Posts" showcase box with scrollbar (2/3 width)
                RIGHT: Filter controls box with scrollbar (1/3 width)
            ══════════════════════════════════════════════════════════════════ */}
            <div style={{ display: "grid", gridTemplateColumns: "minmax(0, 2fr) minmax(0, 1fr)", gap: "1.25rem", alignItems: "stretch" }}>
                {/* Left Side: Viral Posts Showcase (Stacked vertically with scrollbar) */}
                <div
                    className="ex-card"
                    style={{
                        margin: 0,
                        display: "flex",
                        flexDirection: "column",
                        height: "500px",
                        boxSizing: "border-box",
                        background: "rgba(10, 18, 36, 0.95)",
                    }}
                >
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "0.2rem" }}>
                        <div className="ex-card-t" style={{ margin: 0, fontSize: "0.95rem" }}>
                            Top Viral Posts
                        </div>
                        <span style={{ fontSize: "0.72rem", color: "#f59e0b", fontWeight: 600 }}>
                            {viralPosts.length} posts
                        </span>
                    </div>
                    <div style={{ fontSize: "0.76rem", color: "#64748b", marginBottom: "0.6rem" }}>
                        Individual breakout posts with verified reach, text and live telemetry.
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
                        {viralPosts.length === 0 ? (
                            <div style={{ padding: "2rem", textAlign: "center", color: "#94a3b8", fontSize: "0.85rem" }}>
                                {loading ? "Evaluating breakout percentiles..." : "No viral posts found for this filter combination."}
                            </div>
                        ) : (
                            viralPosts.slice(0, 15).map((p, idx) => renderPostCard(p, idx))
                        )}
                    </div>
                </div>

                {/* Right Side: Filters Container (Height matched with scrollbar) */}
                <div
                    className="ex-ctl"
                    style={{
                        margin: 0,
                        display: "flex",
                        flexDirection: "column",
                        height: "500px",
                        boxSizing: "border-box",
                        overflowY: "auto",
                        gap: "0.65rem",
                        justifyContent: "flex-start",
                    }}
                >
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

                    {/* Row 2: Platforms & Search Keyword */}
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
                            placeholder="Search a keyword…"
                            value={searchQuery}
                            onChange={(e) => setSearchQuery(e.target.value)}
                            onKeyDown={(e) => e.key === "Enter" && loadData(true)}
                        />
                    </div>

                    {/* Row 3: Security Theme & Subtopic with Review Toggles */}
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

                    {/* Row 4: Image 3 Ranking, Threshold & Retweets Controls */}
                    <div className="ex-row" style={{ flexWrap: "wrap", gap: "0.4rem" }}>
                        <span className="bds-label">RANK BY</span>
                        <button
                            type="button"
                            className={`df-preset-btn ${rankBy === "views" ? "active" : ""}`}
                            onClick={() => setRankBy("views")}
                        >
                            Views
                        </button>
                        <button
                            type="button"
                            className={`df-preset-btn ${rankBy === "virality" ? "active" : ""}`}
                            onClick={() => setRankBy("virality")}
                        >
                            Viral ranking
                        </button>

                        <span className="bds-label">THRESHOLD</span>
                        <button
                            type="button"
                            className={`df-preset-btn ${threshold === "all" ? "active" : ""}`}
                            onClick={() => setThreshold("all")}
                        >
                            All posts
                        </button>
                        <button
                            type="button"
                            className={`df-preset-btn ${threshold === "viral" ? "active" : ""}`}
                            onClick={() => setThreshold("viral")}
                        >
                            Viral breakout (Top 10% / P ≥ 0.80)
                        </button>

                        <span className="bds-label">RETWEETS</span>
                        <button
                            type="button"
                            className={`df-preset-btn ${retweets === "include" ? "active" : ""}`}
                            onClick={() => setRetweets("include")}
                        >
                            Include
                        </button>
                        <button
                            type="button"
                            className={`df-preset-btn ${retweets === "hide" ? "active" : ""}`}
                            onClick={() => setRetweets("hide")}
                        >
                            Original only
                        </button>
                    </div>

                    {/* Row 5: Conditional Virality Options (Order, Floor, Show) */}
                    {rankBy === "virality" && (
                        <div className="ex-row" style={{ flexWrap: "wrap", gap: "0.4rem" }}>
                            <span className="bds-label">ORDER</span>
                            {[
                                { id: "biggest", label: "Biggest" },
                                { id: "amplified", label: "Most amplified" },
                                { id: "efficient", label: "Most efficient" },
                            ].map((o) => (
                                <button
                                    key={o.id}
                                    type="button"
                                    className={`df-preset-btn ${vorder === o.id ? "active" : ""}`}
                                    onClick={() => setVorder(o.id)}
                                >
                                    {o.label}
                                </button>
                            ))}

                            <span className="bds-label">MIN ACTIVITY</span>
                            {[
                                { id: "top10", label: "Top 10%" },
                                { id: "median", label: "Median+" },
                                { id: "off", label: "Off" },
                            ].map((m) => (
                                <button
                                    key={m.id}
                                    type="button"
                                    className={`df-preset-btn ${floor === m.id ? "active" : ""}`}
                                    onClick={() => setFloor(m.id)}
                                >
                                    {m.label}
                                </button>
                            ))}

                            <span className="bds-label">SHOW</span>
                            <button
                                type="button"
                                className={`df-preset-btn ${vshow === 0 ? "active" : ""}`}
                                onClick={() => setVshow(0)}
                            >
                                Overall
                            </button>
                            <button
                                type="button"
                                className={`df-preset-btn ${vshow === 3 ? "active" : ""}`}
                                onClick={() => setVshow(3)}
                            >
                                Top 3/plat
                            </button>
                        </div>
                    )}

                    {/* Row 6: Page Size, Search, Reset */}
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

                    {/* Active Filters Strip inside the filter card */}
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
                BOTTOM SECTION: FULL-WIDTH BREAKOUT GROUPS TABLE & TOP POSTS
            ══════════════════════════════════════════════════════════════════ */}
            <div className="ex-card">
                <div className="ex-card-t">Viral Breakout Telemetry</div>

                <details className="ex-explain">
                    <summary>
                        <span>Viral posts</span>
                        <span className="ex-explain-hint"> — click to see explanation</span>
                    </summary>
                    <p>
                        Where posts are performing above their peers, from the stored metrics. Virality percentile = how a post’s amplification ratio (engagement relative to exposure) ranks against posts of the same platform and age (0.5 = typical, higher = stronger), averaged over the group’s rated posts. Observed views are the counter values collected. These are group averages (theme × platform); the individual posts are listed below. Click any row or Inspect button to examine underlying live posts.
                    </p>
                </details>

                {/* Breakout Groups Table (Strictly 9 Themes + review checkboxes) */}
                <div style={{ fontSize: "0.78rem", color: "#64748b", margin: "0.6rem 0 0.8rem", fontWeight: 600 }}>
                    • BREAKOUT GROUPS BY VIRALITY PERCENTILE ({breakoutGroups.length}) — {breakoutGroups.length} ROWS
                </div>

                <div className="ex-table-wrap">
                    <table className="ex-table">
                        <thead>
                            <tr>
                                <th>Theme</th>
                                <th>Platform</th>
                                <th className="num">Posts</th>
                                <th className="num">Virality pct</th>
                                <th className="num">Rated posts</th>
                                <th className="num">Observed views</th>
                                <th className="num">Engagement (log)</th>
                                <th style={{ textAlign: "right" }}>Actions</th>
                            </tr>
                        </thead>
                        <tbody>
                            {loading ? (
                                <tr>
                                    <td colSpan={8} style={{ textAlign: "center", padding: "2rem" }}>
                                        Evaluating breakout percentiles...
                                    </td>
                                </tr>
                            ) : breakoutGroups.length === 0 ? (
                                <tr>
                                    <td colSpan={8} style={{ textAlign: "center", padding: "2rem", color: "#94a3b8" }}>
                                        No breakout groups found for the selected filter combination.
                                    </td>
                                </tr>
                            ) : (
                                breakoutGroups.map((g, idx) => (
                                    <tr key={`${g.topic}_${g.platform}_${idx}`}>
                                        <td style={{ fontWeight: 600 }}>{g.topic}</td>
                                        <td>
                                            <span className="ex-chip">{g.platform}</span>
                                        </td>
                                        <td className="num">{g.posts.toLocaleString()}</td>
                                        <td className="num" style={{ color: "#f59e0b", fontWeight: 700 }}>
                                            {g.virality_pct ? g.virality_pct.toFixed(2) : "—"}
                                        </td>
                                        <td className="num">{g.n_rated.toLocaleString()}</td>
                                        <td className="num">{g.engagement.toLocaleString()}</td>
                                        <td className="num">
                                            {g.engagement > 0 ? Math.log10(g.engagement + 1).toFixed(1) : "0.0"}
                                        </td>
                                        <td style={{ textAlign: "right" }}>
                                            <button
                                                type="button"
                                                className="df-preset-btn"
                                                style={{ padding: "0.15rem 0.5rem", fontSize: "0.72rem" }}
                                                onClick={() =>
                                                    onOpenDrilldown(
                                                        "topic",
                                                        g.topic,
                                                        `${g.topic} · ${g.platform}`
                                                    )
                                                }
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

                {/* ══════════════════════════════════════════════════════════════════
                    TOP INDIVIDUAL POSTS SECTION (IMAGE 2 & IMAGE 3)
                ══════════════════════════════════════════════════════════════════ */}
                <div style={{ marginTop: "2rem", paddingTop: "1.25rem", borderTop: "1px solid rgba(59, 130, 246, 0.15)" }}>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "0.4rem" }}>
                        <div className="ex-card-t" style={{ margin: 0, fontSize: "0.95rem" }}>
                            Top individual posts ({totalMatched.toLocaleString()} match filters)
                        </div>
                        <span style={{ fontSize: "0.75rem", color: "#64748b" }}>
                            Mode: {rankBy === "views" ? "Ranked by observed views" : "Ranked by virality percentile"}
                        </span>
                    </div>

                    {loading ? (
                        <div style={{ textAlign: "center", padding: "2rem", color: "#94a3b8" }}>
                            Retrieving individual breakout posts with live telemetry...
                        </div>
                    ) : rankBy === "views" ? (
                        /* Two-column layout matching Image 3 */
                        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "1.25rem", marginTop: "1rem" }}>
                            {/* Column 1: Ranked by views */}
                            <div>
                                <div style={{ fontWeight: 600, fontSize: "0.85rem", color: "#38bdf8", marginBottom: "0.6rem" }}>
                                    Ranked by views ({withViews.length})
                                </div>
                                <div style={{ display: "flex", flexDirection: "column", gap: "0.65rem" }}>
                                    {withViews.length === 0 ? (
                                        <div style={{ padding: "1.5rem", textAlign: "center", color: "#64748b", fontSize: "0.8rem", background: "rgba(15, 23, 42, 0.4)", borderRadius: "6px" }}>
                                            No posts with direct view counters matched this filter set.
                                        </div>
                                    ) : (
                                        withViews.map((p, idx) => renderPostCard(p, idx))
                                    )}
                                </div>
                            </div>

                            {/* Column 2: No view count — ranked by engagement */}
                            <div>
                                <div style={{ fontWeight: 600, fontSize: "0.85rem", color: "#f59e0b", marginBottom: "0.6rem" }}>
                                    No view count — ranked by engagement ({withoutViews.length})
                                </div>
                                <div style={{ display: "flex", flexDirection: "column", gap: "0.65rem" }}>
                                    {withoutViews.length === 0 ? (
                                        <div style={{ padding: "1.5rem", textAlign: "center", color: "#64748b", fontSize: "0.8rem", background: "rgba(15, 23, 42, 0.4)", borderRadius: "6px" }}>
                                            No posts without view counters matched this filter set.
                                        </div>
                                    ) : (
                                        withoutViews.map((p, idx) => renderPostCard(p, idx))
                                    )}
                                </div>
                            </div>
                        </div>
                    ) : (
                        /* Virality Ranking Mode */
                        <div style={{ display: "flex", flexDirection: "column", gap: "0.65rem", marginTop: "1rem" }}>
                            {viralPosts.length === 0 ? (
                                <div style={{ textAlign: "center", padding: "2rem", color: "#94a3b8" }}>
                                    No individual viral posts match the current threshold and filters.
                                </div>
                            ) : (
                                viralPosts.map((p, idx) => renderPostCard(p, idx))
                            )}
                        </div>
                    )}
                </div>
            </div>
        </div>
    );
};
