import React, { useState, useEffect, useRef } from "react";
import "../ExploreTheme.css";
import DateInputDDMMYYYY from "../../../components/common/DateInputDDMMYYYY";
import { fetchCrossPlatformSpread } from "../../../services/socialSignal";
import type { SpreadStoryItem } from "../../../services/socialSignal";
import type { PlatformInfo } from "../../../services/postViewer";

interface CrossPlatformSpreadViewProps {
    platforms: PlatformInfo[];
    onOpenDrilldown: (view: string, key: string, title: string) => void;
}

export const CrossPlatformSpreadView: React.FC<CrossPlatformSpreadViewProps> = ({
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
    const [showTop, setShowTop] = useState<number>(25);

    // Spread sub-types: stories (Same text), events (Similar meaning), links (Shared links)
    const [subType, setSubType] = useState<"stories" | "links" | "events">("stories");
    const userSelectedSubTypeRef = useRef<boolean>(false);

    // Data states
    const [loading, setLoading] = useState<boolean>(false);
    const [stories, setStories] = useState<SpreadStoryItem[]>([]);

    const activePlatCount = Object.values(selectedPlatforms).filter(Boolean).length;
    const activePlatList = Object.keys(selectedPlatforms).filter((p) => selectedPlatforms[p]);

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
            const res = await fetchCrossPlatformSpread({
                from_date: fromDate || undefined,
                to_date: toDate || undefined,
                platforms: activePlatList.length > 0 ? activePlatList.join(",") : undefined,
                sub_type: subType,
                hide_same_publisher: true,
                limit: showTop,
                refresh,
            });
            const fetched = res.stories || [];

            // If "Same text" has 0 results and user did not explicitly click "Same text", auto-open "Similar meaning"
            if (subType === "stories" && fetched.length === 0 && !userSelectedSubTypeRef.current) {
                setSubType("events");
                return;
            }

            setStories(fetched);
        } catch (err) {
            console.error("Failed to load cross-platform spread:", err);
        } finally {
            setLoading(false);
        }
    };

    const handleSubTypeClick = (st: "stories" | "links" | "events") => {
        userSelectedSubTypeRef.current = true;
        setSubType(st);
    };

    const handleReset = () => {
        userSelectedSubTypeRef.current = false;
        setDatePreset(7);
        const end = new Date();
        const start = new Date(end);
        start.setDate(end.getDate() - 6);
        setFromDate(start.toISOString().split("T")[0]);
        setToDate(end.toISOString().split("T")[0]);
        setSelectedPlatforms({});
        setShowTop(25);
        setSubType("stories");
    };

    useEffect(() => {
        loadData();
    }, [fromDate, toDate, subType, showTop]);

    return (
        <div style={{ display: "flex", flexDirection: "column", gap: "1.25rem" }}>
            {/* ══════════════════════════════════════════════════════════════════
                TOP FILTER OPTIONS BAR (ALL FILTERS CONSOLIDATED)
            ══════════════════════════════════════════════════════════════════ */}
            <div className="ex-ctl">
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

                {/* Row 2: Spread Type Options (Same text, Similar meaning, Shared links), Platforms, Show Count & Reset */}
                <div className="ex-row">
                    <span className="bds-label">SPREAD TYPE</span>
                    {[
                        { id: "stories", label: "Same text" },
                        { id: "events", label: "Similar meaning" },
                        { id: "links", label: "Shared links" },
                    ].map((s) => (
                        <button
                            key={s.id}
                            type="button"
                            className={`df-preset-btn ${subType === s.id ? "active" : ""}`}
                            onClick={() => handleSubTypeClick(s.id as any)}
                        >
                            {s.label}
                        </button>
                    ))}

                    <div className="ex-plat" style={{ marginLeft: "0.5rem" }}>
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
                        onClick={handleReset}
                    >
                        Reset
                    </button>
                </div>
            </div>

            {/* ══════════════════════════════════════════════════════════════════
                MAIN CONTENT: CROSS-PLATFORM SPREAD VIEW
            ══════════════════════════════════════════════════════════════════ */}
            <div className="ex-card">
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: "0.5rem" }}>
                    <div className="ex-card-t" style={{ margin: 0 }}>
                        Cross-Platform Spread ({stories.length} {subType === "events" ? "events" : subType === "links" ? "shared links" : "stories"})
                    </div>
                    <span style={{ fontSize: "0.8rem", color: "#60a5fa", fontWeight: 500 }}>
                        Mode: {subType === "events" ? "Similar Meaning (Semantic)" : subType === "links" ? "Shared Links" : "Same Text (Exact)"}
                    </span>
                </div>

                <details className="ex-explain" style={{ marginBottom: "1rem" }}>
                    <summary>
                        <span>Cross-platform spread</span>
                        <span className="ex-explain-hint"> — click to see explanation</span>
                    </summary>
                    <p>
                        Groups of identical posts, semantic narrative events, or shared links observed across platforms. &quot;Earliest observed&quot; is the first post collected across streams. Spread duration shows elapsed hours across channels.
                    </p>
                </details>

                {/* Fallback Notice for Semantic Events if 0 results in narrow window */}
                {stories.length === 0 && subType === "events" && datePreset !== 0 && (
                    <div style={{
                        padding: "1rem",
                        background: "rgba(30, 58, 138, 0.25)",
                        border: "1px solid rgba(59, 130, 246, 0.4)",
                        borderRadius: "8px",
                        marginBottom: "1rem",
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "space-between"
                    }}>
                        <span style={{ color: "#93c5fd", fontSize: "0.875rem" }}>
                            No semantic spread events found in this date window. Click &quot;Full window&quot; to explore all 2,290+ cross-platform events across historical monitoring data.
                        </span>
                        <button
                            type="button"
                            className="df-preset-btn active"
                            onClick={() => handlePreset(0)}
                        >
                            Open Full Window
                        </button>
                    </div>
                )}

                {/* Stories List */}
                <div className="ex-stories">
                    {loading ? (
                        <div style={{ textAlign: "center", padding: "2.5rem", color: "#94a3b8" }}>
                            Detecting cross-platform diffusion chains...
                        </div>
                    ) : stories.length === 0 ? (
                        <div style={{ textAlign: "center", padding: "2.5rem", color: "#94a3b8" }}>
                            No cross-platform items match the current criteria.
                        </div>
                    ) : (
                        stories.map((s) => (
                            <div key={s.id} className="ex-story">
                                <div className="ex-story-rank">#{s.rank}</div>
                                <div className="ex-story-main">
                                    <div className="ex-story-title">{s.snippet}</div>

                                    <div className="ex-chips">
                                        <span className="ex-chip" style={{ color: "#60a5fa", borderColor: "#3b82f6" }}>
                                            {s.n_platforms} Platforms
                                        </span>
                                        <span className="ex-chip" style={{ color: "#10b981", borderColor: "#10b981" }}>
                                            Spread: {s.spread_display}
                                        </span>
                                        <span className="ex-chip">Earliest: {s.origin_platform}</span>
                                        {s.confidence && (
                                            <span className="ex-chip" style={{ color: "#c084fc", borderColor: "#c084fc" }}>
                                                Match: {s.confidence}
                                            </span>
                                        )}
                                    </div>

                                    <div className="ex-chips">
                                        {s.platforms && s.platforms.map((p) => (
                                            <span
                                                key={p}
                                                className={`ex-chip ${p === s.origin_platform ? "origin" : ""}`}
                                            >
                                                {p}
                                            </span>
                                        ))}
                                    </div>

                                    <div className="ex-story-stats">
                                        {s.posts_count} posts observed {s.views ? `· ${s.views.toLocaleString()} views` : ""}
                                    </div>
                                </div>

                                <div style={{ display: "flex", flexDirection: "column", justifyContent: "center" }}>
                                    <button
                                        type="button"
                                        className="df-preset-btn"
                                        onClick={() => {
                                            const viewType = subType === "events" ? "event" : subType === "links" ? "link" : "story";
                                            const modalTitle = s.snippet
                                                ? `Cross-Platform: ${s.snippet.slice(0, 60)}...`
                                                : `Cross-Platform Spread (${s.origin_platform})`;
                                            onOpenDrilldown(viewType, s.id, modalTitle);
                                        }}
                                    >
                                        Inspect Posts
                                    </button>
                                </div>
                            </div>
                        ))
                    )}
                </div>
            </div>
        </div>
    );
};
