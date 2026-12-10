import { useState, useEffect, useMemo } from "react";
import type { ElementType, FormEvent } from "react";
import {
    Box,
    Typography,
    TextField,
    MenuItem,
    Select,
    InputAdornment,
    IconButton,
    Chip,
    CircularProgress,
    Tooltip,
    Dialog,
    DialogTitle,
    DialogContent,
    DialogActions,
    Button,
    Pagination,
    Autocomplete,
    Checkbox,
    Alert,
} from "@mui/material";
import {
    TrendingUp,
    Whatshot,
    Hub,
    SentimentSatisfiedAlt,
    TrackChanges,
    Search,
    Clear,
    Refresh,
    Person,
    LocationOn,
    Business,
    FlashOn,
    Close,
    ArrowBack,
    Star,
    StarBorder,
    FlagOutlined,
    Shield,
    CheckCircle,
    Delete,
    Add,
    Gavel,
    Radar,
    Security,
    Tune,
    ReportProblem,
    History,
    FactCheck,
    Translate,
} from "@mui/icons-material";
import DateInputDDMMYYYY from "../../components/common/DateInputDDMMYYYY";
import { formatDate, formatDateTime } from "../../utils/dateTime";
import { useAuth } from "../../context/AuthContext";
import {
    getTaxonomy,
    getEntityOverview,
    queryEntities,
    getEntityRiskProfile,
    getWatchlist,
    addToWatchlist,
    removeFromWatchlist,
    submitEntityFeedback,
    getAdminReports,
    reviewAdminReport,
    getRiskFeed,
    challengeEntitySeverity,
    getEntityHistory,
} from "../../services/entityTracking";
import type {
    TrackedEntity,
    CategoryOverview,
    CategoryMeta,
    EntityRiskProfile,
    WatchlistEntity,
    AdminQualityReport,
    RiskFeedItem,
    EntityVerificationHistoryItem,
} from "../../services/entityTracking";
import { getPlatforms } from "../../services/postViewer";
import type { PlatformInfo } from "../../services/postViewer";
import { TrendingTopicsView } from "./components/TrendingTopicsView";
import { ViralPostsView } from "./components/ViralPostsView";
import { CrossPlatformSpreadView } from "./components/CrossPlatformSpreadView";
import { SentimentAudienceView } from "./components/SentimentAudienceView";
import { DrilldownModal } from "./components/DrilldownModal";
import "./ExploreTheme.css";

// ── 5 Analytics Tabs Definition ──────────────────────────────────────────────
interface AnalyticsTab {
    id: string;
    title: string;
    subtitle: string;
    icon: ElementType;
}

const ANALYTICS_TABS: AnalyticsTab[] = [
    {
        id: "trending",
        title: "Trending Topics",
        subtitle: "What's gaining attention?",
        icon: TrendingUp,
    },
    {
        id: "viral",
        title: "Viral Posts",
        subtitle: "Which posts are breaking out?",
        icon: Whatshot,
    },
    {
        id: "spread",
        title: "Cross-Platform Spread",
        subtitle: "Where is the story spreading?",
        icon: Hub,
    },
    {
        id: "sentiment",
        title: "Sentiment & Audience",
        subtitle: "Author tone & audience reactions",
        icon: SentimentSatisfiedAlt,
    },
    {
        id: "entity",
        title: "Entity Tracking",
        subtitle: "Monitor key entities & actors",
        icon: TrackChanges,
    },
];

const CATEGORY_ICONS: Record<string, ElementType> = {
    PERSON: Person,
    LOCATION: LocationOn,
    ORGANIZATION: Business,
    EVENT: FlashOn,
};

const POSTURE_COLORS: Record<string, { bg: string; text: string; border: string }> = {
    CRITICAL: { bg: "rgba(220, 38, 38, 0.2)", text: "#ef4444", border: "rgba(239, 68, 68, 0.5)" },
    HIGH: { bg: "rgba(234, 88, 12, 0.2)", text: "#f97316", border: "rgba(249, 115, 22, 0.5)" },
    MEDIUM: { bg: "rgba(202, 138, 4, 0.2)", text: "#eab308", border: "rgba(234, 179, 8, 0.5)" },
    LOW: { bg: "rgba(22, 163, 74, 0.2)", text: "#22c55e", border: "rgba(34, 197, 94, 0.5)" },
    AWAITING_INGESTION: { bg: "rgba(59, 130, 246, 0.2)", text: "#60a5fa", border: "rgba(96, 165, 250, 0.5)" },
};

const THREAT_HIGHLIGHT_WORDS = [
    "kill", "death", "attack", "bomb", "destroy", "assassinate", "behead", "slaughter",
    "threat", "target", "strike", "blast", "terror", "hostage", "execute", "sabotage",
    "ambush", "warhead", "missile", "drone", "explosive", "weapon", "militant",
    "extremist", "lethal", "revenge", "annihilate", "infiltrate"
];

function renderHighlightedPostText(text: string, entityName: string) {
    if (!text) return null;
    const trimmedEntity = entityName?.trim();
    if (!trimmedEntity) return text;

    const escapedEntity = trimmedEntity.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const escapedThreats = THREAT_HIGHLIGHT_WORDS.join("|");
    const pattern = new RegExp(`(${escapedEntity}|\\b(?:${escapedThreats})\\w*)`, "gi");

    const parts = text.split(pattern);
    return (
        <span>
            {parts.map((part, index) => {
                if (!part) return null;
                if (part.toLowerCase() === trimmedEntity.toLowerCase()) {
                    return (
                        <span
                            key={index}
                            style={{
                                backgroundColor: "rgba(59, 130, 246, 0.3)",
                                color: "#93c5fd",
                                fontWeight: 700,
                                padding: "2px 6px",
                                borderRadius: "4px",
                                border: "1px solid rgba(59, 130, 246, 0.6)",
                            }}
                        >
                            {part}
                        </span>
                    );
                }
                const isThreatWord = THREAT_HIGHLIGHT_WORDS.some((w) => part.toLowerCase().startsWith(w.toLowerCase()));
                if (isThreatWord) {
                    return (
                        <span
                            key={index}
                            style={{
                                backgroundColor: "rgba(239, 68, 68, 0.25)",
                                color: "#fca5a5",
                                fontWeight: 700,
                                padding: "2px 6px",
                                borderRadius: "4px",
                                border: "1px solid rgba(239, 68, 68, 0.6)",
                            }}
                        >
                            {part}
                        </span>
                    );
                }
                return part;
            })}
        </span>
    );
}

export default function SocialAnalyticsPage() {
    const { user } = useAuth();
    const isAdmin = user?.role === "admin";
    const currentUserId = user?.email || (user as any)?.username || "user";

    const [activeTab, setActiveTab] = useState<string>("trending");

    // Drilldown Telemetry Posts Modal State
    const [drilldownModalState, setDrilldownModalState] = useState<{
        open: boolean;
        view: string;
        drillKey: string;
        title: string;
        sentiment?: string;
    }>({
        open: false,
        view: "topics",
        drillKey: "",
        title: "",
        sentiment: undefined,
    });

    const handleOpenDrilldown = (view: string, key: string, title: string, sentiment?: string) => {
        setDrilldownModalState({
            open: true,
            view,
            drillKey: key,
            title,
            sentiment,
        });
    };

    // Sub-view in Entity Tracking: catalog | risk | watchlist | audit
    const [entitySubView, setEntitySubView] = useState<"catalog" | "risk" | "watchlist" | "audit">("catalog");

    // Platforms list for multi-platform filter
    const [platforms, setPlatforms] = useState<PlatformInfo[]>([]);
    const [selectedPlatforms, setSelectedPlatforms] = useState<string[]>([]);

    // Taxonomy from backend
    const [categories, setCategories] = useState<CategoryMeta[]>([]);

    // Filter states
    const today = useMemo(() => new Date().toISOString().split("T")[0], []);
    const defaultSevenDaysAgo = useMemo(() => {
        const d = new Date();
        d.setDate(d.getDate() - 7);
        return d.toISOString().split("T")[0];
    }, []);

    const [fromDate, setFromDate] = useState<string>("");
    const [toDate, setToDate] = useState<string>("");
    const [selectedCategory, setSelectedCategory] = useState<string>("ALL");
    const [selectedSubcategory, setSelectedSubcategory] = useState<string>("ALL_SUBCATEGORIES");
    const [searchQuery, setSearchQuery] = useState<string>("");

    // Entity Overview data (Top 7 per category)
    const [overviewData, setOverviewData] = useState<Record<string, CategoryOverview> | null>(null);
    const [totalUniqueEntities, setTotalUniqueEntities] = useState<number>(0);
    const [totalTrackedMentions, setTotalTrackedMentions] = useState<number>(0);
    const [activePlatformsCount, setActivePlatformsCount] = useState<number | null>(null);
    const [loadingOverview, setLoadingOverview] = useState<boolean>(false);

    // Entity Drilldown / Search data
    const [drilldownItems, setDrilldownItems] = useState<TrackedEntity[]>([]);
    const [drilldownTotal, setDrilldownTotal] = useState<number>(0);
    const [drilldownMentions, setDrilldownMentions] = useState<number>(0);
    const [drilldownPage, setDrilldownPage] = useState<number>(1);
    const [drilldownTotalPages, setDrilldownTotalPages] = useState<number>(1);
    const [loadingDrilldown, setLoadingDrilldown] = useState<boolean>(false);
    const [isDrilldownMode, setIsDrilldownMode] = useState<boolean>(false);

    // Watchlist state (strictly isolated per logged-in user)
    const [watchlist, setWatchlist] = useState<WatchlistEntity[]>([]);
    const [loadingWatchlist, setLoadingWatchlist] = useState<boolean>(false);
    const [watchlistSearch, setWatchlistSearch] = useState<string>("");
    const [watchlistCategoryFilter, setWatchlistCategoryFilter] = useState<string>("ALL");

    // Risk Feed state (Rolling Window Threat Monitoring & Custom Date Range)
    const [riskFeedItems, setRiskFeedItems] = useState<RiskFeedItem[]>([]);
    const [, setRiskFeedTotal] = useState<number>(0);
    const [riskFeedPage, setRiskFeedPage] = useState<number>(1);
    const [riskFeedTotalPages, setRiskFeedTotalPages] = useState<number>(1);
    const [riskCounts, setRiskCounts] = useState<{ critical: number; high: number; medium: number; total_risk: number }>({ critical: 0, high: 0, medium: 0, total_risk: 0 });
    const [loadingRiskFeed, setLoadingRiskFeed] = useState<boolean>(false);
    const [riskPreset, setRiskPreset] = useState<string>("7d");
    const [riskFromDate, setRiskFromDate] = useState<string>(defaultSevenDaysAgo);
    const [riskToDate, setRiskToDate] = useState<string>(today);
    const [riskWindowDays, setRiskWindowDays] = useState<number>(7);
    const [riskSeverityFilter, setRiskSeverityFilter] = useState<string>("ALL_RISK");
    const [riskCategoryFilter, setRiskCategoryFilter] = useState<string>("ALL");
    const [riskSearchQuery, setRiskSearchQuery] = useState<string>("");

    // Severity Challenge Modal states
    const [isChallengeModalOpen, setIsChallengeModalOpen] = useState<boolean>(false);
    const [challengeEntity, setChallengeEntity] = useState<RiskFeedItem | null>(null);
    const [challengeProposedSeverity, setChallengeProposedSeverity] = useState<string>("MEDIUM");
    const [challengeReason, setChallengeReason] = useState<string>("");
    const [isSubmittingChallenge, setIsSubmittingChallenge] = useState<boolean>(false);

    // Entity Verification & Audit History Modal states
    const [historyDialogOpen, setHistoryDialogOpen] = useState<boolean>(false);
    const [selectedHistoryEntity, setSelectedHistoryEntity] = useState<string>("");
    const [historyList, setHistoryList] = useState<EntityVerificationHistoryItem[]>([]);
    const [loadingHistory, setLoadingHistory] = useState<boolean>(false);

    // Admin Reports state
    const [adminReports, setAdminReports] = useState<AdminQualityReport[]>([]);
    const [loadingAdminReports, setLoadingAdminReports] = useState<boolean>(false);
    const [adminReportFilter, setAdminReportFilter] = useState<string>("pending");
    const [reviewNotes, setReviewNotes] = useState<string>("");

    // Entity Dossier / Risk Profile Modal
    const [dossierEntity, setDossierEntity] = useState<{ name: string; category?: string; subcategory?: string } | null>(null);
    const [dossierTranslations, setDossierTranslations] = useState<Record<number, boolean>>({});
    const [riskProfile, setRiskProfile] = useState<EntityRiskProfile | null>(null);
    const [loadingRiskProfile, setLoadingRiskProfile] = useState<boolean>(false);

    // Modals
    const [isAddCustomOpen, setIsAddCustomOpen] = useState<boolean>(false);
    const [newEntityName, setNewEntityName] = useState<string>("");
    const [newEntityCategory, setNewEntityCategory] = useState<string>("PERSON");
    const [newEntitySubcategory, setNewEntitySubcategory] = useState<string>("political_leader");
    const [newEntityNotes, setNewEntityNotes] = useState<string>("");
    const [isSubmittingCustom, setIsSubmittingCustom] = useState<boolean>(false);

    const [isReportModalOpen, setIsReportModalOpen] = useState<boolean>(false);
    const [reportEntity, setReportEntity] = useState<{ name: string; category?: string; subcategory?: string } | null>(null);
    const [feedbackType, setFeedbackType] = useState<string>("incorrect_category");
    const [correctedCategory, setCorrectedCategory] = useState<string>("ORGANIZATION");
    const [correctedSubcategory, setCorrectedSubcategory] = useState<string>("commercial_company");
    const [userComment, setUserComment] = useState<string>("");
    const [isSubmittingReport, setIsSubmittingReport] = useState<boolean>(false);
    const [alertMessage, setAlertMessage] = useState<{ text: string; severity: "success" | "error" | "info" } | null>(null);

    // Watchlist Set for instant O(1) starred state lookup
    const watchedNamesSet = useMemo(() => {
        return new Set(watchlist.map((w) => w.entity_name.toLowerCase().trim()));
    }, [watchlist]);

    // Load platforms, taxonomy, and user watchlist on mount
    useEffect(() => {
        getPlatforms()
            .then((res) => {
                if (res?.platforms) setPlatforms(res.platforms);
            })
            .catch((err) => console.error("Failed to load platforms", err));

        getTaxonomy()
            .then((res) => {
                if (res?.categories) setCategories(res.categories);
            })
            .catch((err) => console.error("Failed to load taxonomy", err));

        if (currentUserId) {
            loadUserWatchlist(currentUserId);
        }
    }, [currentUserId]);

    const loadUserWatchlist = async (uid = currentUserId) => {
        setLoadingWatchlist(true);
        try {
            const data = await getWatchlist(uid);
            setWatchlist(data || []);
        } catch (err) {
            console.error("Failed to load watchlist", err);
        } finally {
            setLoadingWatchlist(false);
        }
    };

    const loadAdminReportsList = async (status = adminReportFilter) => {
        setLoadingAdminReports(true);
        try {
            const data = await getAdminReports(status === "all" ? undefined : status);
            setAdminReports(data || []);
        } catch (err) {
            console.error("Failed to load admin reports", err);
        } finally {
            setLoadingAdminReports(false);
        }
    };

    // Load Risk Feed data for the Risk Profiling tab (supports custom date picker or rolling presets)
    const loadRiskFeedData = async (
        page = 1,
        refresh = false,
        overrideParams?: { from_date?: string; to_date?: string; window_days?: number }
    ) => {
        setLoadingRiskFeed(true);
        try {
            const fDate = overrideParams?.from_date !== undefined ? overrideParams.from_date : riskFromDate;
            const tDate = overrideParams?.to_date !== undefined ? overrideParams.to_date : riskToDate;
            const wDays = overrideParams?.window_days !== undefined ? overrideParams.window_days : riskWindowDays;

            const res = await getRiskFeed({
                category: riskCategoryFilter === "ALL" ? undefined : riskCategoryFilter,
                severity: riskSeverityFilter,
                search: riskSearchQuery.trim() || undefined,
                window_days: wDays,
                from_date: fDate || undefined,
                to_date: tDate || undefined,
                page,
                page_size: 20,
                refresh,
            });
            setRiskFeedItems(res.items || []);
            setRiskFeedTotal(res.total || 0);
            setRiskFeedPage(res.page || 1);
            setRiskFeedTotalPages(res.total_pages || 1);
            if (res.counts) setRiskCounts(res.counts);
            if (res.window_days) setRiskWindowDays(res.window_days);
        } catch (err) {
            console.error("Failed to load risk feed", err);
        } finally {
            setLoadingRiskFeed(false);
        }
    };

    const handleRiskPresetChange = (preset: string) => {
        setRiskPreset(preset);
        const todayStr = new Date().toISOString().split("T")[0];
        let days = 7;
        if (preset === "14d") days = 14;
        else if (preset === "30d") days = 30;
        else if (preset === "7d") days = 7;

        if (preset !== "custom") {
            const d = new Date();
            d.setDate(d.getDate() - days);
            const fromStr = d.toISOString().split("T")[0];
            setRiskFromDate(fromStr);
            setRiskToDate(todayStr);
            setRiskWindowDays(days);
            loadRiskFeedData(1, false, { from_date: fromStr, to_date: todayStr, window_days: days });
        }
    };

    const handleApplyCustomRiskDates = () => {
        if (!riskFromDate || !riskToDate) return;
        const d1 = new Date(riskFromDate);
        const d2 = new Date(riskToDate);
        const diffTime = Math.abs(d2.getTime() - d1.getTime());
        const diffDays = Math.max(1, Math.ceil(diffTime / (1000 * 60 * 60 * 24)));
        setRiskWindowDays(diffDays);
        setRiskPreset("custom");
        loadRiskFeedData(1, false, { from_date: riskFromDate, to_date: riskToDate, window_days: diffDays });
    };

    const handleResetRiskDates = () => {
        const todayStr = new Date().toISOString().split("T")[0];
        const d = new Date();
        d.setDate(d.getDate() - 7);
        const fromStr = d.toISOString().split("T")[0];
        setRiskPreset("7d");
        setRiskFromDate(fromStr);
        setRiskToDate(todayStr);
        setRiskWindowDays(7);
        loadRiskFeedData(1, false, { from_date: fromStr, to_date: todayStr, window_days: 7 });
    };

    // Open Entity Verification History Dialog
    const handleOpenHistory = async (entityName: string) => {
        setSelectedHistoryEntity(entityName);
        setHistoryDialogOpen(true);
        setLoadingHistory(true);
        try {
            const res = await getEntityHistory(entityName);
            setHistoryList(res?.history || []);
        } catch (err) {
            console.error("Failed to load entity history", err);
            setHistoryList([]);
        } finally {
            setLoadingHistory(false);
        }
    };

    // Load Overview Top 7
    const loadOverview = async (refresh = false) => {
        setLoadingOverview(true);
        try {
            const data = await getEntityOverview({
                from_date: fromDate || undefined,
                to_date: toDate || undefined,
                platforms: selectedPlatforms.length > 0 ? selectedPlatforms : undefined,
                limit: 7,
                refresh,
            });
            if (data?.categories) {
                setOverviewData(data.categories);
                setTotalUniqueEntities(data.total_unique_entities || 0);
                setTotalTrackedMentions(data.total_tracked_mentions || 0);
                setActivePlatformsCount(
                    typeof data.active_platforms === "number"
                        ? data.active_platforms
                        : (selectedPlatforms.length > 0 ? selectedPlatforms.length : platforms.length)
                );
            }
        } catch (err) {
            console.error("Failed to load entity overview", err);
        } finally {
            setLoadingOverview(false);
        }
    };

    // Load Search / Drilldown paginated results
    const loadDrilldown = async (page = 1) => {
        setLoadingDrilldown(true);
        try {
            const res = await queryEntities({
                category: selectedCategory === "ALL" ? undefined : selectedCategory,
                subcategory: selectedSubcategory === "ALL_SUBCATEGORIES" ? undefined : selectedSubcategory,
                search: searchQuery.trim(),
                from_date: fromDate || undefined,
                to_date: toDate || undefined,
                platforms: selectedPlatforms.length > 0 ? selectedPlatforms : undefined,
                page,
                page_size: 25,
            });
            setDrilldownItems(res.items || []);
            setDrilldownTotal(res.total || 0);
            setDrilldownMentions(res.total_mentions || 0);
            setTotalUniqueEntities(res.total || 0);
            setTotalTrackedMentions(res.total_mentions || 0);
            setActivePlatformsCount(
                typeof res.active_platforms === "number"
                    ? res.active_platforms
                    : (selectedPlatforms.length > 0 ? selectedPlatforms.length : platforms.length)
            );
            setDrilldownPage(res.page || 1);
            setDrilldownTotalPages(res.total_pages || 1);
        } catch (err) {
            console.error("Failed to query entities", err);
        } finally {
            setLoadingDrilldown(false);
        }
    };

    // Filter effect for Catalog
    useEffect(() => {
        if (activeTab === "entity" && entitySubView === "catalog") {
            const hasSubcat = selectedSubcategory !== "" && selectedSubcategory !== "ALL_SUBCATEGORIES";
            if (isDrilldownMode || searchQuery.trim() !== "" || hasSubcat) {
                setIsDrilldownMode(true);
                loadDrilldown(1);
            } else {
                loadOverview();
            }
        }
    }, [activeTab, entitySubView, fromDate, toDate, selectedPlatforms, selectedCategory, selectedSubcategory]);

    // Sub-view tab switcher effect
    useEffect(() => {
        if (entitySubView === "audit") {
            loadAdminReportsList(adminReportFilter);
        } else if (entitySubView === "watchlist") {
            loadUserWatchlist(currentUserId);
        } else if (entitySubView === "risk") {
            loadRiskFeedData(1);
        }
    }, [entitySubView, adminReportFilter, riskWindowDays, riskSeverityFilter, riskCategoryFilter, currentUserId]);

    // Quick Watchlist Toggle (isolated per user)
    const handleToggleWatchlist = async (entityName: string, category?: string, subcategory?: string) => {
        const isWatched = watchedNamesSet.has(entityName.toLowerCase().trim());
        try {
            if (isWatched) {
                await removeFromWatchlist(entityName, currentUserId);
                setWatchlist((prev) => prev.filter((w) => w.entity_name.toLowerCase().trim() !== entityName.toLowerCase().trim()));
                setAlertMessage({ text: `Removed '${entityName}' from your watchlist.`, severity: "success" });
            } else {
                await addToWatchlist({
                    entity_name: entityName,
                    category: category || "PERSON",
                    subcategory: subcategory || "General",
                    notes: "Saved from Intelligence Workspace",
                    is_custom: false,
                    user_id: currentUserId,
                });
                await loadUserWatchlist(currentUserId);
                setAlertMessage({ text: `Added '${entityName}' to your personal watchlist!`, severity: "success" });
            }
        } catch (err) {
            console.error("Failed to toggle watchlist", err);
            setAlertMessage({ text: "Failed to update watchlist.", severity: "error" });
        }
    };

    // Open Comprehensive Intelligence & Risk Dossier
    const handleOpenDossier = async (entityName: string, category?: string, subcategory?: string) => {
        setDossierEntity({ name: entityName, category, subcategory });
        setRiskProfile(null);
        setLoadingRiskProfile(true);
        try {
            const res = await getEntityRiskProfile(entityName, category, subcategory);
            setRiskProfile(res);
        } catch (err) {
            console.error("Failed to load entity risk profile", err);
        } finally {
            setLoadingRiskProfile(false);
        }
    };

    // Open Severity Challenge Modal
    const handleOpenChallenge = (item: RiskFeedItem) => {
        if (item.is_verified && !isAdmin) {
            setAlertMessage({
                text: `Threat posture for '${item.entity_name}' has already been verified and locked by Administrator @${item.verified_by || 'admin'}. Modifications are locked.`,
                severity: "info",
            });
            return;
        }
        setChallengeEntity(item);
        const defaultProposed = item.severity === "CRITICAL" ? "HIGH" : (item.severity === "HIGH" ? "MEDIUM" : "LOW");
        setChallengeProposedSeverity(defaultProposed);
        setChallengeReason("");
        setIsChallengeModalOpen(true);
    };

    // Submit Severity Challenge
    const handleSubmitSeverityChallenge = async (applyImmediately = false) => {
        if (!challengeEntity) return;
        setIsSubmittingChallenge(true);
        try {
            const res = await challengeEntitySeverity({
                entity_name: challengeEntity.entity_name,
                category: challengeEntity.category,
                proposed_severity: challengeProposedSeverity,
                reason: challengeReason,
                user_id: currentUserId,
                apply_immediately: applyImmediately && isAdmin,
            });

            if (res?.status === "already_verified") {
                setIsChallengeModalOpen(false);
                setAlertMessage({ text: res.message, severity: "info" });
                return;
            }

            setIsChallengeModalOpen(false);
            setAlertMessage({
                text: applyImmediately && isAdmin
                    ? `Severity for '${challengeEntity.entity_name}' manually adjusted to ${challengeProposedSeverity} and logged for training.`
                    : `Severity challenge for '${challengeEntity.entity_name}' submitted for administrative review.`,
                severity: "success",
            });
            loadRiskFeedData(riskFeedPage, true);
            loadAdminReportsList(adminReportFilter);
        } catch (err) {
            console.error("Failed to submit severity challenge", err);
            setAlertMessage({ text: "Failed to submit severity challenge.", severity: "error" });
        } finally {
            setIsSubmittingChallenge(false);
        }
    };

    // Open Flag/Report Dialog
    const handleOpenReport = (
        entityName: string,
        category?: string,
        subcategory?: string,
        is_verified?: boolean,
        verified_by?: string,
        verified_at?: string
    ) => {
        if (is_verified) {
            setAlertMessage({
                text: `Entity '${entityName}' has already been verified and approved by Administrator @${verified_by || 'admin'}${verified_at ? ' on ' + formatDate(verified_at, 'utc') : ''}. Modification reports are locked.`,
                severity: "info",
            });
            return;
        }
        setReportEntity({ name: entityName, category, subcategory });
        setFeedbackType("incorrect_category");
        const defaultCat = category === "ORGANIZATION" ? "PERSON" : "ORGANIZATION";
        setCorrectedCategory(defaultCat);
        const subcats = categories.find((c) => c.key === defaultCat)?.subcategories || [];
        setCorrectedSubcategory(subcats.length > 0 ? subcats[0].key : "");
        setUserComment("");
        setIsReportModalOpen(true);
    };

    // Submit Inaccurate Entity Report or Immediate Reclassification
    const handleSubmitFeedbackReport = async (applyImmediately: boolean = false) => {
        if (!reportEntity) return;
        setIsSubmittingReport(true);
        try {
            const isCatChange = feedbackType === "incorrect_category";
            const res = await submitEntityFeedback({
                entity_name: reportEntity.name,
                feedback_type: feedbackType,
                user_comment: userComment,
                category: reportEntity.category,
                subcategory: reportEntity.subcategory,
                reported_by: currentUserId,
                corrected_category: isCatChange ? correctedCategory : undefined,
                corrected_subcategory: isCatChange ? correctedSubcategory : undefined,
                apply_immediately: applyImmediately && isCatChange && isAdmin,
            });

            if (res?.status === "already_verified") {
                setIsReportModalOpen(false);
                setAlertMessage({ text: res.message, severity: "info" });
                return;
            }

            setIsReportModalOpen(false);
            if (applyImmediately && isCatChange && isAdmin) {
                setAlertMessage({
                    text: `Entity '${reportEntity.name}' moved to ${correctedCategory} / ${correctedSubcategory}. Catalog updated and logged for training.`,
                    severity: "success",
                });
                loadOverview(true);
                if (isDrilldownMode || selectedCategory !== "ALL" || searchQuery.trim()) {
                    loadDrilldown(drilldownPage);
                }
            } else {
                setAlertMessage({
                    text: `Report recorded for '${reportEntity.name}'. Logged for Admin review & model training.`,
                    severity: "success",
                });
            }

            loadAdminReportsList(adminReportFilter);
        } catch (err) {
            console.error("Failed to submit feedback", err);
            setAlertMessage({ text: "Failed to submit feedback report.", severity: "error" });
        } finally {
            setIsSubmittingReport(false);
        }
    };

    // Admin Action on Flagged Entity Report
    const handleAdminAction = async (
        reportId: number,
        action: "approve_removal" | "correct" | "reject" | "approve_override",
        targetCat?: string,
        targetSubcat?: string
    ) => {
        try {
            await reviewAdminReport({
                report_id: reportId,
                action,
                admin_notes: reviewNotes || undefined,
                corrected_category: targetCat,
                corrected_subcategory: targetSubcat,
                reviewed_by: currentUserId,
            });
            setAlertMessage({
                text: action === "approve_removal"
                    ? "Entity removed from catalog and logged into audit dataset for future model fine-tuning."
                    : (action === "correct"
                        ? "Entity reclassified to target category and logged for model training."
                        : (action === "approve_override"
                            ? "Severity override approved and updated across risk profiling."
                            : "Report dismissed.")),
                severity: "success",
            });
            setReviewNotes("");
            loadAdminReportsList(adminReportFilter);
            loadOverview(true);
            loadUserWatchlist(currentUserId);
            loadRiskFeedData(riskFeedPage, true);
            if (isDrilldownMode || selectedCategory !== "ALL" || searchQuery.trim()) {
                loadDrilldown(drilldownPage);
            }
        } catch (err) {
            console.error("Admin action failed", err);
            setAlertMessage({ text: "Failed to execute administrative action.", severity: "error" });
        }
    };

    // Add Custom Entity to Watchlist
    const handleAddCustomEntity = async () => {
        if (!newEntityName.trim()) return;
        setIsSubmittingCustom(true);
        try {
            await addToWatchlist({
                entity_name: newEntityName.trim(),
                category: newEntityCategory,
                subcategory: newEntitySubcategory,
                notes: newEntityNotes.trim() || "Custom tracked entity",
                is_custom: true,
                user_id: currentUserId,
            });
            setIsAddCustomOpen(false);
            setNewEntityName("");
            setNewEntityNotes("");
            await loadUserWatchlist(currentUserId);
            setAlertMessage({ text: `Entity '${newEntityName.trim()}' added! Active listener engaged.`, severity: "success" });
        } catch (err) {
            console.error("Failed to add custom entity", err);
            setAlertMessage({ text: "Failed to add custom entity to watchlist.", severity: "error" });
        } finally {
            setIsSubmittingCustom(false);
        }
    };

    // Search Trigger
    const handleSearchSubmit = (e?: FormEvent) => {
        if (e) e.preventDefault();
        setIsDrilldownMode(true);
        loadDrilldown(1);
    };

    // Reset Filters
    const handleResetFilters = () => {
        setFromDate("");
        setToDate("");
        setSelectedPlatforms([]);
        setSelectedCategory("ALL");
        setSelectedSubcategory("ALL_SUBCATEGORIES");
        setSearchQuery("");
        setIsDrilldownMode(false);
        setTimeout(() => loadOverview(true), 50);
    };

    // Available subcategories based on selected category
    const availableSubcategories = useMemo(() => {
        if (selectedCategory === "ALL") {
            return categories.flatMap((c) => c.subcategories);
        }
        const found = categories.find((c) => c.key === selectedCategory);
        return found ? found.subcategories : [];
    }, [categories, selectedCategory]);

    // Filtered Watchlist items
    const filteredWatchlist = useMemo(() => {
        return watchlist.filter((item) => {
            const matchesCat = watchlistCategoryFilter === "ALL" || item.category === watchlistCategoryFilter;
            const matchesSearch = !watchlistSearch.trim() || item.entity_name.toLowerCase().includes(watchlistSearch.toLowerCase().trim());
            return matchesCat && matchesSearch;
        });
    }, [watchlist, watchlistCategoryFilter, watchlistSearch]);

    return (
        <Box sx={{ p: { xs: 1.5, sm: 2, lg: 3 }, width: "100%", minHeight: "100%", maxWidth: "100%", bgcolor: "#0A1128" }}>
            {/* Alert Notification Toast */}
            {alertMessage && (
                <Alert
                    severity={alertMessage.severity}
                    onClose={() => setAlertMessage(null)}
                    sx={{ mb: 2.5, bgcolor: alertMessage.severity === "success" ? "rgba(22, 163, 74, 0.2)" : "rgba(220, 38, 38, 0.2)", color: "#ffffff", border: "1px solid rgba(59, 130, 246, 0.3)" }}
                >
                    {alertMessage.text}
                </Alert>
            )}

            {/* Social Signal Monitor Header & Tiles matching Image 1 */}
            <div className="ex-card" style={{ marginBottom: "1.25rem" }}>
                <div className="ex-card-t" style={{ marginBottom: "0.85rem", fontSize: "1.1rem" }}>
                    Social Signal Monitor
                </div>
                <div className="ex-tiles">
                    {ANALYTICS_TABS.map((tab) => {
                        const IconComponent = tab.icon;
                        const isActive = activeTab === tab.id;
                        return (
                            <button
                                key={tab.id}
                                type="button"
                                className={`ex-tile ${isActive ? "active" : ""}`}
                                onClick={() => setActiveTab(tab.id)}
                            >
                                <IconComponent sx={{ fontSize: 24, mb: 0.5, color: isActive ? "#60a5fa" : "#64748b" }} />
                                <div className="ex-tile-t">{tab.title}</div>
                                <div className="ex-tile-s">{tab.subtitle}</div>
                            </button>
                        );
                    })}
                </div>
            </div>

            {/* TAB CONTENTS */}
            {activeTab === "trending" && (
                <TrendingTopicsView
                    platforms={platforms}
                    onOpenDrilldown={handleOpenDrilldown}
                />
            )}

            {activeTab === "viral" && (
                <ViralPostsView
                    platforms={platforms}
                    onOpenDrilldown={handleOpenDrilldown}
                />
            )}

            {activeTab === "spread" && (
                <CrossPlatformSpreadView
                    platforms={platforms}
                    onOpenDrilldown={handleOpenDrilldown}
                />
            )}

            {activeTab === "sentiment" && (
                <SentimentAudienceView
                    platforms={platforms}
                    onOpenDrilldown={handleOpenDrilldown}
                />
            )}

            {activeTab === "entity" && (
                /* ENTITY TRACKING WORKSPACE */
                <Box sx={{ display: "flex", flexDirection: "column", gap: 2.5 }}>
                    {/* Sub-Navigation Switcher (Catalog vs Watchlist vs Admin Audit) */}
                    <Box
                        sx={{
                            display: "flex",
                            alignItems: "center",
                            justifyContent: "space-between",
                            flexWrap: "wrap",
                            gap: 1.5,
                            p: 1.25,
                            borderRadius: 2,
                            bgcolor: "rgba(15, 26, 46, 0.95)",
                            border: "1px solid rgba(59, 130, 246, 0.25)",
                        }}
                    >
                        <Box sx={{ display: "flex", alignItems: "center", gap: 1, flexWrap: "wrap" }}>
                            <Button
                                size="small"
                                onClick={() => setEntitySubView("catalog")}
                                startIcon={<Hub sx={{ fontSize: 16 }} />}
                                sx={{
                                    textTransform: "none",
                                    fontWeight: entitySubView === "catalog" ? 700 : 500,
                                    bgcolor: entitySubView === "catalog" ? "#2563eb" : "transparent",
                                    color: entitySubView === "catalog" ? "#ffffff" : "#94a3b8",
                                    borderRadius: 1.5,
                                    px: 2,
                                    "&:hover": { bgcolor: entitySubView === "catalog" ? "#1d4ed8" : "rgba(59, 130, 246, 0.15)", color: "#ffffff" },
                                }}
                            >
                                Global Intelligence Catalog
                            </Button>

                            <Button
                                size="small"
                                onClick={() => setEntitySubView("risk")}
                                startIcon={<Shield sx={{ fontSize: 16 }} />}
                                sx={{
                                    textTransform: "none",
                                    fontWeight: entitySubView === "risk" ? 700 : 500,
                                    bgcolor: entitySubView === "risk" ? "#2563eb" : "transparent",
                                    color: entitySubView === "risk" ? "#ffffff" : "#94a3b8",
                                    borderRadius: 1.5,
                                    px: 2,
                                    "&:hover": { bgcolor: entitySubView === "risk" ? "#1d4ed8" : "rgba(59, 130, 246, 0.15)", color: "#ffffff" },
                                }}
                            >
                                Threat Risk Profiling
                            </Button>

                            <Button
                                size="small"
                                onClick={() => setEntitySubView("watchlist")}
                                startIcon={<Star sx={{ fontSize: 16, color: entitySubView === "watchlist" ? "#fbbf24" : "inherit" }} />}
                                sx={{
                                    textTransform: "none",
                                    fontWeight: entitySubView === "watchlist" ? 700 : 500,
                                    bgcolor: entitySubView === "watchlist" ? "#2563eb" : "transparent",
                                    color: entitySubView === "watchlist" ? "#ffffff" : "#94a3b8",
                                    borderRadius: 1.5,
                                    px: 2,
                                    "&:hover": { bgcolor: entitySubView === "watchlist" ? "#1d4ed8" : "rgba(59, 130, 246, 0.15)", color: "#ffffff" },
                                }}
                            >
                                My Watchlist ({watchlist.length})
                            </Button>

                            <Button
                                size="small"
                                onClick={() => setEntitySubView("audit")}
                                startIcon={isAdmin ? <Gavel sx={{ fontSize: 16 }} /> : <FactCheck sx={{ fontSize: 16 }} />}
                                sx={{
                                    textTransform: "none",
                                    fontWeight: entitySubView === "audit" ? 700 : 500,
                                    bgcolor: entitySubView === "audit" ? "#2563eb" : "transparent",
                                    color: entitySubView === "audit" ? "#ffffff" : "#94a3b8",
                                    borderRadius: 1.5,
                                    px: 2,
                                    "&:hover": { bgcolor: entitySubView === "audit" ? "#1d4ed8" : "rgba(59, 130, 246, 0.15)", color: "#ffffff" },
                                }}
                            >
                                {isAdmin ? "Data Quality & Admin Audit" : "My Quality Submissions"}
                            </Button>
                        </Box>

                        {entitySubView === "watchlist" && (
                            <Button
                                size="small"
                                variant="contained"
                                onClick={() => setIsAddCustomOpen(true)}
                                startIcon={<Add sx={{ fontSize: 16 }} />}
                                sx={{
                                    bgcolor: "#3b82f6",
                                    color: "#ffffff",
                                    textTransform: "none",
                                    fontSize: "0.82rem",
                                    fontWeight: 600,
                                    borderRadius: 1.5,
                                    px: 2,
                                    "&:hover": { bgcolor: "#2563eb" },
                                }}
                            >
                                Add Target Entity
                            </Button>
                        )}
                    </Box>

                    {/* ══════════════════════════════════════════════════════════════
                        SUB-VIEW 1: GLOBAL CATALOG
                    ══════════════════════════════════════════════════════════════ */}
                    {entitySubView === "catalog" && (
                        <>
                            {/* Filter Bar */}
                            <Box
                                sx={{
                                    p: 2.5,
                                    borderRadius: 2,
                                    bgcolor: "rgba(15, 26, 46, 0.9)",
                                    border: "1px solid rgba(59, 130, 246, 0.25)",
                                    display: "flex",
                                    flexDirection: "column",
                                    gap: 2,
                                }}
                            >
                                <Box sx={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 2 }}>
                                    {/* Date From */}
                                    <Box sx={{ display: "flex", flexDirection: "column", gap: 0.5 }}>
                                        <Typography sx={{ fontSize: "0.72rem", color: "#94a3b8", fontWeight: 600 }}>
                                            FROM DATE
                                        </Typography>
                                        <DateInputDDMMYYYY
                                            variant="mui"
                                            value={fromDate}
                                            max={today}
                                            onChange={(val) => setFromDate(val)}
                                            sx={{
                                                width: 155,
                                                bgcolor: "rgba(10, 17, 40, 0.9)",
                                                borderRadius: "6px",
                                                "& .MuiOutlinedInput-root": {
                                                    color: "#ffffff",
                                                    fontSize: "0.85rem",
                                                    "& fieldset": { borderColor: "rgba(59, 130, 246, 0.3)" },
                                                },
                                            }}
                                        />
                                    </Box>

                                    {/* Date To */}
                                    <Box sx={{ display: "flex", flexDirection: "column", gap: 0.5 }}>
                                        <Typography sx={{ fontSize: "0.72rem", color: "#94a3b8", fontWeight: 600 }}>
                                            TO DATE (MAX: TODAY)
                                        </Typography>
                                        <DateInputDDMMYYYY
                                            variant="mui"
                                            value={toDate}
                                            max={today}
                                            min={fromDate || undefined}
                                            onChange={(val) => setToDate(val)}
                                            sx={{
                                                width: 155,
                                                bgcolor: "rgba(10, 17, 40, 0.9)",
                                                borderRadius: "6px",
                                                "& .MuiOutlinedInput-root": {
                                                    color: "#ffffff",
                                                    fontSize: "0.85rem",
                                                    "& fieldset": { borderColor: "rgba(59, 130, 246, 0.3)" },
                                                },
                                            }}
                                        />
                                    </Box>

                                    {/* Multi-Platform Select */}
                                    <Box sx={{ display: "flex", flexDirection: "column", gap: 0.5, minWidth: 220 }}>
                                        <Typography sx={{ fontSize: "0.72rem", color: "#94a3b8", fontWeight: 600 }}>
                                            {`PLATFORMS (ALL ${platforms.length})`}
                                        </Typography>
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
                                                <li {...props} key={option.table} style={{ backgroundColor: "#0A1128", color: "#ffffff", fontSize: "0.82rem" }}>
                                                    <Checkbox size="small" checked={selected} sx={{ mr: 1, color: "#3b82f6", "&.Mui-checked": { color: "#60a5fa" } }} />
                                                    <Box sx={{ display: "flex", alignItems: "center", justifyContent: "space-between", width: "100%" }}>
                                                        <Typography sx={{ fontSize: "0.82rem" }}>
                                                            {option.icon} {option.label}
                                                        </Typography>
                                                        <Typography sx={{ fontSize: "0.7rem", color: "#94a3b8" }}>
                                                            {option.count > 1000 ? `${(option.count / 1000).toFixed(1)}k` : option.count}
                                                        </Typography>
                                                    </Box>
                                                </li>
                                            )}
                                            renderInput={(params) => (
                                                <TextField
                                                    {...params}
                                                    placeholder={selectedPlatforms.length === 0 ? "All Platforms Monitored" : "Selected..."}
                                                    sx={{
                                                        bgcolor: "rgba(10, 17, 40, 0.9)",
                                                        borderRadius: "6px",
                                                        "& .MuiOutlinedInput-root": {
                                                            color: "#ffffff",
                                                            border: "1px solid rgba(59, 130, 246, 0.3)",
                                                            "& fieldset": { border: "none" },
                                                        },
                                                        "& input": { fontSize: "0.82rem", py: "4px" },
                                                    }}
                                                />
                                            )}
                                        />
                                    </Box>

                                    {/* Category Filter */}
                                    <Box sx={{ display: "flex", flexDirection: "column", gap: 0.5, minWidth: 170 }}>
                                        <Typography sx={{ fontSize: "0.72rem", color: "#94a3b8", fontWeight: 600 }}>
                                            CATEGORY
                                        </Typography>
                                        <Select
                                            size="small"
                                            value={selectedCategory}
                                            onChange={(e) => {
                                                setSelectedCategory(e.target.value);
                                                setSelectedSubcategory("ALL_SUBCATEGORIES");
                                            }}
                                            sx={{
                                                bgcolor: "rgba(10, 17, 40, 0.9)",
                                                color: "#ffffff",
                                                fontSize: "0.85rem",
                                                borderRadius: "6px",
                                                "& .MuiOutlinedInput-notchedOutline": { borderColor: "rgba(59, 130, 246, 0.3)" },
                                                "&:hover .MuiOutlinedInput-notchedOutline": { borderColor: "#3b82f6" },
                                                "& .MuiSvgIcon-root": { color: "#60a5fa" },
                                            }}
                                        >
                                            <MenuItem value="ALL">All Categories</MenuItem>
                                            {categories.map((c) => (
                                                <MenuItem key={c.key} value={c.key}>
                                                    {c.icon} {c.label}
                                                </MenuItem>
                                            ))}
                                        </Select>
                                    </Box>

                                    {/* Subcategory Filter */}
                                    <Box sx={{ display: "flex", flexDirection: "column", gap: 0.5, minWidth: 200, flex: 1 }}>
                                        <Typography sx={{ fontSize: "0.72rem", color: "#94a3b8", fontWeight: 600 }}>
                                            SUBCATEGORY FILTER
                                        </Typography>
                                        <Select
                                            size="small"
                                            value={selectedSubcategory}
                                            onChange={(e) => setSelectedSubcategory(e.target.value)}
                                            sx={{
                                                bgcolor: "rgba(10, 17, 40, 0.9)",
                                                color: "#ffffff",
                                                fontSize: "0.85rem",
                                                borderRadius: "6px",
                                                "& .MuiOutlinedInput-notchedOutline": { borderColor: "rgba(59, 130, 246, 0.3)" },
                                                "&:hover .MuiOutlinedInput-notchedOutline": { borderColor: "#3b82f6" },
                                                "& .MuiSvgIcon-root": { color: "#60a5fa" },
                                            }}
                                        >
                                            <MenuItem value="ALL_SUBCATEGORIES">All Subcategories</MenuItem>
                                            {availableSubcategories.map((s) => (
                                                <MenuItem key={s.key} value={s.key}>
                                                    {s.label}
                                                </MenuItem>
                                            ))}
                                        </Select>
                                    </Box>

                                    {/* Search Input */}
                                    <Box sx={{ display: "flex", flexDirection: "column", gap: 0.5, minWidth: 260, flex: 1 }}>
                                        <Typography sx={{ fontSize: "0.72rem", color: "#94a3b8", fontWeight: 600 }}>
                                            SEARCH ENTITY (1 OR MORE: SPACE, COMMA, &amp;, AND)
                                        </Typography>
                                        <form onSubmit={handleSearchSubmit}>
                                            <TextField
                                                size="small"
                                                fullWidth
                                                placeholder="e.g. Trump, Modi / Trump & China / Trump NATO..."
                                                value={searchQuery}
                                                onChange={(e) => setSearchQuery(e.target.value)}
                                                slotProps={{
                                                    input: {
                                                        startAdornment: (
                                                            <InputAdornment position="start">
                                                                <Search sx={{ color: "#60a5fa", fontSize: 18 }} />
                                                            </InputAdornment>
                                                        ),
                                                        endAdornment: searchQuery ? (
                                                            <InputAdornment position="end">
                                                                <IconButton size="small" onClick={() => setSearchQuery("")} sx={{ color: "#94a3b8" }}>
                                                                    <Clear sx={{ fontSize: 16 }} />
                                                                </IconButton>
                                                            </InputAdornment>
                                                        ) : null,
                                                    },
                                                }}
                                                sx={{
                                                    bgcolor: "rgba(10, 17, 40, 0.9)",
                                                    borderRadius: "6px",
                                                    "& .MuiOutlinedInput-root": {
                                                        color: "#ffffff",
                                                        fontSize: "0.85rem",
                                                        "& fieldset": { borderColor: "rgba(59, 130, 246, 0.3)" },
                                                        "&:hover fieldset": { borderColor: "#3b82f6" },
                                                    },
                                                }}
                                            />
                                        </form>
                                    </Box>
                                </Box>

                                {/* Action Buttons */}
                                <Box sx={{ display: "flex", alignItems: "center", gap: 1.5, pt: 0.5 }}>
                                    <Button
                                        variant="contained"
                                        size="small"
                                        onClick={() => handleSearchSubmit()}
                                        sx={{
                                            bgcolor: "#3b82f6",
                                            color: "#ffffff",
                                            fontWeight: 600,
                                            textTransform: "none",
                                            fontSize: "0.82rem",
                                            borderRadius: "6px",
                                            px: 2.5,
                                            "&:hover": { bgcolor: "#2563eb" },
                                        }}
                                    >
                                        Apply
                                    </Button>

                                    <Button
                                        variant="outlined"
                                        size="small"
                                        onClick={handleResetFilters}
                                        sx={{
                                            color: "#94a3b8",
                                            borderColor: "rgba(59, 130, 246, 0.3)",
                                            textTransform: "none",
                                            fontSize: "0.82rem",
                                            borderRadius: "6px",
                                            "&:hover": { borderColor: "#3b82f6", color: "#ffffff", bgcolor: "rgba(59, 130, 246, 0.1)" },
                                        }}
                                    >
                                        Reset
                                    </Button>

                                    <IconButton
                                        size="small"
                                        onClick={() => loadOverview(true)}
                                        sx={{
                                            border: "1px solid rgba(59, 130, 246, 0.3)",
                                            borderRadius: "6px",
                                            color: "#60a5fa",
                                            p: "6px",
                                        }}
                                    >
                                        <Refresh sx={{ fontSize: 18 }} />
                                    </IconButton>
                                </Box>
                            </Box>

                            {/* Summary KPI Cards */}
                            <Box
                                sx={{
                                    display: "grid",
                                    gridTemplateColumns: { xs: "1fr 1fr", md: "repeat(4, 1fr)" },
                                    gap: 1.5,
                                }}
                            >
                                <Box sx={{ p: 2, borderRadius: 2, bgcolor: "rgba(15, 26, 46, 0.8)", border: "1px solid rgba(59, 130, 246, 0.15)" }}>
                                    <Typography sx={{ fontSize: "0.72rem", color: "#94a3b8", fontWeight: 600 }}>
                                        TRACKED UNIQUE ENTITIES
                                    </Typography>
                                    <Typography variant="h5" sx={{ fontWeight: 700, color: "#ffffff", mt: 0.5 }}>
                                        {totalUniqueEntities.toLocaleString()}
                                    </Typography>
                                </Box>

                                <Box sx={{ p: 2, borderRadius: 2, bgcolor: "rgba(15, 26, 46, 0.8)", border: "1px solid rgba(59, 130, 246, 0.15)" }}>
                                    <Typography sx={{ fontSize: "0.72rem", color: "#94a3b8", fontWeight: 600 }}>
                                        MONITORED MENTIONS
                                    </Typography>
                                    <Typography variant="h5" sx={{ fontWeight: 700, color: "#60a5fa", mt: 0.5 }}>
                                        {totalTrackedMentions.toLocaleString()}
                                    </Typography>
                                </Box>

                                <Box sx={{ p: 2, borderRadius: 2, bgcolor: "rgba(15, 26, 46, 0.8)", border: "1px solid rgba(59, 130, 246, 0.15)" }}>
                                    <Typography sx={{ fontSize: "0.72rem", color: "#94a3b8", fontWeight: 600 }}>
                                        CONFIDENCE FLOOR
                                    </Typography>
                                    <Typography variant="h6" sx={{ fontWeight: 700, color: "#4ade80", mt: 0.5 }}>
                                        ≥ 40% (Score ≥ 0.40)
                                    </Typography>
                                </Box>

                                <Box sx={{ p: 2, borderRadius: 2, bgcolor: "rgba(15, 26, 46, 0.8)", border: "1px solid rgba(59, 130, 246, 0.15)" }}>
                                    <Typography sx={{ fontSize: "0.72rem", color: "#94a3b8", fontWeight: 600 }}>
                                        ACTIVE PLATFORMS
                                    </Typography>
                                    <Typography variant="h6" sx={{ fontWeight: 700, color: "#ffffff", mt: 0.5 }}>
                                        {`${activePlatformsCount !== null ? activePlatformsCount : (selectedPlatforms.length > 0 ? selectedPlatforms.length : platforms.length)} Monitored Streams`}
                                    </Typography>
                                </Box>
                            </Box>

                            {/* Main Content Area: Overview (Top 7) vs Drilldown Mode */}
                            {!isDrilldownMode ? (
                                /* Overview Mode: 4 Category Columns */
                                <Box
                                    sx={{
                                        display: "grid",
                                        gridTemplateColumns: { xs: "1fr", md: "repeat(2, 1fr)", lg: "repeat(4, 1fr)" },
                                        gap: 2,
                                    }}
                                >
                                    {["PERSON", "LOCATION", "ORGANIZATION", "EVENT"].map((catKey) => {
                                        const catData = overviewData?.[catKey];
                                        const IconComp = CATEGORY_ICONS[catKey] || Hub;
                                        const topEntities = catData?.top_entities || [];

                                        return (
                                            <Box
                                                key={catKey}
                                                sx={{
                                                    borderRadius: 2,
                                                    bgcolor: "rgba(15, 26, 46, 0.85)",
                                                    border: "1px solid rgba(59, 130, 246, 0.2)",
                                                    overflow: "hidden",
                                                    display: "flex",
                                                    flexDirection: "column",
                                                }}
                                            >
                                                {/* Category Header */}
                                                <Box
                                                    sx={{
                                                        p: 2,
                                                        display: "flex",
                                                        alignItems: "center",
                                                        justifyContent: "space-between",
                                                        borderBottom: "1px solid rgba(59, 130, 246, 0.15)",
                                                        bgcolor: "rgba(30, 58, 138, 0.2)",
                                                    }}
                                                >
                                                    <Box sx={{ display: "flex", alignItems: "center", gap: 1 }}>
                                                        <IconComp sx={{ fontSize: 20, color: "#60a5fa" }} />
                                                        <Box>
                                                            <Typography sx={{ fontSize: "0.85rem", fontWeight: 700, color: "#ffffff" }}>
                                                                {catData?.label || catKey}
                                                            </Typography>
                                                            <Typography sx={{ fontSize: "0.7rem", color: "#94a3b8" }}>
                                                                Top 7 by Mention Count
                                                            </Typography>
                                                        </Box>
                                                    </Box>
                                                    <Chip
                                                        label={`${(catData?.total_mentions || 0).toLocaleString()} mentions`}
                                                        size="small"
                                                        sx={{
                                                            height: 20,
                                                            fontSize: "0.68rem",
                                                            bgcolor: "rgba(59, 130, 246, 0.2)",
                                                            color: "#93c5fd",
                                                        }}
                                                    />
                                                </Box>

                                                {/* Top 7 List */}
                                                <Box sx={{ p: 1.5, display: "flex", flexDirection: "column", gap: 1, flex: 1 }}>
                                                    {loadingOverview ? (
                                                        <Box sx={{ py: 6, display: "flex", justifyContent: "center" }}>
                                                            <CircularProgress size={24} sx={{ color: "#3b82f6" }} />
                                                        </Box>
                                                    ) : topEntities.length === 0 ? (
                                                        <Typography sx={{ p: 2, color: "#64748b", fontSize: "0.8rem", textAlign: "center" }}>
                                                            No entities found matching filters
                                                        </Typography>
                                                    ) : (
                                                        topEntities.map((ent, idx) => {
                                                            const isStarred = watchedNamesSet.has(ent.name.toLowerCase().trim());
                                                            return (
                                                                <Box
                                                                    key={`${ent.name}-${idx}`}
                                                                    sx={{
                                                                        display: "flex",
                                                                        alignItems: "center",
                                                                        justifyContent: "space-between",
                                                                        p: 1.25,
                                                                        borderRadius: 1.5,
                                                                        bgcolor: "rgba(10, 17, 40, 0.6)",
                                                                        border: "1px solid rgba(59, 130, 246, 0.1)",
                                                                        transition: "all 0.15s ease",
                                                                        "&:hover": {
                                                                            bgcolor: "rgba(30, 58, 138, 0.25)",
                                                                            borderColor: "rgba(59, 130, 246, 0.35)",
                                                                        },
                                                                    }}
                                                                >
                                                                    <Box sx={{ display: "flex", alignItems: "center", gap: 1.25, minWidth: 0, flex: 1 }}>
                                                                        <Typography
                                                                            sx={{
                                                                                fontSize: "0.72rem",
                                                                                fontWeight: 700,
                                                                                color: "#60a5fa",
                                                                                width: 18,
                                                                            }}
                                                                        >
                                                                            {idx + 1}
                                                                        </Typography>
                                                                        <Box sx={{ minWidth: 0, flex: 1 }}>
                                                                            <Typography
                                                                                onClick={() => handleOpenDossier(ent.name, catKey, ent.subcategory)}
                                                                                sx={{
                                                                                    fontSize: "0.84rem",
                                                                                    fontWeight: 600,
                                                                                    color: "#ffffff",
                                                                                    overflow: "hidden",
                                                                                    textOverflow: "ellipsis",
                                                                                    whiteSpace: "nowrap",
                                                                                    cursor: "pointer",
                                                                                    "&:hover": { color: "#60a5fa", textDecoration: "underline" },
                                                                                }}
                                                                            >
                                                                                {ent.name}
                                                                            </Typography>
                                                                            <Box sx={{ display: "flex", alignItems: "center", gap: 1 }}>
                                                                                <Typography sx={{ fontSize: "0.68rem", color: "#94a3b8" }}>
                                                                                    {ent.subcategory_label}
                                                                                </Typography>
                                                                                {ent.is_verified && (
                                                                                    <Tooltip title={`Verified by Admin ${ent.verified_by ? `(@${ent.verified_by})` : ""}${ent.verified_at ? " on " + formatDate(ent.verified_at, "utc") : ""}`}>
                                                                                        <Chip
                                                                                            icon={<CheckCircle sx={{ fontSize: 11, color: "#10b981 !important" }} />}
                                                                                            label="Verified"
                                                                                            size="small"
                                                                                            sx={{
                                                                                                height: 18,
                                                                                                fontSize: "0.62rem",
                                                                                                bgcolor: "rgba(16, 185, 129, 0.15)",
                                                                                                color: "#34d399",
                                                                                                fontWeight: 700,
                                                                                                border: "1px solid rgba(16, 185, 129, 0.3)",
                                                                                            }}
                                                                                        />
                                                                                    </Tooltip>
                                                                                )}
                                                                            </Box>
                                                                        </Box>
                                                                    </Box>

                                                                    <Box sx={{ display: "flex", alignItems: "center", gap: 1 }}>
                                                                        <Box sx={{ textAlign: "right" }}>
                                                                            <Typography sx={{ fontSize: "0.78rem", fontWeight: 700, color: "#cbd5e1" }}>
                                                                                {ent.mentions.toLocaleString()}
                                                                            </Typography>
                                                                            <Typography sx={{ fontSize: "0.65rem", color: "#4ade80" }}>
                                                                                {ent.confidence_pct}%
                                                                            </Typography>
                                                                        </Box>

                                                                        {/* Star Button */}
                                                                        <Tooltip title={isStarred ? "Remove from Watchlist" : "Add to My Watchlist"}>
                                                                            <IconButton
                                                                                size="small"
                                                                                onClick={() => handleToggleWatchlist(ent.name, catKey, ent.subcategory)}
                                                                                sx={{ color: isStarred ? "#fbbf24" : "#64748b", p: 0.5 }}
                                                                            >
                                                                                {isStarred ? <Star sx={{ fontSize: 16 }} /> : <StarBorder sx={{ fontSize: 16 }} />}
                                                                            </IconButton>
                                                                        </Tooltip>

                                                                        {/* History Button */}
                                                                        <Tooltip title="View Verification & Audit History">
                                                                            <IconButton
                                                                                size="small"
                                                                                onClick={() => handleOpenHistory(ent.name)}
                                                                                sx={{ color: "#64748b", p: 0.5, "&:hover": { color: "#60a5fa" } }}
                                                                            >
                                                                                <History sx={{ fontSize: 15 }} />
                                                                            </IconButton>
                                                                        </Tooltip>

                                                                        {/* Flag Report Button */}
                                                                        <Tooltip title={ent.is_verified ? "Entity is verified by Admin (locked)" : "Report Wrong / Misclassified Entity"}>
                                                                            <span>
                                                                                <IconButton
                                                                                    size="small"
                                                                                    disabled={Boolean(ent.is_verified)}
                                                                                    onClick={() => handleOpenReport(ent.name, catKey, ent.subcategory, ent.is_verified, ent.verified_by, ent.verified_at)}
                                                                                    sx={{
                                                                                        color: ent.is_verified ? "rgba(100, 116, 139, 0.3)" : "#64748b",
                                                                                        p: 0.5,
                                                                                        "&:hover": { color: "#f87171" },
                                                                                    }}
                                                                                >
                                                                                    <FlagOutlined sx={{ fontSize: 15 }} />
                                                                                </IconButton>
                                                                            </span>
                                                                        </Tooltip>
                                                                    </Box>
                                                                </Box>
                                                            );
                                                        })
                                                    )}
                                                </Box>
                                            </Box>
                                        );
                                    })}
                                </Box>
                            ) : (
                                /* Drilldown Mode: Full Grid Table */
                                <Box
                                    sx={{
                                        p: 2.5,
                                        borderRadius: 2,
                                        bgcolor: "rgba(15, 26, 46, 0.9)",
                                        border: "1px solid rgba(59, 130, 246, 0.25)",
                                    }}
                                >
                                    <Box sx={{ display: "flex", alignItems: "center", justifyContent: "space-between", mb: 2 }}>
                                        <Box sx={{ display: "flex", alignItems: "center", gap: 1.5 }}>
                                            <Button
                                                size="small"
                                                onClick={() => setIsDrilldownMode(false)}
                                                startIcon={<ArrowBack sx={{ fontSize: 16 }} />}
                                                sx={{ color: "#60a5fa", textTransform: "none", fontSize: "0.82rem" }}
                                            >
                                                Back to Category Overview
                                            </Button>
                                            <Typography sx={{ color: "#ffffff", fontWeight: 700, fontSize: "0.95rem" }}>
                                                Found {drilldownTotal.toLocaleString()} entities ({drilldownMentions.toLocaleString()} mentions)
                                            </Typography>
                                        </Box>
                                    </Box>

                                    {loadingDrilldown ? (
                                        <Box sx={{ py: 8, display: "flex", justifyContent: "center" }}>
                                            <CircularProgress size={32} sx={{ color: "#3b82f6" }} />
                                        </Box>
                                    ) : drilldownItems.length === 0 ? (
                                        <Typography sx={{ py: 6, textAlign: "center", color: "#64748b" }}>
                                            No entities found matching search filters.
                                        </Typography>
                                    ) : (
                                        <Box sx={{ display: "flex", flexDirection: "column", gap: 1 }}>
                                            {drilldownItems.map((ent, idx) => {
                                                const isStarred = watchedNamesSet.has(ent.name.toLowerCase().trim());
                                                return (
                                                    <Box
                                                        key={`${ent.name}-${idx}`}
                                                        sx={{
                                                            display: "flex",
                                                            alignItems: "center",
                                                            justifyContent: "space-between",
                                                            p: 1.5,
                                                            borderRadius: 1.5,
                                                            bgcolor: "rgba(10, 17, 40, 0.6)",
                                                            border: "1px solid rgba(59, 130, 246, 0.15)",
                                                            "&:hover": { bgcolor: "rgba(30, 58, 138, 0.25)" },
                                                        }}
                                                    >
                                                        <Box sx={{ display: "flex", alignItems: "center", gap: 2, flex: 1, minWidth: 0 }}>
                                                            <Box>
                                                                <Typography
                                                                    onClick={() => handleOpenDossier(ent.name, ent.category, ent.subcategory)}
                                                                    sx={{
                                                                        fontWeight: 700,
                                                                        fontSize: "0.92rem",
                                                                        color: "#ffffff",
                                                                        cursor: "pointer",
                                                                        "&:hover": { color: "#60a5fa", textDecoration: "underline" },
                                                                    }}
                                                                >
                                                                    {ent.name}
                                                                </Typography>
                                                                <Box sx={{ display: "flex", alignItems: "center", gap: 1, mt: 0.25, flexWrap: "wrap" }}>
                                                                    <Chip
                                                                        label={ent.category_label || ent.category || "Entity"}
                                                                        size="small"
                                                                        sx={{ height: 18, fontSize: "0.65rem", bgcolor: "rgba(59, 130, 246, 0.2)", color: "#93c5fd" }}
                                                                    />
                                                                    <Typography sx={{ fontSize: "0.72rem", color: "#94a3b8" }}>
                                                                        {ent.subcategory_label}
                                                                    </Typography>
                                                                    {ent.is_verified && (
                                                                        <Tooltip title={`Verified by Admin ${ent.verified_by ? `(@${ent.verified_by})` : ""}${ent.verified_at ? " on " + formatDate(ent.verified_at, "utc") : ""}`}>
                                                                            <Chip
                                                                                icon={<CheckCircle sx={{ fontSize: 11, color: "#10b981 !important" }} />}
                                                                                label="Verified by Admin"
                                                                                size="small"
                                                                                sx={{
                                                                                    height: 18,
                                                                                    fontSize: "0.62rem",
                                                                                    bgcolor: "rgba(16, 185, 129, 0.15)",
                                                                                    color: "#34d399",
                                                                                    fontWeight: 700,
                                                                                    border: "1px solid rgba(16, 185, 129, 0.3)",
                                                                                }}
                                                                            />
                                                                        </Tooltip>
                                                                    )}
                                                                </Box>
                                                            </Box>
                                                        </Box>

                                                        <Box sx={{ display: "flex", alignItems: "center", gap: 1.5 }}>
                                                            <Box sx={{ textAlign: "right" }}>
                                                                <Typography sx={{ fontSize: "0.85rem", fontWeight: 700, color: "#cbd5e1" }}>
                                                                    {ent.mentions.toLocaleString()} mentions
                                                                </Typography>
                                                                <Typography sx={{ fontSize: "0.72rem", color: "#4ade80" }}>
                                                                    Confidence: {ent.confidence_pct}%
                                                                </Typography>
                                                            </Box>

                                                            {/* Star Button */}
                                                            <Tooltip title={isStarred ? "Remove from Watchlist" : "Add to My Watchlist"}>
                                                                <IconButton
                                                                    size="small"
                                                                    onClick={() => handleToggleWatchlist(ent.name, ent.category, ent.subcategory)}
                                                                    sx={{ color: isStarred ? "#fbbf24" : "#64748b" }}
                                                                >
                                                                    {isStarred ? <Star /> : <StarBorder />}
                                                                </IconButton>
                                                            </Tooltip>

                                                            {/* History Button */}
                                                            <Tooltip title="View Verification & Audit History">
                                                                <IconButton
                                                                    size="small"
                                                                    onClick={() => handleOpenHistory(ent.name)}
                                                                    sx={{ color: "#64748b", "&:hover": { color: "#60a5fa" } }}
                                                                >
                                                                    <History sx={{ fontSize: 18 }} />
                                                                </IconButton>
                                                            </Tooltip>

                                                            {/* Flag Button */}
                                                            <Tooltip title={ent.is_verified ? "Entity is verified by Admin (locked)" : "Report Issue / Inaccurate"}>
                                                                <span>
                                                                    <IconButton
                                                                        size="small"
                                                                        disabled={Boolean(ent.is_verified)}
                                                                        onClick={() => handleOpenReport(ent.name, ent.category, ent.subcategory, ent.is_verified, ent.verified_by, ent.verified_at)}
                                                                        sx={{
                                                                            color: ent.is_verified ? "rgba(100, 116, 139, 0.3)" : "#64748b",
                                                                            "&:hover": { color: "#f87171" },
                                                                        }}
                                                                    >
                                                                        <FlagOutlined />
                                                                    </IconButton>
                                                                </span>
                                                            </Tooltip>

                                                            <Button
                                                                size="small"
                                                                onClick={() => handleOpenDossier(ent.name, ent.category, ent.subcategory)}
                                                                startIcon={<Shield sx={{ fontSize: 16 }} />}
                                                                sx={{
                                                                    color: "#60a5fa",
                                                                    borderColor: "rgba(59, 130, 246, 0.3)",
                                                                    textTransform: "none",
                                                                    fontSize: "0.78rem",
                                                                }}
                                                            >
                                                                Risk Dossier
                                                            </Button>
                                                        </Box>
                                                    </Box>
                                                );
                                            })}

                                            {/* Pagination */}
                                            {drilldownTotalPages > 1 && (
                                                <Box sx={{ display: "flex", justifyContent: "center", mt: 2 }}>
                                                    <Pagination
                                                        count={drilldownTotalPages}
                                                        page={drilldownPage}
                                                        onChange={(_, p) => loadDrilldown(p)}
                                                        color="primary"
                                                        sx={{
                                                            "& .MuiPaginationItem-root": { color: "#94a3b8" },
                                                            "& .Mui-selected": { bgcolor: "#2563eb !important", color: "#ffffff" },
                                                        }}
                                                    />
                                                </Box>
                                            )}
                                        </Box>
                                    )}
                                </Box>
                            )}
                        </>
                    )}

                    {/* ══════════════════════════════════════════════════════════════
                        SUB-VIEW: THREAT RISK PROFILING (TIME-DECAYED ROLLING WINDOW)
                    ══════════════════════════════════════════════════════════════ */}
                    {entitySubView === "risk" && (
                        <Box sx={{ display: "flex", flexDirection: "column", gap: 2.5 }}>
                            {/* Threat Metrics & Rolling Window Banner */}
                            <Box
                                sx={{
                                    display: "grid",
                                    gridTemplateColumns: { xs: "1fr", sm: "repeat(2, 1fr)", md: "repeat(4, 1fr)" },
                                    gap: 1.5,
                                }}
                            >
                                <Box
                                    sx={{
                                        p: 2,
                                        borderRadius: 2,
                                        bgcolor: "rgba(220, 38, 38, 0.12)",
                                        border: "1px solid rgba(239, 68, 68, 0.4)",
                                    }}
                                >
                                    <Box sx={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                                        <Typography sx={{ fontSize: "0.74rem", fontWeight: 700, color: "#f87171" }}>
                                            CRITICAL THREATS
                                        </Typography>
                                        <Security sx={{ fontSize: 18, color: "#f87171" }} />
                                    </Box>
                                    <Typography sx={{ fontSize: "1.75rem", fontWeight: 800, color: "#ffffff", mt: 0.5 }}>
                                        {riskCounts.critical.toLocaleString()}
                                    </Typography>
                                    <Typography sx={{ fontSize: "0.7rem", color: "#fca5a5" }}>
                                        Active kinetic threats & direct targeting
                                    </Typography>
                                </Box>

                                <Box
                                    sx={{
                                        p: 2,
                                        borderRadius: 2,
                                        bgcolor: "rgba(234, 88, 12, 0.12)",
                                        border: "1px solid rgba(249, 115, 22, 0.4)",
                                    }}
                                >
                                    <Box sx={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                                        <Typography sx={{ fontSize: "0.74rem", fontWeight: 700, color: "#fb923c" }}>
                                            HIGH THREATS
                                        </Typography>
                                        <ReportProblem sx={{ fontSize: 18, color: "#fb923c" }} />
                                    </Box>
                                    <Typography sx={{ fontSize: "1.75rem", fontWeight: 800, color: "#ffffff", mt: 0.5 }}>
                                        {riskCounts.high.toLocaleString()}
                                    </Typography>
                                    <Typography sx={{ fontSize: "0.7rem", color: "#fed7aa" }}>
                                        Severe rhetoric & violence incitement
                                    </Typography>
                                </Box>

                                <Box
                                    sx={{
                                        p: 2,
                                        borderRadius: 2,
                                        bgcolor: "rgba(202, 138, 4, 0.12)",
                                        border: "1px solid rgba(234, 179, 8, 0.4)",
                                    }}
                                >
                                    <Box sx={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                                        <Typography sx={{ fontSize: "0.74rem", fontWeight: 700, color: "#facc15" }}>
                                            MEDIUM ELEVATED
                                        </Typography>
                                        <Radar sx={{ fontSize: 18, color: "#facc15" }} />
                                    </Box>
                                    <Typography sx={{ fontSize: "1.75rem", fontWeight: 800, color: "#ffffff", mt: 0.5 }}>
                                        {riskCounts.medium.toLocaleString()}
                                    </Typography>
                                    <Typography sx={{ fontSize: "0.7rem", color: "#fef08a" }}>
                                        Hostile sentiment & watchlisted actors
                                    </Typography>
                                </Box>

                                <Box
                                    sx={{
                                        p: 2,
                                        borderRadius: 2,
                                        bgcolor: "rgba(30, 58, 138, 0.25)",
                                        border: "1px solid rgba(59, 130, 246, 0.35)",
                                    }}
                                >
                                    <Box sx={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                                        <Typography sx={{ fontSize: "0.74rem", fontWeight: 700, color: "#93c5fd" }}>
                                            EVALUATION WINDOW
                                        </Typography>
                                        <Tune sx={{ fontSize: 18, color: "#93c5fd" }} />
                                    </Box>
                                    <Typography sx={{ fontSize: "1.75rem", fontWeight: 800, color: "#ffffff", mt: 0.5 }}>
                                        {riskWindowDays} Days
                                    </Typography>
                                    <Typography sx={{ fontSize: "0.7rem", color: "#94a3b8" }}>
                                        {riskFromDate || "Past 7d"} to {riskToDate || "Today"}
                                    </Typography>
                                </Box>
                            </Box>

                            {/* Threat Filter Toolbar with Custom Date Range Picker */}
                            <Box
                                sx={{
                                    p: 2,
                                    borderRadius: 2,
                                    bgcolor: "rgba(15, 26, 46, 0.9)",
                                    border: "1px solid rgba(59, 130, 246, 0.25)",
                                    display: "flex",
                                    flexWrap: "wrap",
                                    alignItems: "flex-end",
                                    justifyContent: "space-between",
                                    gap: 1.5,
                                }}
                            >
                                <Box sx={{ display: "flex", flexWrap: "wrap", alignItems: "flex-end", gap: 1.5, flex: 1 }}>
                                    {/* Preset Window selector */}
                                    <Box sx={{ display: "flex", flexDirection: "column", gap: 0.25 }}>
                                        <Typography sx={{ fontSize: "0.7rem", color: "#94a3b8", fontWeight: 600 }}>
                                            TIME WINDOW
                                        </Typography>
                                        <Select
                                            size="small"
                                            value={riskPreset}
                                            onChange={(e) => handleRiskPresetChange(e.target.value)}
                                            sx={{
                                                bgcolor: "rgba(10, 17, 40, 0.9)",
                                                color: "#ffffff",
                                                fontSize: "0.82rem",
                                                borderRadius: "6px",
                                                height: 36,
                                                minWidth: 160,
                                                "& .MuiOutlinedInput-notchedOutline": { borderColor: "rgba(59, 130, 246, 0.3)" },
                                            }}
                                        >
                                            <MenuItem value="7d">Past 7 Days (Default Standard)</MenuItem>
                                            <MenuItem value="14d">Past 14 Days (Extended)</MenuItem>
                                            <MenuItem value="30d">Past 30 Days (Tactical Month)</MenuItem>
                                            <MenuItem value="custom">Custom Date Range</MenuItem>
                                        </Select>
                                    </Box>

                                    {/* From Date picker */}
                                    <Box sx={{ display: "flex", flexDirection: "column", gap: 0.25 }}>
                                        <Typography sx={{ fontSize: "0.7rem", color: "#94a3b8", fontWeight: 600 }}>
                                            FROM DATE
                                        </Typography>
                                        <DateInputDDMMYYYY
                                            variant="mui"
                                            value={riskFromDate}
                                            max={today}
                                            onChange={(val) => {
                                                setRiskFromDate(val);
                                                setRiskPreset("custom");
                                            }}
                                            sx={{
                                                width: 150,
                                                bgcolor: "rgba(10, 17, 40, 0.9)",
                                                borderRadius: "6px",
                                                "& .MuiOutlinedInput-root": {
                                                    color: "#ffffff",
                                                    fontSize: "0.82rem",
                                                    height: 36,
                                                    "& fieldset": { borderColor: "rgba(59, 130, 246, 0.3)" },
                                                },
                                            }}
                                        />
                                    </Box>

                                    {/* To Date picker */}
                                    <Box sx={{ display: "flex", flexDirection: "column", gap: 0.25 }}>
                                        <Typography sx={{ fontSize: "0.7rem", color: "#94a3b8", fontWeight: 600 }}>
                                            TO DATE (MAX: TODAY)
                                        </Typography>
                                        <DateInputDDMMYYYY
                                            variant="mui"
                                            value={riskToDate}
                                            max={today}
                                            min={riskFromDate || undefined}
                                            onChange={(val) => {
                                                setRiskToDate(val);
                                                setRiskPreset("custom");
                                            }}
                                            sx={{
                                                width: 150,
                                                bgcolor: "rgba(10, 17, 40, 0.9)",
                                                borderRadius: "6px",
                                                "& .MuiOutlinedInput-root": {
                                                    color: "#ffffff",
                                                    fontSize: "0.82rem",
                                                    height: 36,
                                                    "& fieldset": { borderColor: "rgba(59, 130, 246, 0.3)" },
                                                },
                                            }}
                                        />
                                    </Box>

                                    {/* Apply & Reset Buttons for Dates */}
                                    <Box sx={{ display: "flex", alignItems: "center", gap: 1 }}>
                                        <Button
                                            variant="contained"
                                            size="small"
                                            onClick={handleApplyCustomRiskDates}
                                            sx={{
                                                bgcolor: "#3b82f6",
                                                color: "#ffffff",
                                                fontWeight: 600,
                                                textTransform: "none",
                                                fontSize: "0.8rem",
                                                height: 36,
                                                px: 2,
                                                "&:hover": { bgcolor: "#2563eb" },
                                            }}
                                        >
                                            Apply
                                        </Button>
                                        <Button
                                            variant="outlined"
                                            size="small"
                                            onClick={handleResetRiskDates}
                                            sx={{
                                                color: "#94a3b8",
                                                borderColor: "rgba(59, 130, 246, 0.3)",
                                                textTransform: "none",
                                                fontSize: "0.8rem",
                                                height: 36,
                                                px: 1.5,
                                                "&:hover": { borderColor: "#3b82f6", color: "#ffffff" },
                                            }}
                                        >
                                            Reset
                                        </Button>
                                    </Box>

                                    {/* Severity Filter */}
                                    <Box sx={{ display: "flex", flexDirection: "column", gap: 0.25 }}>
                                        <Typography sx={{ fontSize: "0.7rem", color: "#94a3b8", fontWeight: 600 }}>
                                            SEVERITY TIER
                                        </Typography>
                                        <Select
                                            size="small"
                                            value={riskSeverityFilter}
                                            onChange={(e) => setRiskSeverityFilter(e.target.value)}
                                            sx={{
                                                bgcolor: "rgba(10, 17, 40, 0.9)",
                                                color: "#ffffff",
                                                fontSize: "0.82rem",
                                                borderRadius: "6px",
                                                height: 36,
                                                "& .MuiOutlinedInput-notchedOutline": { borderColor: "rgba(59, 130, 246, 0.3)" },
                                            }}
                                        >
                                            <MenuItem value="ALL_RISK">Elevated Threats (Critical, High, Medium)</MenuItem>
                                            <MenuItem value="CRITICAL">Critical Only</MenuItem>
                                            <MenuItem value="HIGH">High Only</MenuItem>
                                            <MenuItem value="MEDIUM">Medium Only</MenuItem>
                                        </Select>
                                    </Box>

                                    {/* Category Filter */}
                                    <Box sx={{ display: "flex", flexDirection: "column", gap: 0.25 }}>
                                        <Typography sx={{ fontSize: "0.7rem", color: "#94a3b8", fontWeight: 600 }}>
                                            CATEGORY
                                        </Typography>
                                        <Select
                                            size="small"
                                            value={riskCategoryFilter}
                                            onChange={(e) => setRiskCategoryFilter(e.target.value)}
                                            sx={{
                                                bgcolor: "rgba(10, 17, 40, 0.9)",
                                                color: "#ffffff",
                                                fontSize: "0.82rem",
                                                borderRadius: "6px",
                                                height: 36,
                                                minWidth: 140,
                                                "& .MuiOutlinedInput-notchedOutline": { borderColor: "rgba(59, 130, 246, 0.3)" },
                                            }}
                                        >
                                            <MenuItem value="ALL">All Categories</MenuItem>
                                            <MenuItem value="PERSON">Person (POI)</MenuItem>
                                            <MenuItem value="LOCATION">Location (LOI)</MenuItem>
                                            <MenuItem value="ORGANIZATION">Organization (OOI)</MenuItem>
                                            <MenuItem value="EVENT">Event / Incident (EOI)</MenuItem>
                                        </Select>
                                    </Box>

                                    {/* Search Input */}
                                    <Box sx={{ display: "flex", flexDirection: "column", gap: 0.25, flex: 1, minWidth: 200 }}>
                                        <Typography sx={{ fontSize: "0.7rem", color: "#94a3b8", fontWeight: 600 }}>
                                            SEARCH THREAT ACTOR / TARGET
                                        </Typography>
                                        <TextField
                                            size="small"
                                            placeholder="Search entity name in risk database..."
                                            value={riskSearchQuery}
                                            onChange={(e) => setRiskSearchQuery(e.target.value)}
                                            onKeyDown={(e) => {
                                                if (e.key === "Enter") loadRiskFeedData(1);
                                            }}
                                            slotProps={{
                                                input: {
                                                    startAdornment: (
                                                        <InputAdornment position="start">
                                                            <Search sx={{ fontSize: 18, color: "#64748b" }} />
                                                        </InputAdornment>
                                                    ),
                                                    endAdornment: riskSearchQuery ? (
                                                        <InputAdornment position="end">
                                                            <IconButton size="small" onClick={() => setRiskSearchQuery("")} sx={{ color: "#64748b" }}>
                                                                <Clear sx={{ fontSize: 16 }} />
                                                            </IconButton>
                                                        </InputAdornment>
                                                    ) : undefined,
                                                },
                                            }}
                                            sx={{
                                                bgcolor: "rgba(10, 17, 40, 0.9)",
                                                borderRadius: "6px",
                                                "& .MuiOutlinedInput-root": {
                                                    color: "#ffffff",
                                                    fontSize: "0.82rem",
                                                    height: 36,
                                                    "& fieldset": { borderColor: "rgba(59, 130, 246, 0.3)" },
                                                },
                                            }}
                                        />
                                    </Box>
                                </Box>

                                <Box sx={{ display: "flex", alignItems: "flex-end", gap: 1 }}>
                                    <Button
                                        size="small"
                                        variant="outlined"
                                        onClick={() => loadRiskFeedData(1, true)}
                                        startIcon={<Refresh sx={{ fontSize: 16 }} />}
                                        sx={{
                                            color: "#93c5fd",
                                            borderColor: "rgba(59, 130, 246, 0.4)",
                                            height: 36,
                                            textTransform: "none",
                                            fontSize: "0.8rem",
                                            fontWeight: 600,
                                            "&:hover": { borderColor: "#3b82f6" },
                                        }}
                                    >
                                        Recalculate & Sync
                                    </Button>
                                </Box>
                            </Box>

                            {/* Risk Feed Cards List */}
                            {loadingRiskFeed ? (
                                <Box sx={{ py: 8, display: "flex", flexDirection: "column", alignItems: "center", gap: 2 }}>
                                    <CircularProgress size={36} sx={{ color: "#3b82f6" }} />
                                    <Typography sx={{ color: "#94a3b8", fontSize: "0.85rem" }}>
                                        Evaluating multi-platform semantic signals & time-decayed posture...
                                    </Typography>
                                </Box>
                            ) : riskFeedItems.length === 0 ? (
                                <Box
                                    sx={{
                                        py: 8,
                                        textAlign: "center",
                                        bgcolor: "rgba(15, 26, 46, 0.8)",
                                        border: "1px dashed rgba(59, 130, 246, 0.25)",
                                        borderRadius: 2.5,
                                    }}
                                >
                                    <CheckCircle sx={{ fontSize: 40, color: "#22c55e", mb: 1, opacity: 0.8 }} />
                                    <Typography sx={{ color: "#ffffff", fontWeight: 700, fontSize: "1.05rem" }}>
                                        No Elevated Threats Detected in Selected Window
                                    </Typography>
                                    <Typography sx={{ color: "#94a3b8", fontSize: "0.82rem", mt: 0.5 }}>
                                        All entities monitored in the past {riskWindowDays} days have remained at Low threat severity.
                                    </Typography>
                                </Box>
                            ) : (
                                <Box sx={{ display: "flex", flexDirection: "column", gap: 1.5 }}>
                                    {riskFeedItems.map((item) => {
                                        const CatIcon = CATEGORY_ICONS[item.category] || Person;
                                        const postureStyle = POSTURE_COLORS[item.severity] || POSTURE_COLORS.MEDIUM;
                                        const isTarget = item.role === "TARGET";
                                        const inWatchlist = watchedNamesSet.has(item.entity_name.toLowerCase().trim());

                                        return (
                                            <Box
                                                key={`${item.entity_name}-${item.category}`}
                                                sx={{
                                                    p: 2,
                                                    borderRadius: 2,
                                                    bgcolor: "rgba(15, 26, 46, 0.85)",
                                                    border: `1px solid ${postureStyle.border}`,
                                                    transition: "all 0.15s ease-in-out",
                                                    display: "flex",
                                                    flexDirection: { xs: "column", lg: "row" },
                                                    alignItems: { lg: "center" },
                                                    justifyContent: "space-between",
                                                    gap: 2,
                                                    "&:hover": {
                                                        bgcolor: "rgba(15, 26, 46, 0.98)",
                                                        boxShadow: `0 4px 20px -2px ${postureStyle.bg}`,
                                                    },
                                                }}
                                            >
                                                {/* Left Section: Entity, Badges, Explanation */}
                                                <Box sx={{ flex: 1 }}>
                                                    <Box sx={{ display: "flex", alignItems: "center", gap: 1.5, flexWrap: "wrap", mb: 0.75 }}>
                                                        <Box sx={{ display: "flex", alignItems: "center", gap: 0.75 }}>
                                                            <CatIcon sx={{ fontSize: 20, color: "#93c5fd" }} />
                                                            <Typography sx={{ fontWeight: 800, fontSize: "1.05rem", color: "#ffffff" }}>
                                                                {item.entity_name}
                                                            </Typography>
                                                        </Box>

                                                        <Chip
                                                            label={item.severity}
                                                            size="small"
                                                            sx={{
                                                                fontWeight: 800,
                                                                fontSize: "0.72rem",
                                                                bgcolor: postureStyle.bg,
                                                                color: postureStyle.text,
                                                                border: `1px solid ${postureStyle.border}`,
                                                                height: 22,
                                                            }}
                                                        />

                                                        {item.is_verified && (
                                                            <Tooltip title={`Verified by Admin ${item.verified_by ? `(@${item.verified_by})` : ""}${item.verified_at ? " on " + formatDate(item.verified_at, "utc") : ""}`}>
                                                                <Chip
                                                                    icon={<CheckCircle sx={{ fontSize: 11, color: "#10b981 !important" }} />}
                                                                    label="Verified by Admin"
                                                                    size="small"
                                                                    sx={{
                                                                        fontSize: "0.68rem",
                                                                        bgcolor: "rgba(16, 185, 129, 0.2)",
                                                                        color: "#6ee7b7",
                                                                        border: "1px solid rgba(16, 185, 129, 0.4)",
                                                                        height: 20,
                                                                        fontWeight: 700,
                                                                    }}
                                                                />
                                                            </Tooltip>
                                                        )}

                                                        {item.is_overridden && (
                                                            <Chip
                                                                label="Admin Override"
                                                                size="small"
                                                                sx={{
                                                                    fontSize: "0.68rem",
                                                                    bgcolor: "rgba(16, 185, 129, 0.2)",
                                                                    color: "#6ee7b7",
                                                                    border: "1px solid rgba(16, 185, 129, 0.4)",
                                                                    height: 20,
                                                                    fontWeight: 700,
                                                                }}
                                                            />
                                                        )}

                                                        <Chip
                                                            label={`Role: ${item.role}`}
                                                            size="small"
                                                            sx={{
                                                                fontSize: "0.68rem",
                                                                bgcolor: isTarget ? "rgba(239, 68, 68, 0.15)" : "rgba(59, 130, 246, 0.15)",
                                                                color: isTarget ? "#fca5a5" : "#93c5fd",
                                                                height: 20,
                                                                fontWeight: 600,
                                                            }}
                                                        />

                                                        <Typography sx={{ fontSize: "0.74rem", color: "#94a3b8" }}>
                                                            {item.category} {item.subcategory ? `· ${item.subcategory}` : ""}
                                                        </Typography>
                                                    </Box>

                                                    <Typography sx={{ fontSize: "0.82rem", color: "#cbd5e1", lineHeight: 1.45, mb: 1 }}>
                                                        {item.explanation || "Elevated threat detected via contextual rhetoric and semantic threat classifiers."}
                                                    </Typography>

                                                    {/* Rabat Rubric Chips & Statistics */}
                                                    <Box sx={{ display: "flex", alignItems: "center", gap: 1, flexWrap: "wrap" }}>
                                                        <Chip
                                                            label={`Threat: ${item.threat_class || item.threat_name || "Hostile Intent"}`}
                                                            size="small"
                                                            sx={{ fontSize: "0.68rem", bgcolor: "rgba(255,255,255,0.06)", color: "#cbd5e1", height: 20 }}
                                                        />
                                                        <Chip
                                                            label={`Confidence: ${item.confidence}%`}
                                                            size="small"
                                                            sx={{ fontSize: "0.68rem", bgcolor: "rgba(34, 197, 94, 0.12)", color: "#86efac", height: 20, fontWeight: 600 }}
                                                        />
                                                        <Chip
                                                            label={`Mentions (${riskWindowDays}d): ${item.mention_count || 1}`}
                                                            size="small"
                                                            sx={{ fontSize: "0.68rem", bgcolor: "rgba(59, 130, 246, 0.15)", color: "#93c5fd", height: 20 }}
                                                        />
                                                        <Chip
                                                            label={`UN Rabat: Intent ${item.rubric?.intent || 1}/3 · Spec ${item.rubric?.specificity || 1}/3 · Imm ${item.rubric?.imminence || 1}/3 · Cap ${item.rubric?.capability || 1}/3`}
                                                            size="small"
                                                            sx={{ fontSize: "0.68rem", bgcolor: "rgba(255, 255, 255, 0.04)", color: "#94a3b8", height: 20 }}
                                                        />
                                                    </Box>
                                                </Box>

                                                {/* Right Action Buttons */}
                                                <Box sx={{ display: "flex", alignItems: "center", gap: 1, flexShrink: 0 }}>
                                                    <Tooltip title={inWatchlist ? "Remove from My Watchlist" : "Add to My Watchlist"}>
                                                        <IconButton
                                                            size="small"
                                                            onClick={() => handleToggleWatchlist(item.entity_name, item.category, item.subcategory)}
                                                            sx={{ color: inWatchlist ? "#fbbf24" : "#64748b" }}
                                                        >
                                                            {inWatchlist ? <Star /> : <StarBorder />}
                                                        </IconButton>
                                                    </Tooltip>

                                                    {/* History Button */}
                                                    <Tooltip title="View Verification & Audit History">
                                                        <IconButton
                                                            size="small"
                                                            onClick={() => handleOpenHistory(item.entity_name)}
                                                            sx={{ color: "#64748b", "&:hover": { color: "#60a5fa" } }}
                                                        >
                                                            <History sx={{ fontSize: 18 }} />
                                                        </IconButton>
                                                    </Tooltip>

                                                    <Tooltip title={item.is_verified && !isAdmin ? "Threat posture verified by Admin (locked)" : "Challenge Threat Severity"}>
                                                        <span>
                                                            <Button
                                                                size="small"
                                                                variant="outlined"
                                                                disabled={Boolean(item.is_verified && !isAdmin)}
                                                                onClick={() => handleOpenChallenge(item)}
                                                                startIcon={<Tune sx={{ fontSize: 16 }} />}
                                                                sx={{
                                                                    color: item.is_verified && !isAdmin ? "rgba(148, 163, 184, 0.4)" : "#38bdf8",
                                                                    borderColor: item.is_verified && !isAdmin ? "rgba(148, 163, 184, 0.2)" : "rgba(56, 189, 248, 0.35)",
                                                                    textTransform: "none",
                                                                    fontSize: "0.78rem",
                                                                    fontWeight: 600,
                                                                    borderRadius: 1.5,
                                                                    px: 1.5,
                                                                    "&:hover": { borderColor: "#38bdf8", bgcolor: "rgba(56, 189, 248, 0.1)" },
                                                                }}
                                                            >
                                                                Challenge Severity
                                                            </Button>
                                                        </span>
                                                    </Tooltip>

                                                    <Button
                                                        size="small"
                                                        variant="contained"
                                                        onClick={() => handleOpenDossier(item.entity_name, item.category, item.subcategory)}
                                                        startIcon={<Shield sx={{ fontSize: 16 }} />}
                                                        sx={{
                                                            bgcolor: "#2563eb",
                                                            color: "#ffffff",
                                                            textTransform: "none",
                                                            fontSize: "0.78rem",
                                                            fontWeight: 600,
                                                            borderRadius: 1.5,
                                                            px: 2,
                                                            "&:hover": { bgcolor: "#1d4ed8" },
                                                        }}
                                                    >
                                                        Inspect Dossier
                                                    </Button>
                                                </Box>
                                            </Box>
                                        );
                                    })}

                                    {/* Pagination */}
                                    {riskFeedTotalPages > 1 && (
                                        <Box sx={{ display: "flex", justifyContent: "center", mt: 2 }}>
                                            <Pagination
                                                count={riskFeedTotalPages}
                                                page={riskFeedPage}
                                                onChange={(_, p) => loadRiskFeedData(p)}
                                                color="primary"
                                                sx={{
                                                    "& .MuiPaginationItem-root": { color: "#94a3b8" },
                                                    "& .Mui-selected": { bgcolor: "#2563eb !important", color: "#ffffff" },
                                                }}
                                            />
                                        </Box>
                                    )}
                                </Box>
                            )}
                        </Box>
                    )}

                    {/* ══════════════════════════════════════════════════════════════
                        SUB-VIEW 2: MY WATCHLIST (USER INTEREST ENTITIES)
                    ══════════════════════════════════════════════════════════════ */}
                    {entitySubView === "watchlist" && (
                        <Box
                            sx={{
                                p: 2.5,
                                borderRadius: 2,
                                bgcolor: "rgba(15, 26, 46, 0.9)",
                                border: "1px solid rgba(59, 130, 246, 0.25)",
                                display: "flex",
                                flexDirection: "column",
                                gap: 2,
                            }}
                        >
                            {/* Watchlist Filter Bar */}
                            <Box sx={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 2 }}>
                                <Box sx={{ display: "flex", alignItems: "center", gap: 2, flex: 1 }}>
                                    <TextField
                                        size="small"
                                        placeholder="Filter my watchlist..."
                                        value={watchlistSearch}
                                        onChange={(e) => setWatchlistSearch(e.target.value)}
                                        sx={{
                                            bgcolor: "rgba(10, 17, 40, 0.9)",
                                            borderRadius: "6px",
                                            maxWidth: 300,
                                            "& .MuiOutlinedInput-root": {
                                                color: "#ffffff",
                                                fontSize: "0.85rem",
                                                "& fieldset": { borderColor: "rgba(59, 130, 246, 0.3)" },
                                            },
                                        }}
                                        slotProps={{
                                            input: {
                                                startAdornment: (
                                                    <InputAdornment position="start">
                                                        <Search sx={{ color: "#60a5fa", fontSize: 18 }} />
                                                    </InputAdornment>
                                                ),
                                            },
                                        }}
                                    />

                                    <Select
                                        size="small"
                                        value={watchlistCategoryFilter}
                                        onChange={(e) => setWatchlistCategoryFilter(e.target.value)}
                                        sx={{
                                            bgcolor: "rgba(10, 17, 40, 0.9)",
                                            color: "#ffffff",
                                            fontSize: "0.85rem",
                                            minWidth: 160,
                                            "& .MuiOutlinedInput-notchedOutline": { borderColor: "rgba(59, 130, 246, 0.3)" },
                                        }}
                                    >
                                        <MenuItem value="ALL">All Categories</MenuItem>
                                        {categories.map((c) => (
                                            <MenuItem key={c.key} value={c.key}>
                                                {c.icon} {c.label}
                                            </MenuItem>
                                        ))}
                                    </Select>
                                </Box>

                                <Typography sx={{ fontSize: "0.82rem", color: "#94a3b8" }}>
                                    Showing {filteredWatchlist.length} of {watchlist.length} tracked entities
                                </Typography>
                            </Box>

                            {/* Watchlist Cards Grid */}
                            {loadingWatchlist ? (
                                <Box sx={{ py: 8, display: "flex", justifyContent: "center" }}>
                                    <CircularProgress size={32} sx={{ color: "#3b82f6" }} />
                                </Box>
                            ) : filteredWatchlist.length === 0 ? (
                                <Box
                                    sx={{
                                        py: 8,
                                        textAlign: "center",
                                        border: "1px dashed rgba(59, 130, 246, 0.3)",
                                        borderRadius: 2,
                                        p: 4,
                                    }}
                                >
                                    <TrackChanges sx={{ fontSize: 44, color: "#60a5fa", mb: 1, opacity: 0.7 }} />
                                    <Typography variant="h6" sx={{ color: "#ffffff", fontWeight: 600 }}>
                                        No Watched Entities Yet
                                    </Typography>
                                    <Typography variant="body2" sx={{ color: "#94a3b8", maxWidth: 450, mx: "auto", mt: 0.5 }}>
                                        Select entities from the Global Catalog using the star icon, or click "Add Target Entity" above to begin monitoring a custom person, location, or organization.
                                    </Typography>
                                </Box>
                            ) : (
                                <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", lg: "repeat(2, 1fr)" }, gap: 2 }}>
                                    {filteredWatchlist.map((item) => {
                                        const rp = item.risk_profile;
                                        const postureStyle = POSTURE_COLORS[rp?.posture || "LOW"] || POSTURE_COLORS.LOW;

                                        return (
                                            <Box
                                                key={item.id}
                                                sx={{
                                                    p: 2.25,
                                                    borderRadius: 2,
                                                    bgcolor: "rgba(10, 17, 40, 0.75)",
                                                    border: "1px solid rgba(59, 130, 246, 0.2)",
                                                    display: "flex",
                                                    flexDirection: "column",
                                                    gap: 1.5,
                                                    transition: "all 0.2s ease",
                                                    "&:hover": {
                                                        borderColor: "rgba(59, 130, 246, 0.45)",
                                                        bgcolor: "rgba(15, 26, 46, 0.85)",
                                                    },
                                                }}
                                            >
                                                {/* Header Row */}
                                                <Box sx={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 1 }}>
                                                    <Box sx={{ minWidth: 0, flex: 1 }}>
                                                        <Box sx={{ display: "flex", alignItems: "center", gap: 1, flexWrap: "wrap" }}>
                                                            <Typography
                                                                onClick={() => handleOpenDossier(item.entity_name, item.category, item.subcategory)}
                                                                sx={{
                                                                    fontSize: "1rem",
                                                                    fontWeight: 700,
                                                                    color: "#ffffff",
                                                                    cursor: "pointer",
                                                                    "&:hover": { color: "#60a5fa", textDecoration: "underline" },
                                                                }}
                                                            >
                                                                {item.entity_name}
                                                            </Typography>
                                                            {item.is_custom && (
                                                                <Chip label="Custom Target" size="small" sx={{ height: 20, fontSize: "0.68rem", bgcolor: "rgba(168, 85, 247, 0.2)", color: "#c084fc" }} />
                                                            )}
                                                        </Box>
                                                        <Box sx={{ display: "flex", alignItems: "center", gap: 1, mt: 0.5 }}>
                                                            <Chip
                                                                label={item.category}
                                                                size="small"
                                                                sx={{ height: 20, fontSize: "0.68rem", bgcolor: "rgba(59, 130, 246, 0.2)", color: "#93c5fd" }}
                                                            />
                                                            <Typography sx={{ fontSize: "0.75rem", color: "#94a3b8" }}>
                                                                {item.subcategory}
                                                            </Typography>
                                                        </Box>
                                                    </Box>

                                                    {/* Risk / Ingestion Status Badge */}
                                                    <Box sx={{ display: "flex", alignItems: "center", gap: 1 }}>
                                                        {item.has_posts ? (
                                                            <Box
                                                                sx={{
                                                                    px: 1.5,
                                                                    py: 0.5,
                                                                    borderRadius: 1.5,
                                                                    bgcolor: postureStyle.bg,
                                                                    border: `1px solid ${postureStyle.border}`,
                                                                    textAlign: "right",
                                                                }}
                                                            >
                                                                <Typography sx={{ fontSize: "0.68rem", fontWeight: 700, color: postureStyle.text, textTransform: "uppercase" }}>
                                                                    {rp?.posture} · {rp?.risk_score}/100
                                                                </Typography>
                                                                <Typography sx={{ fontSize: "0.62rem", color: "#cbd5e1" }}>
                                                                    {rp?.confidence}% Conf
                                                                </Typography>
                                                            </Box>
                                                        ) : (
                                                            <Box
                                                                sx={{
                                                                    px: 1.5,
                                                                    py: 0.5,
                                                                    borderRadius: 1.5,
                                                                    bgcolor: "rgba(59, 130, 246, 0.15)",
                                                                    border: "1px solid rgba(59, 130, 246, 0.35)",
                                                                    display: "flex",
                                                                    alignItems: "center",
                                                                    gap: 0.75,
                                                                }}
                                                            >
                                                                <Radar sx={{ fontSize: 16, color: "#60a5fa" }} />
                                                                <Typography sx={{ fontSize: "0.7rem", fontWeight: 600, color: "#93c5fd" }}>
                                                                    Awaiting Ingestion
                                                                </Typography>
                                                            </Box>
                                                        )}

                                                        <Tooltip title="Remove from Watchlist">
                                                            <IconButton
                                                                size="small"
                                                                onClick={() => handleToggleWatchlist(item.entity_name)}
                                                                sx={{ color: "#64748b", "&:hover": { color: "#f87171" } }}
                                                            >
                                                                <Delete sx={{ fontSize: 18 }} />
                                                            </IconButton>
                                                        </Tooltip>
                                                    </Box>
                                                </Box>

                                                {/* Content / Status Banner */}
                                                {item.has_posts ? (
                                                    <Box sx={{ bgcolor: "rgba(15, 26, 46, 0.6)", p: 1.5, borderRadius: 1.5, border: "1px solid rgba(255, 255, 255, 0.05)" }}>
                                                        <Box sx={{ display: "flex", alignItems: "center", justifyContent: "space-between", mb: 0.75 }}>
                                                            <Typography sx={{ fontSize: "0.74rem", color: "#94a3b8" }}>
                                                                Role: <strong style={{ color: rp?.role === "TARGET" ? "#f87171" : "#60a5fa" }}>{rp?.role}</strong> · Class: <span style={{ color: "#e2e8f0" }}>{rp?.threat_name}</span>
                                                            </Typography>
                                                            <Typography sx={{ fontSize: "0.72rem", color: "#60a5fa", fontWeight: 600 }}>
                                                                {item.total_mentions.toLocaleString()} live posts
                                                            </Typography>
                                                        </Box>
                                                        <Typography sx={{ fontSize: "0.75rem", color: "#cbd5e1", lineHeight: 1.4 }}>
                                                            {rp?.explanation}
                                                        </Typography>
                                                    </Box>
                                                ) : (
                                                    <Box sx={{ bgcolor: "rgba(30, 58, 138, 0.15)", p: 1.5, borderRadius: 1.5, border: "1px dashed rgba(59, 130, 246, 0.3)" }}>
                                                        <Typography sx={{ fontSize: "0.75rem", color: "#93c5fd", lineHeight: 1.45 }}>
                                                            {`Active stream listener engaged. Monitoring ${platforms.length || 24} social networks for matches. Posts and risk metrics will appear automatically once detected.`}
                                                        </Typography>
                                                    </Box>
                                                )}

                                                {/* Footer Actions */}
                                                <Box sx={{ display: "flex", alignItems: "center", justifyContent: "space-between", pt: 0.5 }}>
                                                    <Typography sx={{ fontSize: "0.68rem", color: "#64748b" }}>
                                                        {item.notes ? `Note: ${item.notes}` : `Added ${formatDate(item.created_at, "utc")}`}
                                                    </Typography>

                                                    <Button
                                                        size="small"
                                                        onClick={() => handleOpenDossier(item.entity_name, item.category, item.subcategory)}
                                                        startIcon={<Shield sx={{ fontSize: 16 }} />}
                                                        sx={{
                                                            color: "#60a5fa",
                                                            textTransform: "none",
                                                            fontSize: "0.78rem",
                                                            fontWeight: 600,
                                                            "&:hover": { color: "#ffffff" },
                                                        }}
                                                    >
                                                        View Intelligence Dossier
                                                    </Button>
                                                </Box>
                                            </Box>
                                        );
                                    })}
                                </Box>
                            )}
                        </Box>
                    )}

                    {/* ══════════════════════════════════════════════════════════════
                        SUB-VIEW 3: DATA QUALITY & ADMIN AUDIT
                    ══════════════════════════════════════════════════════════════ */}
                    {entitySubView === "audit" && (
                        <Box
                            sx={{
                                p: 2.5,
                                borderRadius: 2,
                                bgcolor: "rgba(15, 26, 46, 0.9)",
                                border: "1px solid rgba(59, 130, 246, 0.25)",
                                display: "flex",
                                flexDirection: "column",
                                gap: 2.5,
                            }}
                        >
                            {/* Audit KPI Cards (tailored for Admin vs User) */}
                            {isAdmin ? (
                                <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", sm: "repeat(3, 1fr)" }, gap: 1.5 }}>
                                    <Box sx={{ p: 2, borderRadius: 2, bgcolor: "rgba(10, 17, 40, 0.8)", border: "1px solid rgba(234, 179, 8, 0.3)" }}>
                                        <Typography sx={{ fontSize: "0.72rem", color: "#eab308", fontWeight: 700 }}>
                                            PENDING REVIEW
                                        </Typography>
                                        <Typography variant="h5" sx={{ fontWeight: 700, color: "#ffffff", mt: 0.5 }}>
                                            {adminReports.filter((r) => r.status === "pending").length}
                                        </Typography>
                                    </Box>

                                    <Box sx={{ p: 2, borderRadius: 2, bgcolor: "rgba(10, 17, 40, 0.8)", border: "1px solid rgba(239, 68, 68, 0.3)" }}>
                                        <Typography sx={{ fontSize: "0.72rem", color: "#f87171", fontWeight: 700 }}>
                                            APPROVED REMOVALS
                                        </Typography>
                                        <Typography variant="h5" sx={{ fontWeight: 700, color: "#ffffff", mt: 0.5 }}>
                                            {adminReports.filter((r) => r.status === "approved_removed").length}
                                        </Typography>
                                    </Box>

                                    <Box sx={{ p: 2, borderRadius: 2, bgcolor: "rgba(10, 17, 40, 0.8)", border: "1px solid rgba(34, 197, 94, 0.3)" }}>
                                        <Typography sx={{ fontSize: "0.72rem", color: "#4ade80", fontWeight: 700 }}>
                                            MODEL TRAINING DATASET
                                        </Typography>
                                        <Typography variant="h6" sx={{ fontWeight: 700, color: "#ffffff", mt: 0.5 }}>
                                            Active Audit Log Enabled
                                        </Typography>
                                    </Box>
                                </Box>
                            ) : (
                                <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", sm: "repeat(4, 1fr)" }, gap: 1.5 }}>
                                    <Box sx={{ p: 2, borderRadius: 2, bgcolor: "rgba(10, 17, 40, 0.8)", border: "1px solid rgba(59, 130, 246, 0.3)" }}>
                                        <Typography sx={{ fontSize: "0.72rem", color: "#93c5fd", fontWeight: 700 }}>
                                            MY SUBMISSIONS
                                        </Typography>
                                        <Typography variant="h5" sx={{ fontWeight: 700, color: "#ffffff", mt: 0.5 }}>
                                            {adminReports.length}
                                        </Typography>
                                    </Box>
                                    <Box sx={{ p: 2, borderRadius: 2, bgcolor: "rgba(10, 17, 40, 0.8)", border: "1px solid rgba(234, 179, 8, 0.3)" }}>
                                        <Typography sx={{ fontSize: "0.72rem", color: "#eab308", fontWeight: 700 }}>
                                            PENDING REVIEW
                                        </Typography>
                                        <Typography variant="h5" sx={{ fontWeight: 700, color: "#ffffff", mt: 0.5 }}>
                                            {adminReports.filter((r) => r.status === "pending").length}
                                        </Typography>
                                    </Box>
                                    <Box sx={{ p: 2, borderRadius: 2, bgcolor: "rgba(10, 17, 40, 0.8)", border: "1px solid rgba(34, 197, 94, 0.3)" }}>
                                        <Typography sx={{ fontSize: "0.72rem", color: "#4ade80", fontWeight: 700 }}>
                                            APPROVED / RESOLVED
                                        </Typography>
                                        <Typography variant="h5" sx={{ fontWeight: 700, color: "#ffffff", mt: 0.5 }}>
                                            {adminReports.filter((r) => r.status !== "pending" && r.status !== "rejected").length}
                                        </Typography>
                                    </Box>
                                    <Box sx={{ p: 2, borderRadius: 2, bgcolor: "rgba(10, 17, 40, 0.8)", border: "1px solid rgba(239, 68, 68, 0.3)" }}>
                                        <Typography sx={{ fontSize: "0.72rem", color: "#f87171", fontWeight: 700 }}>
                                            REJECTED / DISMISSED
                                        </Typography>
                                        <Typography variant="h5" sx={{ fontWeight: 700, color: "#ffffff", mt: 0.5 }}>
                                            {adminReports.filter((r) => r.status === "rejected").length}
                                        </Typography>
                                    </Box>
                                </Box>
                            )}

                            {/* Reports Filter */}
                            <Box sx={{ display: "flex", alignItems: "center", gap: 1 }}>
                                {["pending", "approved_removed", "corrected", "all"].map((st) => (
                                    <Button
                                        key={st}
                                        size="small"
                                        onClick={() => setAdminReportFilter(st)}
                                        sx={{
                                            textTransform: "none",
                                            fontSize: "0.8rem",
                                            fontWeight: adminReportFilter === st ? 700 : 500,
                                            bgcolor: adminReportFilter === st ? "rgba(59, 130, 246, 0.25)" : "transparent",
                                            color: adminReportFilter === st ? "#60a5fa" : "#94a3b8",
                                            border: adminReportFilter === st ? "1px solid #3b82f6" : "1px solid rgba(255, 255, 255, 0.05)",
                                            borderRadius: 1.5,
                                            px: 2,
                                        }}
                                    >
                                        {st === "all" ? "All Reports" : st === "approved_removed" ? "Removed Entities" : st.replace("_", " ").toUpperCase()}
                                    </Button>
                                ))}
                            </Box>

                            {/* Reports List */}
                            {loadingAdminReports ? (
                                <Box sx={{ py: 8, display: "flex", justifyContent: "center" }}>
                                    <CircularProgress size={32} sx={{ color: "#3b82f6" }} />
                                </Box>
                            ) : adminReports.length === 0 ? (
                                <Box sx={{ py: 6, textAlign: "center", color: "#64748b" }}>
                                    <CheckCircle sx={{ fontSize: 36, color: "#22c55e", mb: 1, opacity: 0.7 }} />
                                    <Typography sx={{ color: "#ffffff", fontWeight: 600 }}>
                                        {isAdmin ? "No Reports in this Queue" : "No Submissions Found"}
                                    </Typography>
                                    <Typography sx={{ fontSize: "0.8rem", color: "#94a3b8" }}>
                                        {isAdmin ? "All entity quality reports have been audited and resolved." : "You have not submitted any entity correction requests in this queue."}
                                    </Typography>
                                </Box>
                            ) : (
                                <Box sx={{ display: "flex", flexDirection: "column", gap: 1.5 }}>
                                    {adminReports.map((report) => (
                                        <Box
                                            key={report.id}
                                            sx={{
                                                p: 2,
                                                borderRadius: 1.5,
                                                bgcolor: "rgba(10, 17, 40, 0.75)",
                                                border: "1px solid rgba(59, 130, 246, 0.15)",
                                                display: "flex",
                                                flexDirection: { xs: "column", md: "row" },
                                                alignItems: { md: "center" },
                                                justifyContent: "space-between",
                                                gap: 2,
                                            }}
                                        >
                                            <Box sx={{ flex: 1 }}>
                                                <Box sx={{ display: "flex", alignItems: "center", gap: 1.5, flexWrap: "wrap" }}>
                                                    <Typography sx={{ fontWeight: 700, color: "#ffffff", fontSize: "0.95rem" }}>
                                                        {report.entity_name}
                                                    </Typography>
                                                    <Chip
                                                        label={report.feedback_type.replace(/_/g, " ")}
                                                        size="small"
                                                        sx={{ height: 20, fontSize: "0.68rem", bgcolor: "rgba(239, 68, 68, 0.2)", color: "#f87171" }}
                                                    />
                                                    <Chip
                                                        label={report.status.replace(/_/g, " ").toUpperCase()}
                                                        size="small"
                                                        sx={{
                                                            height: 20,
                                                            fontSize: "0.68rem",
                                                            fontWeight: 700,
                                                            bgcolor: report.status === "pending" ? "rgba(234, 179, 8, 0.2)" : (report.status === "rejected" ? "rgba(239, 68, 68, 0.2)" : "rgba(34, 197, 94, 0.2)"),
                                                            color: report.status === "pending" ? "#eab308" : (report.status === "rejected" ? "#f87171" : "#4ade80"),
                                                        }}
                                                    />
                                                </Box>
                                                <Typography sx={{ fontSize: "0.78rem", color: "#94a3b8", mt: 0.5 }}>
                                                    Reporter comment: <span style={{ color: "#e2e8f0" }}>{report.user_comment || "(No comment)"}</span> · Category: {report.category}
                                                </Typography>
                                                {report.corrected_category && (
                                                    <Box sx={{ mt: 1, p: 1.25, borderRadius: 1.5, bgcolor: "rgba(59, 130, 246, 0.1)", border: "1px solid rgba(59, 130, 246, 0.25)", display: "flex", alignItems: "center", gap: 1.5, flexWrap: "wrap" }}>
                                                        <Typography sx={{ fontSize: "0.74rem", color: "#93c5fd", fontWeight: 700 }}>
                                                            PROPOSED RECLASSIFICATION:
                                                        </Typography>
                                                        <Chip
                                                            label={`${report.category} / ${report.subcategory || "General"}`}
                                                            size="small"
                                                            sx={{ bgcolor: "rgba(239, 68, 68, 0.2)", color: "#fca5a5", fontSize: "0.72rem", height: 22 }}
                                                        />
                                                        <Typography sx={{ color: "#94a3b8", fontSize: "0.8rem" }}>➔</Typography>
                                                        <Chip
                                                            label={`${report.corrected_category} / ${report.corrected_subcategory || "General"}`}
                                                            size="small"
                                                            sx={{ bgcolor: "rgba(34, 197, 94, 0.2)", color: "#86efac", fontSize: "0.72rem", height: 22, fontWeight: 700 }}
                                                        />
                                                    </Box>
                                                )}
                                                {report.feedback_type === "severity_override" && (
                                                    <Box sx={{ mt: 1, p: 1.25, borderRadius: 1.5, bgcolor: "rgba(56, 189, 248, 0.1)", border: "1px solid rgba(56, 189, 248, 0.25)", display: "flex", alignItems: "center", gap: 1.5, flexWrap: "wrap" }}>
                                                        <Typography sx={{ fontSize: "0.74rem", color: "#38bdf8", fontWeight: 700 }}>
                                                            SEVERITY CHALLENGE:
                                                        </Typography>
                                                        <Chip
                                                            label={`Proposed Severity: ${report.subcategory}`}
                                                            size="small"
                                                            sx={{ bgcolor: "rgba(56, 189, 248, 0.2)", color: "#7dd3fc", fontSize: "0.72rem", height: 22, fontWeight: 700 }}
                                                        />
                                                    </Box>
                                                )}
                                                <Box sx={{ display: "flex", alignItems: "center", gap: 2, flexWrap: "wrap", mt: 0.5 }}>
                                                    <Typography sx={{ fontSize: "0.68rem", color: "#64748b" }}>
                                                        Reported by @{report.reported_by} on {formatDateTime(report.created_at, "utc")}
                                                    </Typography>
                                                    {report.reviewed_at && (
                                                        <Typography sx={{ fontSize: "0.68rem", color: "#34d399", fontWeight: 600 }}>
                                                            Audited by @{report.reviewed_by || "admin"} on {formatDateTime(report.reviewed_at, "utc")}{report.admin_notes ? `: "${report.admin_notes}"` : ""}
                                                        </Typography>
                                                    )}
                                                </Box>
                                            </Box>

                                            {/* Action Buttons: Admin gets review tools; regular users see status and History */}
                                            <Box sx={{ display: "flex", alignItems: "center", gap: 1, flexWrap: "wrap" }}>
                                                <Button
                                                    size="small"
                                                    variant="outlined"
                                                    onClick={() => handleOpenHistory(report.entity_name)}
                                                    startIcon={<History sx={{ fontSize: 15 }} />}
                                                    sx={{
                                                        color: "#60a5fa",
                                                        borderColor: "rgba(59, 130, 246, 0.35)",
                                                        textTransform: "none",
                                                        fontSize: "0.76rem",
                                                        fontWeight: 600,
                                                        "&:hover": { borderColor: "#3b82f6", bgcolor: "rgba(59, 130, 246, 0.1)" },
                                                    }}
                                                >
                                                    History
                                                </Button>

                                                {isAdmin && report.status === "pending" && (
                                                    <>
                                                        {report.feedback_type === "severity_override" && (
                                                            <Button
                                                                size="small"
                                                                variant="contained"
                                                                onClick={() => handleAdminAction(report.id, "approve_override", report.subcategory)}
                                                                sx={{
                                                                    bgcolor: "#10b981",
                                                                    color: "#ffffff",
                                                                    textTransform: "none",
                                                                    fontSize: "0.76rem",
                                                                    fontWeight: 600,
                                                                    "&:hover": { bgcolor: "#059669" },
                                                                }}
                                                            >
                                                                Approve Override ({report.subcategory})
                                                            </Button>
                                                        )}
                                                        {report.corrected_category && (
                                                            <Button
                                                                size="small"
                                                                variant="contained"
                                                                onClick={() => handleAdminAction(report.id, "correct", report.corrected_category || undefined, report.corrected_subcategory || undefined)}
                                                                sx={{
                                                                    bgcolor: "#10b981",
                                                                    color: "#ffffff",
                                                                    textTransform: "none",
                                                                    fontSize: "0.76rem",
                                                                    fontWeight: 600,
                                                                    "&:hover": { bgcolor: "#059669" },
                                                                }}
                                                            >
                                                                Approve Reclassification
                                                            </Button>
                                                        )}
                                                        <Button
                                                            size="small"
                                                            variant="contained"
                                                            onClick={() => handleAdminAction(report.id, "approve_removal")}
                                                            sx={{
                                                                bgcolor: "#dc2626",
                                                                color: "#ffffff",
                                                                textTransform: "none",
                                                                fontSize: "0.76rem",
                                                                fontWeight: 600,
                                                                "&:hover": { bgcolor: "#b91c1c" },
                                                            }}
                                                        >
                                                            Approve Removal
                                                        </Button>

                                                        <Button
                                                            size="small"
                                                            variant="outlined"
                                                            onClick={() => handleAdminAction(report.id, "reject")}
                                                            sx={{
                                                                color: "#94a3b8",
                                                                borderColor: "rgba(255, 255, 255, 0.15)",
                                                                textTransform: "none",
                                                                fontSize: "0.76rem",
                                                                "&:hover": { borderColor: "#ffffff", color: "#ffffff" },
                                                            }}
                                                        >
                                                            Dismiss
                                                        </Button>
                                                    </>
                                                )}
                                            </Box>
                                        </Box>
                                    ))}
                                </Box>
                            )}
                        </Box>
                    )}
                </Box>
            )}

            {/* ══════════════════════════════════════════════════════════════════
                MODAL: COMPREHENSIVE ENTITY INTELLIGENCE & RISK DOSSIER
            ══════════════════════════════════════════════════════════════════ */}
            <Dialog
                open={Boolean(dossierEntity)}
                onClose={() => setDossierEntity(null)}
                maxWidth="md"
                fullWidth
                slotProps={{
                    paper: {
                        sx: {
                            bgcolor: "#0A1128",
                            border: "1px solid rgba(59, 130, 246, 0.35)",
                            borderRadius: 2.5,
                            color: "#ffffff",
                        },
                    },
                }}
            >
                <DialogTitle
                    sx={{
                        p: 2.5,
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "space-between",
                        borderBottom: "1px solid rgba(59, 130, 246, 0.2)",
                        bgcolor: "rgba(15, 26, 46, 0.9)",
                    }}
                >
                    <Box sx={{ display: "flex", alignItems: "center", gap: 1.5 }}>
                        <Security sx={{ fontSize: 24, color: "#3b82f6" }} />
                        <Box>
                            <Typography sx={{ fontWeight: 700, fontSize: "1.05rem", color: "#ffffff" }}>
                                {dossierEntity?.name} · Entity Intelligence Dossier
                            </Typography>
                            <Typography sx={{ fontSize: "0.75rem", color: "#94a3b8" }}>
                                {dossierEntity?.category} · {dossierEntity?.subcategory || "General"}
                            </Typography>
                        </Box>
                    </Box>
                    <IconButton size="small" onClick={() => setDossierEntity(null)} sx={{ color: "#94a3b8" }}>
                        <Close />
                    </IconButton>
                </DialogTitle>

                <DialogContent sx={{ p: 2.5, display: "flex", flexDirection: "column", gap: 2 }}>
                    {loadingRiskProfile ? (
                        <Box sx={{ py: 10, display: "flex", flexDirection: "column", alignItems: "center", gap: 2 }}>
                            <CircularProgress size={36} sx={{ color: "#3b82f6" }} />
                            <Typography sx={{ fontSize: "0.85rem", color: "#94a3b8" }}>
                                Evaluating semantic threat posture & UN Rabat criteria...
                            </Typography>
                        </Box>
                    ) : riskProfile ? (
                        <>
                            {/* Posture Banner */}
                            <Box
                                sx={{
                                    p: 2.25,
                                    borderRadius: 2,
                                    bgcolor: (POSTURE_COLORS[riskProfile.posture] || POSTURE_COLORS.LOW).bg,
                                    border: `1px solid ${(POSTURE_COLORS[riskProfile.posture] || POSTURE_COLORS.LOW).border}`,
                                    display: "flex",
                                    alignItems: "center",
                                    justifyContent: "space-between",
                                    flexWrap: "wrap",
                                    gap: 2,
                                }}
                            >
                                <Box>
                                    <Box sx={{ display: "flex", alignItems: "center", gap: 1 }}>
                                        <Typography sx={{ fontSize: "1.1rem", fontWeight: 800, color: (POSTURE_COLORS[riskProfile.posture] || POSTURE_COLORS.LOW).text }}>
                                            {riskProfile.posture} SEVERITY
                                        </Typography>
                                        <Chip
                                            label={`Threat Score: ${riskProfile.risk_score} / 100`}
                                            size="small"
                                            sx={{ bgcolor: "rgba(0,0,0,0.3)", color: "#ffffff", fontWeight: 700, fontSize: "0.75rem" }}
                                        />
                                        <Chip
                                            label={`Confidence: ${riskProfile.confidence}%`}
                                            size="small"
                                            sx={{ bgcolor: "rgba(0,0,0,0.3)", color: "#4ade80", fontWeight: 700, fontSize: "0.75rem" }}
                                        />
                                    </Box>
                                    <Typography sx={{ fontSize: "0.82rem", color: "#ffffff", mt: 0.75, lineHeight: 1.45 }}>
                                        {riskProfile.explanation}
                                    </Typography>
                                </Box>

                                <Box sx={{ textAlign: "right" }}>
                                    <Typography sx={{ fontSize: "0.72rem", color: "#94a3b8" }}>
                                        ROLE CLASSIFICATION
                                    </Typography>
                                    <Typography sx={{ fontSize: "0.95rem", fontWeight: 700, color: riskProfile.role === "TARGET" ? "#f87171" : "#60a5fa" }}>
                                        {riskProfile.role}
                                    </Typography>
                                    <Typography sx={{ fontSize: "0.7rem", color: "#cbd5e1" }}>
                                        Stance: {riskProfile.stance}
                                    </Typography>
                                </Box>
                            </Box>

                            {/* Threat Taxonomy & UN Rabat Rubric */}
                            <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", sm: "repeat(4, 1fr)" }, gap: 1.5 }}>
                                <Box sx={{ p: 1.5, borderRadius: 1.5, bgcolor: "rgba(15, 26, 46, 0.8)", border: "1px solid rgba(59, 130, 246, 0.15)" }}>
                                    <Typography sx={{ fontSize: "0.68rem", color: "#94a3b8", fontWeight: 600 }}>INTENT</Typography>
                                    <Typography sx={{ fontSize: "1rem", fontWeight: 700, color: "#ffffff", mt: 0.25 }}>
                                        {riskProfile.rubric?.intent} / 3
                                    </Typography>
                                </Box>

                                <Box sx={{ p: 1.5, borderRadius: 1.5, bgcolor: "rgba(15, 26, 46, 0.8)", border: "1px solid rgba(59, 130, 246, 0.15)" }}>
                                    <Typography sx={{ fontSize: "0.68rem", color: "#94a3b8", fontWeight: 600 }}>SPECIFICITY</Typography>
                                    <Typography sx={{ fontSize: "1rem", fontWeight: 700, color: "#ffffff", mt: 0.25 }}>
                                        {riskProfile.rubric?.specificity} / 3
                                    </Typography>
                                </Box>

                                <Box sx={{ p: 1.5, borderRadius: 1.5, bgcolor: "rgba(15, 26, 46, 0.8)", border: "1px solid rgba(59, 130, 246, 0.15)" }}>
                                    <Typography sx={{ fontSize: "0.68rem", color: "#94a3b8", fontWeight: 600 }}>IMMINENCE</Typography>
                                    <Typography sx={{ fontSize: "1rem", fontWeight: 700, color: "#ffffff", mt: 0.25 }}>
                                        {riskProfile.rubric?.imminence} / 3
                                    </Typography>
                                </Box>

                                <Box sx={{ p: 1.5, borderRadius: 1.5, bgcolor: "rgba(15, 26, 46, 0.8)", border: "1px solid rgba(59, 130, 246, 0.15)" }}>
                                    <Typography sx={{ fontSize: "0.68rem", color: "#94a3b8", fontWeight: 600 }}>CAPABILITY</Typography>
                                    <Typography sx={{ fontSize: "1rem", fontWeight: 700, color: "#ffffff", mt: 0.25 }}>
                                        {riskProfile.rubric?.capability} / 3
                                    </Typography>
                                </Box>
                            </Box>

                            {/* Associated Posts Feed */}
                            <Box sx={{ mt: 1 }}>
                                <Typography sx={{ fontSize: "0.85rem", fontWeight: 700, color: "#ffffff", mb: 1 }}>
                                    Live Mentions & Intelligence Records ({riskProfile.top_posts?.length || 0})
                                </Typography>

                                {riskProfile.top_posts?.length === 0 ? (
                                    <Typography sx={{ p: 3, textAlign: "center", color: "#64748b", bgcolor: "rgba(15, 26, 46, 0.6)", borderRadius: 2 }}>
                                        No social posts captured yet for this entity.
                                    </Typography>
                                ) : (
                                    <Box sx={{ display: "flex", flexDirection: "column", gap: 1.5, maxHeight: 340, overflowY: "auto", pr: 0.5 }}>
                                        {riskProfile.top_posts?.map((p, idx) => (
                                            <Box
                                                key={`${p.id}-${idx}`}
                                                sx={{
                                                    p: 1.75,
                                                    borderRadius: 1.5,
                                                    bgcolor: "rgba(10, 17, 40, 0.8)",
                                                    border: "1px solid rgba(59, 130, 246, 0.15)",
                                                }}
                                            >
                                                <Box sx={{ display: "flex", alignItems: "center", justifyContent: "space-between", mb: 1 }}>
                                                    <Box sx={{ display: "flex", alignItems: "center", gap: 1 }}>
                                                        <Chip
                                                            label={`${p.platform_icon} ${p.platform_label}`}
                                                            size="small"
                                                            sx={{ height: 20, fontSize: "0.68rem", bgcolor: "rgba(59, 130, 246, 0.25)", color: "#93c5fd" }}
                                                        />
                                                        <Typography sx={{ fontSize: "0.75rem", fontWeight: 600, color: "#ffffff" }}>
                                                            @{p.author}
                                                        </Typography>
                                                    </Box>
                                                    {p.threat_eval && (
                                                        <Chip
                                                            label={`${p.threat_eval.posture} · ${p.threat_eval.threat_name}`}
                                                            size="small"
                                                            sx={{
                                                                height: 20,
                                                                fontSize: "0.65rem",
                                                                bgcolor: (POSTURE_COLORS[p.threat_eval.posture] || POSTURE_COLORS.LOW).bg,
                                                                color: (POSTURE_COLORS[p.threat_eval.posture] || POSTURE_COLORS.LOW).text,
                                                            }}
                                                        />
                                                    )}
                                                </Box>

                                                <Typography sx={{ fontSize: "0.82rem", color: "#e2e8f0", lineHeight: 1.5, whiteSpace: "pre-wrap", wordBreak: "break-word", maxHeight: 240, overflowY: "auto" }}>
                                                    {renderHighlightedPostText(p.text || p.translated_text, dossierEntity?.name || "")}
                                                </Typography>
                                                <Box sx={{ mt: 0.75 }}>
                                                    <Button
                                                        size="small"
                                                        variant={dossierTranslations[idx] ? "contained" : "outlined"}
                                                        startIcon={<Translate sx={{ fontSize: 14 }} />}
                                                        onClick={() => setDossierTranslations((prev) => ({ ...prev, [idx]: !prev[idx] }))}
                                                        sx={{
                                                            textTransform: "none",
                                                            fontSize: "0.72rem",
                                                            fontWeight: 600,
                                                            py: 0.2,
                                                            px: 1,
                                                            color: dossierTranslations[idx] ? "#ffffff" : "#38bdf8",
                                                            borderColor: "rgba(56, 189, 248, 0.4)",
                                                            bgcolor: dossierTranslations[idx] ? "#0284c7" : "rgba(56, 189, 248, 0.08)",
                                                        }}
                                                    >
                                                        {dossierTranslations[idx] ? "Hide Translation" : "View Translation"}
                                                    </Button>
                                                    {dossierTranslations[idx] && (
                                                        <Box sx={{ mt: 0.75, p: 1, borderRadius: 1.5, bgcolor: "rgba(2, 132, 199, 0.12)", border: "1px solid rgba(56, 189, 248, 0.35)", color: "#f0f9ff", fontSize: "0.8rem", lineHeight: 1.5, whiteSpace: "pre-wrap", wordBreak: "break-word", maxHeight: 240, overflowY: "auto" }}>
                                                            <Typography sx={{ fontSize: "0.66rem", fontWeight: 700, color: "#38bdf8", textTransform: "uppercase", mb: 0.4 }}>
                                                                English Translation
                                                            </Typography>
                                                            {p.translated_text && p.translated_text.trim()
                                                                ? renderHighlightedPostText(p.translated_text, dossierEntity?.name || "")
                                                                : "No separate translation available (post may already be in English or pending translation)."}
                                                        </Box>
                                                    )}
                                                </Box>
                                            </Box>
                                        ))}
                                    </Box>
                                )}
                            </Box>
                        </>
                    ) : (
                        <Typography sx={{ py: 6, textAlign: "center", color: "#64748b" }}>
                            Failed to generate risk profile.
                        </Typography>
                    )}
                </DialogContent>

                <DialogActions sx={{ p: 2, borderTop: "1px solid rgba(59, 130, 246, 0.2)", justifyContent: "space-between", flexWrap: "wrap", gap: 1 }}>
                    <Box sx={{ display: "flex", alignItems: "center", gap: 1, flexWrap: "wrap" }}>
                        {dossierEntity && (
                            <Button
                                size="small"
                                onClick={() => handleToggleWatchlist(dossierEntity.name, dossierEntity.category, dossierEntity.subcategory)}
                                startIcon={watchedNamesSet.has(dossierEntity.name.toLowerCase().trim()) ? <Star sx={{ color: "#fbbf24" }} /> : <StarBorder />}
                                sx={{ color: "#ffffff", textTransform: "none", fontSize: "0.8rem" }}
                            >
                                {watchedNamesSet.has(dossierEntity.name.toLowerCase().trim()) ? "In Watchlist" : "Add to Watchlist"}
                            </Button>
                        )}
                        {dossierEntity && (
                            <Button
                                size="small"
                                onClick={() => {
                                    const feedItem: RiskFeedItem = {
                                        id: 0,
                                        entity_name: dossierEntity.name,
                                        category: dossierEntity.category || "PERSON",
                                        subcategory: dossierEntity.subcategory || "",
                                        severity: (riskProfile?.posture as any) || "MEDIUM",
                                        risk_score: riskProfile?.risk_score || 50,
                                        confidence: riskProfile?.confidence || 70,
                                        role: riskProfile?.role || "TARGET",
                                        threat_class: riskProfile?.threat_name || "General Risk",
                                        threat_name: riskProfile?.threat_name || "",
                                        explanation: riskProfile?.explanation || "",
                                        rubric: riskProfile?.rubric || { intent: 1, specificity: 1, imminence: 1, capability: 1 },
                                        mention_count: riskProfile?.top_posts?.length || 1,
                                        critical_count: 0,
                                        high_count: 0,
                                        window_days: riskWindowDays,
                                        calculated_at: new Date().toISOString(),
                                        valid_until: "",
                                        is_overridden: false,
                                    };
                                    handleOpenChallenge(feedItem);
                                }}
                                startIcon={<Tune sx={{ color: "#38bdf8" }} />}
                                sx={{ color: "#38bdf8", textTransform: "none", fontSize: "0.8rem" }}
                            >
                                Challenge Severity
                            </Button>
                        )}
                        {dossierEntity && (
                            <Button
                                size="small"
                                onClick={() => handleOpenReport(dossierEntity.name, dossierEntity.category, dossierEntity.subcategory)}
                                startIcon={<FlagOutlined sx={{ color: "#f87171" }} />}
                                sx={{ color: "#f87171", textTransform: "none", fontSize: "0.8rem" }}
                            >
                                Flag Entity
                            </Button>
                        )}
                    </Box>

                    <Button onClick={() => setDossierEntity(null)} sx={{ color: "#94a3b8", textTransform: "none" }}>
                        Close
                    </Button>
                </DialogActions>
            </Dialog>

            {/* ══════════════════════════════════════════════════════════════════
                MODAL: ADD TARGET ENTITY TO WATCHLIST
            ══════════════════════════════════════════════════════════════════ */}
            <Dialog
                open={isAddCustomOpen}
                onClose={() => setIsAddCustomOpen(false)}
                maxWidth="sm"
                fullWidth
                slotProps={{
                    paper: {
                        sx: {
                            bgcolor: "#0A1128",
                            border: "1px solid rgba(59, 130, 246, 0.35)",
                            borderRadius: 2.5,
                            color: "#ffffff",
                        },
                    },
                }}
            >
                <DialogTitle sx={{ p: 2.5, borderBottom: "1px solid rgba(59, 130, 246, 0.2)", bgcolor: "rgba(15, 26, 46, 0.9)" }}>
                    <Typography sx={{ fontWeight: 700, fontSize: "1.05rem", color: "#ffffff" }}>
                        Add Target Entity to Watchlist
                    </Typography>
                    <Typography sx={{ fontSize: "0.75rem", color: "#94a3b8" }}>
                        Specify a person, location, or organization of interest to actively monitor.
                    </Typography>
                </DialogTitle>

                <DialogContent sx={{ p: 2.5, display: "flex", flexDirection: "column", gap: 2 }}>
                    <Box sx={{ display: "flex", flexDirection: "column", gap: 0.5, mt: 1 }}>
                        <Typography sx={{ fontSize: "0.75rem", color: "#94a3b8", fontWeight: 600 }}>
                            ENTITY NAME *
                        </Typography>
                        <TextField
                            size="small"
                            fullWidth
                            placeholder="e.g. General John Smith / Choke Point Beta"
                            value={newEntityName}
                            onChange={(e) => setNewEntityName(e.target.value)}
                            sx={{
                                bgcolor: "rgba(10, 17, 40, 0.9)",
                                borderRadius: "6px",
                                "& .MuiOutlinedInput-root": {
                                    color: "#ffffff",
                                    fontSize: "0.85rem",
                                    "& fieldset": { borderColor: "rgba(59, 130, 246, 0.3)" },
                                },
                            }}
                        />
                    </Box>

                    <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", sm: "1fr 1fr" }, gap: 2 }}>
                        <Box sx={{ display: "flex", flexDirection: "column", gap: 0.5 }}>
                            <Typography sx={{ fontSize: "0.75rem", color: "#94a3b8", fontWeight: 600 }}>
                                CATEGORY
                            </Typography>
                            <Select
                                size="small"
                                value={newEntityCategory}
                                onChange={(e) => setNewEntityCategory(e.target.value)}
                                sx={{
                                    bgcolor: "rgba(10, 17, 40, 0.9)",
                                    color: "#ffffff",
                                    fontSize: "0.85rem",
                                    borderRadius: "6px",
                                    "& .MuiOutlinedInput-notchedOutline": { borderColor: "rgba(59, 130, 246, 0.3)" },
                                }}
                            >
                                {categories.map((c) => (
                                    <MenuItem key={c.key} value={c.key}>
                                        {c.icon} {c.label}
                                    </MenuItem>
                                ))}
                            </Select>
                        </Box>

                        <Box sx={{ display: "flex", flexDirection: "column", gap: 0.5 }}>
                            <Typography sx={{ fontSize: "0.75rem", color: "#94a3b8", fontWeight: 600 }}>
                                SUBCATEGORY
                            </Typography>
                            <Select
                                size="small"
                                value={newEntitySubcategory}
                                onChange={(e) => setNewEntitySubcategory(e.target.value)}
                                sx={{
                                    bgcolor: "rgba(10, 17, 40, 0.9)",
                                    color: "#ffffff",
                                    fontSize: "0.85rem",
                                    borderRadius: "6px",
                                    "& .MuiOutlinedInput-notchedOutline": { borderColor: "rgba(59, 130, 246, 0.3)" },
                                }}
                            >
                                {(categories.find((c) => c.key === newEntityCategory)?.subcategories || []).map((s) => (
                                    <MenuItem key={s.key} value={s.key}>
                                        {s.label}
                                    </MenuItem>
                                ))}
                            </Select>
                        </Box>
                    </Box>

                    <Box sx={{ display: "flex", flexDirection: "column", gap: 0.5 }}>
                        <Typography sx={{ fontSize: "0.75rem", color: "#94a3b8", fontWeight: 600 }}>
                            MONITORING NOTES / ALIASES
                        </Typography>
                        <TextField
                            size="small"
                            fullWidth
                            multiline
                            rows={3}
                            placeholder="Add reason for monitoring, known aliases, or intelligence cues..."
                            value={newEntityNotes}
                            onChange={(e) => setNewEntityNotes(e.target.value)}
                            sx={{
                                bgcolor: "rgba(10, 17, 40, 0.9)",
                                borderRadius: "6px",
                                "& .MuiOutlinedInput-root": {
                                    color: "#ffffff",
                                    fontSize: "0.85rem",
                                    "& fieldset": { borderColor: "rgba(59, 130, 246, 0.3)" },
                                },
                            }}
                        />
                    </Box>
                </DialogContent>

                <DialogActions sx={{ p: 2, borderTop: "1px solid rgba(59, 130, 246, 0.2)" }}>
                    <Button onClick={() => setIsAddCustomOpen(false)} sx={{ color: "#94a3b8", textTransform: "none" }}>
                        Cancel
                    </Button>
                    <Button
                        variant="contained"
                        disabled={!newEntityName.trim() || isSubmittingCustom}
                        onClick={handleAddCustomEntity}
                        sx={{ bgcolor: "#3b82f6", textTransform: "none", fontWeight: 600, "&:hover": { bgcolor: "#2563eb" } }}
                    >
                        {isSubmittingCustom ? "Adding..." : "Add to Watchlist"}
                    </Button>
                </DialogActions>
            </Dialog>

            {/* ══════════════════════════════════════════════════════════════════
                MODAL: REPORT INACCURATE ENTITY (FEEDBACK & QUALITY AUDIT)
            ══════════════════════════════════════════════════════════════════ */}
            <Dialog
                open={isReportModalOpen}
                onClose={() => setIsReportModalOpen(false)}
                maxWidth="sm"
                fullWidth
                slotProps={{
                    paper: {
                        sx: {
                            bgcolor: "#0A1128",
                            border: "1px solid rgba(239, 68, 68, 0.35)",
                            borderRadius: 2.5,
                            color: "#ffffff",
                        },
                    },
                }}
            >
                <DialogTitle sx={{ p: 2.5, borderBottom: "1px solid rgba(239, 68, 68, 0.2)", bgcolor: "rgba(15, 26, 46, 0.9)" }}>
                    <Typography sx={{ fontWeight: 700, fontSize: "1.05rem", color: "#ffffff" }}>
                        Report Inaccurate Entity: {reportEntity?.name}
                    </Typography>
                    <Typography sx={{ fontSize: "0.75rem", color: "#94a3b8" }}>
                        Flag false positive extractions or misclassifications to improve model training data.
                    </Typography>
                </DialogTitle>

                <DialogContent sx={{ p: 2.5, display: "flex", flexDirection: "column", gap: 2 }}>
                    <Box sx={{ display: "flex", flexDirection: "column", gap: 0.5, mt: 1 }}>
                        <Typography sx={{ fontSize: "0.75rem", color: "#94a3b8", fontWeight: 600 }}>
                            ISSUE TYPE
                        </Typography>
                        <Select
                            size="small"
                            value={feedbackType}
                            onChange={(e) => setFeedbackType(e.target.value)}
                            sx={{
                                bgcolor: "rgba(10, 17, 40, 0.9)",
                                color: "#ffffff",
                                fontSize: "0.85rem",
                                borderRadius: "6px",
                                "& .MuiOutlinedInput-notchedOutline": { borderColor: "rgba(59, 130, 246, 0.3)" },
                            }}
                        >
                            <MenuItem value="incorrect_category">Incorrect Category or Subcategory</MenuItem>
                            <MenuItem value="wrong_entity">Wrong Entity / Not a real person or place</MenuItem>
                            <MenuItem value="false_positive_mention">False Positive extraction in text</MenuItem>
                            <MenuItem value="spelling_typo">Spelling error or typo in entity name</MenuItem>
                        </Select>
                    </Box>

                    {feedbackType === "incorrect_category" && (
                        <Box sx={{ p: 2, borderRadius: 2, bgcolor: "rgba(59, 130, 246, 0.08)", border: "1px solid rgba(59, 130, 246, 0.25)", display: "flex", flexDirection: "column", gap: 1.5 }}>
                            <Box sx={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 1 }}>
                                <Typography sx={{ fontSize: "0.76rem", color: "#93c5fd", fontWeight: 700 }}>
                                    CORRECT CATEGORY ASSIGNMENT
                                </Typography>
                                <Chip
                                    label={`Current: ${reportEntity?.category || "Unknown"} · ${reportEntity?.subcategory || "General"}`}
                                    size="small"
                                    sx={{ bgcolor: "rgba(239, 68, 68, 0.2)", color: "#fca5a5", fontSize: "0.68rem", height: 22 }}
                                />
                            </Box>

                            <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", sm: "1fr 1fr" }, gap: 1.5 }}>
                                <Box sx={{ display: "flex", flexDirection: "column", gap: 0.5 }}>
                                    <Typography sx={{ fontSize: "0.72rem", color: "#cbd5e1", fontWeight: 600 }}>
                                        SELECT CORRECT CATEGORY
                                    </Typography>
                                    <Select
                                        size="small"
                                        value={correctedCategory}
                                        onChange={(e) => {
                                            const val = e.target.value;
                                            setCorrectedCategory(val);
                                            const subcats = categories.find((c) => c.key === val)?.subcategories || [];
                                            setCorrectedSubcategory(subcats.length > 0 ? subcats[0].key : "");
                                        }}
                                        sx={{
                                            bgcolor: "rgba(10, 17, 40, 0.9)",
                                            color: "#ffffff",
                                            fontSize: "0.85rem",
                                            borderRadius: "6px",
                                            "& .MuiOutlinedInput-notchedOutline": { borderColor: "rgba(59, 130, 246, 0.3)" },
                                        }}
                                    >
                                        <MenuItem value="PERSON">Person (POI)</MenuItem>
                                        <MenuItem value="LOCATION">Location (LOI)</MenuItem>
                                        <MenuItem value="ORGANIZATION">Organization (OOI)</MenuItem>
                                        <MenuItem value="EVENT">Event / Incident (EOI)</MenuItem>
                                    </Select>
                                </Box>

                                <Box sx={{ display: "flex", flexDirection: "column", gap: 0.5 }}>
                                    <Typography sx={{ fontSize: "0.72rem", color: "#cbd5e1", fontWeight: 600 }}>
                                        SELECT CORRECT SUBCATEGORY
                                    </Typography>
                                    <Select
                                        size="small"
                                        value={correctedSubcategory}
                                        onChange={(e) => setCorrectedSubcategory(e.target.value)}
                                        sx={{
                                            bgcolor: "rgba(10, 17, 40, 0.9)",
                                            color: "#ffffff",
                                            fontSize: "0.85rem",
                                            borderRadius: "6px",
                                            "& .MuiOutlinedInput-notchedOutline": { borderColor: "rgba(59, 130, 246, 0.3)" },
                                        }}
                                    >
                                        {(categories.find((c) => c.key === correctedCategory)?.subcategories || []).map((s) => (
                                            <MenuItem key={s.key} value={s.key}>
                                                {s.label}
                                            </MenuItem>
                                        ))}
                                    </Select>
                                </Box>
                            </Box>
                        </Box>
                    )}

                    <Box sx={{ display: "flex", flexDirection: "column", gap: 0.5 }}>
                        <Typography sx={{ fontSize: "0.75rem", color: "#94a3b8", fontWeight: 600 }}>
                            FEEDBACK / JUSTIFICATION COMMENTS
                        </Typography>
                        <TextField
                            size="small"
                            fullWidth
                            multiline
                            rows={3}
                            placeholder="Explain why this entity is wrongly collected or misclassified..."
                            value={userComment}
                            onChange={(e) => setUserComment(e.target.value)}
                            sx={{
                                bgcolor: "rgba(10, 17, 40, 0.9)",
                                borderRadius: "6px",
                                "& .MuiOutlinedInput-root": {
                                    color: "#ffffff",
                                    fontSize: "0.85rem",
                                    "& fieldset": { borderColor: "rgba(59, 130, 246, 0.3)" },
                                },
                            }}
                        />
                    </Box>

                    {!isAdmin ? (
                        <Alert severity="info" sx={{ bgcolor: "rgba(59, 130, 246, 0.12)", color: "#93c5fd", border: "1px solid rgba(59, 130, 246, 0.25)", fontSize: "0.78rem" }}>
                            Your proposed change will be submitted for Administrator verification. Once reviewed and approved by an Admin, the entity classification will be updated across the platform.
                        </Alert>
                    ) : (
                        <Alert severity="info" sx={{ bgcolor: "rgba(59, 130, 246, 0.12)", color: "#93c5fd", border: "1px solid rgba(59, 130, 246, 0.25)", fontSize: "0.78rem" }}>
                            As an Administrator, you can reclassify this entity directly across the platform or submit it for collaborative audit.
                        </Alert>
                    )}
                </DialogContent>

                <DialogActions sx={{ p: 2, borderTop: "1px solid rgba(239, 68, 68, 0.2)", display: "flex", justifyContent: "space-between", flexWrap: "wrap", gap: 1 }}>
                    <Button onClick={() => setIsReportModalOpen(false)} sx={{ color: "#94a3b8", textTransform: "none" }}>
                        Cancel
                    </Button>
                    <Box sx={{ display: "flex", alignItems: "center", gap: 1 }}>
                        {feedbackType === "incorrect_category" ? (
                            isAdmin ? (
                                <>
                                    <Button
                                        variant="outlined"
                                        disabled={isSubmittingReport}
                                        onClick={() => handleSubmitFeedbackReport(false)}
                                        sx={{
                                            color: "#93c5fd",
                                            borderColor: "rgba(59, 130, 246, 0.4)",
                                            textTransform: "none",
                                            fontWeight: 600,
                                            "&:hover": { borderColor: "#3b82f6" },
                                        }}
                                    >
                                        Submit for Admin Review
                                    </Button>
                                    <Button
                                        variant="contained"
                                        disabled={isSubmittingReport}
                                        onClick={() => handleSubmitFeedbackReport(true)}
                                        sx={{
                                            bgcolor: "#2563eb",
                                            textTransform: "none",
                                            fontWeight: 600,
                                            "&:hover": { bgcolor: "#1d4ed8" },
                                        }}
                                    >
                                        {isSubmittingReport ? "Moving..." : "Reclassify & Move Directly"}
                                    </Button>
                                </>
                            ) : (
                                <Button
                                    variant="contained"
                                    disabled={isSubmittingReport}
                                    onClick={() => handleSubmitFeedbackReport(false)}
                                    sx={{
                                        bgcolor: "#2563eb",
                                        textTransform: "none",
                                        fontWeight: 600,
                                        "&:hover": { bgcolor: "#1d4ed8" },
                                    }}
                                >
                                    {isSubmittingReport ? "Submitting..." : "Submit for Admin Review"}
                                </Button>
                            )
                        ) : (
                            <Button
                                variant="contained"
                                disabled={isSubmittingReport}
                                onClick={() => handleSubmitFeedbackReport(false)}
                                sx={{ bgcolor: "#dc2626", textTransform: "none", fontWeight: 600, "&:hover": { bgcolor: "#b91c1c" } }}
                            >
                                {isSubmittingReport ? "Submitting..." : "Submit Report for Review"}
                            </Button>
                        )}
                    </Box>
                </DialogActions>
            </Dialog>

            {/* ══════════════════════════════════════════════════════════════════
                MODAL: CHALLENGE ENTITY SEVERITY (ADMIN OVERRIDE / USER CHALLENGE)
            ══════════════════════════════════════════════════════════════════ */}
            <Dialog
                open={isChallengeModalOpen}
                onClose={() => setIsChallengeModalOpen(false)}
                maxWidth="sm"
                fullWidth
                slotProps={{
                    paper: {
                        sx: {
                            bgcolor: "#0A1128",
                            border: "1px solid rgba(56, 189, 248, 0.35)",
                            borderRadius: 2.5,
                            color: "#ffffff",
                        },
                    },
                }}
            >
                <DialogTitle sx={{ p: 2.5, borderBottom: "1px solid rgba(56, 189, 248, 0.2)", bgcolor: "rgba(15, 26, 46, 0.9)" }}>
                    <Box sx={{ display: "flex", alignItems: "center", gap: 1.5 }}>
                        <Tune sx={{ fontSize: 22, color: "#38bdf8" }} />
                        <Box>
                            <Typography sx={{ fontWeight: 700, fontSize: "1.05rem", color: "#ffffff" }}>
                                Challenge Severity: {challengeEntity?.entity_name}
                            </Typography>
                            <Typography sx={{ fontSize: "0.75rem", color: "#94a3b8" }}>
                                Current System Assessment: {challengeEntity?.severity} ({challengeEntity?.category})
                            </Typography>
                        </Box>
                    </Box>
                </DialogTitle>

                <DialogContent sx={{ p: 2.5, display: "flex", flexDirection: "column", gap: 2 }}>
                    <Box sx={{ mt: 1, p: 2, borderRadius: 2, bgcolor: "rgba(59, 130, 246, 0.08)", border: "1px solid rgba(59, 130, 246, 0.2)" }}>
                        <Typography sx={{ fontSize: "0.78rem", color: "#93c5fd", fontWeight: 700, mb: 0.5 }}>
                            SYSTEM THREAT SUMMARY
                        </Typography>
                        <Typography sx={{ fontSize: "0.82rem", color: "#e2e8f0" }}>
                            {challengeEntity?.explanation || "Classified based on contextual analysis of recent posts."}
                        </Typography>
                        <Box sx={{ display: "flex", alignItems: "center", gap: 1, mt: 1 }}>
                            <Chip
                                label={`Class: ${challengeEntity?.threat_class || "General"}`}
                                size="small"
                                sx={{ bgcolor: "rgba(255,255,255,0.08)", color: "#cbd5e1", fontSize: "0.7rem", height: 20 }}
                            />
                            <Chip
                                label={`Role: ${challengeEntity?.role || "TARGET"}`}
                                size="small"
                                sx={{ bgcolor: "rgba(255,255,255,0.08)", color: "#cbd5e1", fontSize: "0.7rem", height: 20 }}
                            />
                        </Box>
                    </Box>

                    <Box sx={{ display: "flex", flexDirection: "column", gap: 0.5 }}>
                        <Typography sx={{ fontSize: "0.75rem", color: "#94a3b8", fontWeight: 600 }}>
                            PROPOSED SEVERITY TIER *
                        </Typography>
                        <Select
                            size="small"
                            value={challengeProposedSeverity}
                            onChange={(e) => setChallengeProposedSeverity(e.target.value)}
                            sx={{
                                bgcolor: "rgba(10, 17, 40, 0.9)",
                                color: "#ffffff",
                                fontSize: "0.85rem",
                                borderRadius: "6px",
                                "& .MuiOutlinedInput-notchedOutline": { borderColor: "rgba(59, 130, 246, 0.3)" },
                            }}
                        >
                            <MenuItem value="CRITICAL">
                                <span style={{ color: "#ef4444", fontWeight: 700 }}>CRITICAL</span> - Imminent threat / hostile kinetic target
                            </MenuItem>
                            <MenuItem value="HIGH">
                                <span style={{ color: "#f97316", fontWeight: 700 }}>HIGH</span> - Direct threat / violent incitement
                            </MenuItem>
                            <MenuItem value="MEDIUM">
                                <span style={{ color: "#eab308", fontWeight: 700 }}>MEDIUM</span> - Hostile rhetoric / passive mention
                            </MenuItem>
                            <MenuItem value="LOW">
                                <span style={{ color: "#22c55e", fontWeight: 700 }}>LOW</span> - Informational / benign news / irrelevant
                            </MenuItem>
                        </Select>
                    </Box>

                    <Box sx={{ display: "flex", flexDirection: "column", gap: 0.5 }}>
                        <Typography sx={{ fontSize: "0.75rem", color: "#94a3b8", fontWeight: 600 }}>
                            JUSTIFICATION & INTELLIGENCE REASONING *
                        </Typography>
                        <TextField
                            size="small"
                            fullWidth
                            multiline
                            rows={3}
                            placeholder="Explain why this severity level should be updated (e.g. 'Entity is not the target of violence, merely reporting', 'Context is sarcastic', etc.)..."
                            value={challengeReason}
                            onChange={(e) => setChallengeReason(e.target.value)}
                            sx={{
                                bgcolor: "rgba(10, 17, 40, 0.9)",
                                borderRadius: "6px",
                                "& .MuiOutlinedInput-root": {
                                    color: "#ffffff",
                                    fontSize: "0.85rem",
                                    "& fieldset": { borderColor: "rgba(59, 130, 246, 0.3)" },
                                },
                            }}
                        />
                    </Box>

                    {isAdmin ? (
                        <Alert severity="info" sx={{ bgcolor: "rgba(59, 130, 246, 0.15)", color: "#93c5fd", border: "1px solid rgba(59, 130, 246, 0.3)", fontSize: "0.78rem" }}>
                            As an Administrator, you can apply this severity override immediately to update the active threat posture and train future models, or queue it for collaborative audit.
                        </Alert>
                    ) : (
                        <Alert severity="info" sx={{ bgcolor: "rgba(59, 130, 246, 0.15)", color: "#93c5fd", border: "1px solid rgba(59, 130, 246, 0.3)", fontSize: "0.78rem" }}>
                            Your challenge will be submitted to Administrators for verification. Once approved, the threat severity will be overridden.
                        </Alert>
                    )}
                </DialogContent>

                <DialogActions sx={{ p: 2, borderTop: "1px solid rgba(59, 130, 246, 0.2)", display: "flex", justifyContent: "space-between", flexWrap: "wrap", gap: 1 }}>
                    <Button onClick={() => setIsChallengeModalOpen(false)} sx={{ color: "#94a3b8", textTransform: "none" }}>
                        Cancel
                    </Button>
                    <Box sx={{ display: "flex", alignItems: "center", gap: 1 }}>
                        {isAdmin ? (
                            <>
                                <Button
                                    variant="outlined"
                                    disabled={!challengeReason.trim() || isSubmittingChallenge}
                                    onClick={() => handleSubmitSeverityChallenge(false)}
                                    sx={{
                                        color: "#93c5fd",
                                        borderColor: "rgba(59, 130, 246, 0.4)",
                                        textTransform: "none",
                                        fontWeight: 600,
                                        "&:hover": { borderColor: "#3b82f6" },
                                    }}
                                >
                                    Queue for Audit
                                </Button>
                                <Button
                                    variant="contained"
                                    disabled={!challengeReason.trim() || isSubmittingChallenge}
                                    onClick={() => handleSubmitSeverityChallenge(true)}
                                    sx={{
                                        bgcolor: "#10b981",
                                        textTransform: "none",
                                        fontWeight: 600,
                                        "&:hover": { bgcolor: "#059669" },
                                    }}
                                >
                                    {isSubmittingChallenge ? "Applying..." : "Apply Override Immediately"}
                                </Button>
                            </>
                        ) : (
                            <Button
                                variant="contained"
                                disabled={!challengeReason.trim() || isSubmittingChallenge}
                                onClick={() => handleSubmitSeverityChallenge(false)}
                                sx={{ bgcolor: "#2563eb", textTransform: "none", fontWeight: 600, "&:hover": { bgcolor: "#1d4ed8" } }}
                            >
                                {isSubmittingChallenge ? "Submitting..." : "Submit Severity Challenge"}
                            </Button>
                        )}
                    </Box>
                </DialogActions>
            </Dialog>

            {/* ══════════════════════════════════════════════════════════════════
                MODAL: ENTITY VERIFICATION & AUDIT HISTORY
            ══════════════════════════════════════════════════════════════════ */}
            <Dialog
                open={historyDialogOpen}
                onClose={() => setHistoryDialogOpen(false)}
                maxWidth="md"
                fullWidth
                slotProps={{
                    paper: {
                        sx: {
                            bgcolor: "#0A1128",
                            border: "1px solid rgba(59, 130, 246, 0.35)",
                            borderRadius: 2.5,
                            color: "#ffffff",
                        },
                    },
                }}
            >
                <DialogTitle sx={{ p: 2.5, borderBottom: "1px solid rgba(59, 130, 246, 0.2)", bgcolor: "rgba(15, 26, 46, 0.9)" }}>
                    <Box sx={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                        <Box sx={{ display: "flex", alignItems: "center", gap: 1.5 }}>
                            <History sx={{ fontSize: 24, color: "#60a5fa" }} />
                            <Box>
                                <Typography sx={{ fontWeight: 700, fontSize: "1.05rem", color: "#ffffff" }}>
                                    Verification & Audit History: {selectedHistoryEntity}
                                </Typography>
                                <Typography sx={{ fontSize: "0.75rem", color: "#94a3b8" }}>
                                    Chronological audit records, user corrections, and administrator verification decisions.
                                </Typography>
                            </Box>
                        </Box>
                        <IconButton size="small" onClick={() => setHistoryDialogOpen(false)} sx={{ color: "#94a3b8" }}>
                            <Close sx={{ fontSize: 18 }} />
                        </IconButton>
                    </Box>
                </DialogTitle>

                <DialogContent sx={{ p: 2.5, display: "flex", flexDirection: "column", gap: 2 }}>
                    {loadingHistory ? (
                        <Box sx={{ py: 6, display: "flex", justifyContent: "center" }}>
                            <CircularProgress size={32} sx={{ color: "#3b82f6" }} />
                        </Box>
                    ) : historyList.length === 0 ? (
                        <Box sx={{ py: 6, textAlign: "center", color: "#64748b" }}>
                            <CheckCircle sx={{ fontSize: 40, color: "#3b82f6", mb: 1, opacity: 0.8 }} />
                            <Typography sx={{ color: "#ffffff", fontWeight: 600 }}>
                                No Manual Audit Records
                            </Typography>
                            <Typography sx={{ fontSize: "0.82rem", color: "#94a3b8", maxWidth: 450, mx: "auto", mt: 0.5 }}>
                                Entity &apos;{selectedHistoryEntity}&apos; has not had any manual corrections or override challenges recorded. Its current taxonomy and threat scores are generated automatically by the inference engine.
                            </Typography>
                        </Box>
                    ) : (
                        <Box sx={{ display: "flex", flexDirection: "column", gap: 1.75, mt: 1 }}>
                            {historyList.map((rec) => {
                                const isApproved = rec.status === "corrected" || rec.status === "approved_removed" || rec.status === "approved_override";
                                const isPending = rec.status === "pending";

                                return (
                                    <Box
                                        key={rec.id}
                                        sx={{
                                            p: 2,
                                            borderRadius: 2,
                                            bgcolor: "rgba(10, 17, 40, 0.75)",
                                            border: `1px solid ${isApproved ? "rgba(16, 185, 129, 0.35)" : (isPending ? "rgba(234, 179, 8, 0.35)" : "rgba(239, 68, 68, 0.35)")}`,
                                            display: "flex",
                                            flexDirection: "column",
                                            gap: 1.25,
                                        }}
                                    >
                                        {/* Status & Timestamp Header */}
                                        <Box sx={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 1 }}>
                                            <Box sx={{ display: "flex", alignItems: "center", gap: 1 }}>
                                                <Chip
                                                    label={
                                                        rec.status === "corrected"
                                                            ? "Verified & Corrected by Admin"
                                                            : (rec.status === "approved_override"
                                                                ? "Verified Severity Override by Admin"
                                                                : (rec.status === "approved_removed"
                                                                    ? "Verified Removal by Admin"
                                                                    : (rec.status === "pending"
                                                                        ? "Pending Administrator Review"
                                                                        : "Rejected / Dismissed")))
                                                    }
                                                    size="small"
                                                    sx={{
                                                        fontSize: "0.72rem",
                                                        fontWeight: 700,
                                                        bgcolor: isApproved ? "rgba(16, 185, 129, 0.15)" : (isPending ? "rgba(234, 179, 8, 0.15)" : "rgba(239, 68, 68, 0.15)"),
                                                        color: isApproved ? "#34d399" : (isPending ? "#facc15" : "#f87171"),
                                                        border: `1px solid ${isApproved ? "rgba(16, 185, 129, 0.4)" : (isPending ? "rgba(234, 179, 8, 0.4)" : "rgba(239, 68, 68, 0.4)")}`,
                                                    }}
                                                />
                                                <Chip
                                                    label={rec.feedback_type.replace(/_/g, " ")}
                                                    size="small"
                                                    sx={{ fontSize: "0.68rem", bgcolor: "rgba(59, 130, 246, 0.15)", color: "#93c5fd" }}
                                                />
                                            </Box>
                                            <Typography sx={{ fontSize: "0.72rem", color: "#94a3b8" }}>
                                                Logged: {formatDateTime(rec.created_at, "utc")}
                                            </Typography>
                                        </Box>

                                        {/* Submission details */}
                                        <Box sx={{ bgcolor: "rgba(15, 26, 46, 0.6)", p: 1.5, borderRadius: 1.5, border: "1px solid rgba(255, 255, 255, 0.05)" }}>
                                            <Typography sx={{ fontSize: "0.75rem", color: "#94a3b8" }}>
                                                Submitted by: <strong style={{ color: "#60a5fa" }}>@{rec.reported_by}</strong>
                                            </Typography>
                                            <Typography sx={{ fontSize: "0.8rem", color: "#e2e8f0", mt: 0.5, fontStyle: "italic" }}>
                                                &quot;{rec.user_comment || "No detailed justification comment provided."}&quot;
                                            </Typography>
                                            {rec.corrected_category && (
                                                <Box sx={{ mt: 1, display: "flex", alignItems: "center", gap: 1, flexWrap: "wrap" }}>
                                                    <Typography sx={{ fontSize: "0.72rem", color: "#94a3b8" }}>Target Category:</Typography>
                                                    <Chip
                                                        label={`${rec.corrected_category} / ${rec.corrected_subcategory || "General"}`}
                                                        size="small"
                                                        sx={{ bgcolor: "rgba(34, 197, 94, 0.15)", color: "#86efac", fontSize: "0.7rem", height: 20, fontWeight: 700 }}
                                                    />
                                                </Box>
                                            )}
                                        </Box>

                                        {/* Admin Decision & Notes */}
                                        {rec.reviewed_at ? (
                                            <Box sx={{ bgcolor: "rgba(16, 185, 129, 0.08)", p: 1.5, borderRadius: 1.5, border: "1px solid rgba(16, 185, 129, 0.25)" }}>
                                                <Box sx={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 1 }}>
                                                    <Typography sx={{ fontSize: "0.74rem", color: "#34d399", fontWeight: 700 }}>
                                                        ADMINISTRATIVE RESOLUTION by @{rec.reviewed_by || "admin"}
                                                    </Typography>
                                                    <Typography sx={{ fontSize: "0.7rem", color: "#94a3b8" }}>
                                                        {formatDateTime(rec.reviewed_at, "utc")}
                                                    </Typography>
                                                </Box>
                                                <Typography sx={{ fontSize: "0.78rem", color: "#cbd5e1", mt: 0.5 }}>
                                                    Admin Notes: {rec.admin_notes || "Approved without additional notes."}
                                                </Typography>
                                            </Box>
                                        ) : (
                                            <Box sx={{ bgcolor: "rgba(234, 179, 8, 0.08)", p: 1, borderRadius: 1.5, border: "1px solid rgba(234, 179, 8, 0.2)" }}>
                                                <Typography sx={{ fontSize: "0.74rem", color: "#facc15" }}>
                                                    Awaiting review by authorized administrator.
                                                </Typography>
                                            </Box>
                                        )}
                                    </Box>
                                );
                            })}
                        </Box>
                    )}
                </DialogContent>

                <DialogActions sx={{ p: 2, borderTop: "1px solid rgba(59, 130, 246, 0.2)" }}>
                    <Button
                        variant="contained"
                        onClick={() => setHistoryDialogOpen(false)}
                        sx={{ bgcolor: "#2563eb", textTransform: "none", fontSize: "0.82rem", fontWeight: 600, "&:hover": { bgcolor: "#1d4ed8" } }}
                    >
                        Close History
                    </Button>
                </DialogActions>
            </Dialog>

            {/* ══════════════════════════════════════════════════════════════════
                MODAL: DRILLDOWN TELEMETRY POSTS (EXPLORE & INVESTIGATION)
            ══════════════════════════════════════════════════════════════════ */}
            <DrilldownModal
                open={drilldownModalState.open}
                onClose={() => setDrilldownModalState((prev) => ({ ...prev, open: false }))}
                view={drilldownModalState.view}
                drillKey={drilldownModalState.drillKey}
                title={drilldownModalState.title}
                fromDate={fromDate}
                toDate={toDate}
                sentiment={drilldownModalState.sentiment}
            />
        </Box>
    );
}
