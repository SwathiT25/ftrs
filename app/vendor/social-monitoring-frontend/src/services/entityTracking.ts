import api from "./api";

export interface SubcategoryMeta {
    key: string;
    label: string;
}

export interface CategoryMeta {
    key: string;
    label: string;
    icon: string;
    description: string;
    subcategories: SubcategoryMeta[];
}

export interface EntityTaxonomyResponse {
    categories: CategoryMeta[];
}

export interface TrackedEntity {
    name: string;
    category?: string;
    category_label?: string;
    subcategory: string;
    subcategory_label: string;
    mentions: number;
    confidence: number;
    confidence_pct: number;
    platforms: string[];
    is_verified?: boolean;
    verified_by?: string;
    verified_at?: string;
}

export interface CategoryOverview {
    key: string;
    label: string;
    icon: string;
    description: string;
    unique_entities: number;
    total_mentions: number;
    top_entities: TrackedEntity[];
}

export interface EntityOverviewResponse {
    categories: {
        PERSON: CategoryOverview;
        LOCATION: CategoryOverview;
        ORGANIZATION: CategoryOverview;
        EVENT: CategoryOverview;
        [key: string]: CategoryOverview;
    };
    total_unique_entities: number;
    total_tracked_mentions: number;
    active_platforms?: number;
    limit_applied: number;
}

export interface EntitySearchRequest {
    category?: string;
    subcategory?: string;
    search?: string;
    from_date?: string;
    to_date?: string;
    platforms?: string[];
    page?: number;
    page_size?: number;
}

export interface EntitySearchResponse {
    items: TrackedEntity[];
    total: number;
    total_mentions: number;
    active_platforms?: number;
    page: number;
    page_size: number;
    total_pages: number;
}

export interface EntityPostItem {
    id: string;
    platform: string;
    platform_label: string;
    platform_icon: string;
    author: string;
    text: string;
    translated_text: string;
    posted_at?: string | null;
    url?: string | null;
    threat_eval?: EntityThreatEval;
}

export interface EntityThreatRubric {
    intent: number;
    specificity: number;
    imminence: number;
    capability: number;
}

export interface EntityThreatEval {
    score: number;
    posture: "CRITICAL" | "HIGH" | "MEDIUM" | "LOW";
    role: "TARGET" | "SPEAKER" | "SUBJECT";
    stance: "HOSTILE" | "CRITICAL" | "NEUTRAL" | "DEFENSIVE";
    threat_class: string;
    threat_name: string;
    overrule_applied: string | null;
    explanation: string;
    rubric: EntityThreatRubric;
}

export interface EntityRiskProfile {
    entity_name: string;
    category: string;
    subcategory: string;
    has_posts: boolean;
    risk_score: number;
    posture: "CRITICAL" | "HIGH" | "MEDIUM" | "LOW" | "AWAITING_INGESTION";
    threat_class: string;
    threat_name: string;
    role: "TARGET" | "SPEAKER" | "SUBJECT";
    stance: "HOSTILE" | "CRITICAL" | "NEUTRAL" | "DEFENSIVE";
    confidence: number;
    overrule_applied: string | null;
    explanation: string;
    rubric: EntityThreatRubric;
    analyzed_posts_count: number;
    critical_count: number;
    high_count: number;
    top_posts: EntityPostItem[];
}

export interface RiskFeedItem {
    id: number;
    entity_name: string;
    category: string;
    subcategory: string;
    severity: "CRITICAL" | "HIGH" | "MEDIUM" | "LOW";
    risk_score: number;
    confidence: number;
    role: "TARGET" | "SPEAKER" | "SUBJECT";
    threat_class: string;
    threat_name: string;
    explanation: string;
    rubric: EntityThreatRubric;
    mention_count: number;
    critical_count: number;
    high_count: number;
    window_days: number;
    calculated_at: string;
    valid_until: string;
    is_overridden: boolean;
    override_severity?: string | null;
    override_status?: string | null;
    override_proposed_by?: string | null;
    override_reason?: string | null;
    override_reviewed_by?: string | null;
    override_reviewed_at?: string | null;
    is_verified?: boolean;
    verified_by?: string | null;
    verified_at?: string | null;
    reported_by?: string | null;
}

export interface RiskFeedResponse {
    items: RiskFeedItem[];
    total: number;
    page: number;
    page_size: number;
    total_pages: number;
    counts: {
        critical: number;
        high: number;
        medium: number;
        total_risk: number;
    };
    window_days: number;
    from_date?: string;
    to_date?: string;
}

export interface WatchlistEntity {
    id: number;
    entity_name: string;
    category: string;
    subcategory: string;
    notes: string;
    is_custom: boolean;
    created_at: string;
    total_mentions: number;
    avg_confidence: number;
    platforms: string[];
    last_seen: string | null;
    has_posts: boolean;
    risk_profile: EntityRiskProfile;
}

export interface AdminQualityReport {
    id: number;
    entity_name: string;
    category: string;
    subcategory: string;
    platform: string | null;
    post_id: string | null;
    reported_by: string;
    feedback_type: string;
    user_comment: string;
    status: "pending" | "approved_removed" | "corrected" | "rejected";
    admin_notes: string | null;
    is_suppressed: boolean;
    created_at: string;
    reviewed_at: string | null;
    reviewed_by: string | null;
    corrected_category?: string | null;
    corrected_subcategory?: string | null;
    corrected_entity_name?: string | null;
}

export interface EntityPostsResponse {
    entity_name: string;
    posts: EntityPostItem[];
    count: number;
}

export async function getTaxonomy(): Promise<EntityTaxonomyResponse> {
    const res = await api.get("/api/entity-tracking/taxonomy");
    return res.data;
}

export async function getEntityOverview(params?: {
    from_date?: string;
    to_date?: string;
    platforms?: string[];
    limit?: number;
    refresh?: boolean;
}): Promise<EntityOverviewResponse> {
    const queryParams: Record<string, any> = {};
    if (params?.from_date) queryParams.from_date = params.from_date;
    if (params?.to_date) queryParams.to_date = params.to_date;
    if (params?.platforms && params.platforms.length > 0) {
        queryParams.platforms = params.platforms.join(",");
    }
    if (params?.limit) queryParams.limit = params.limit;
    if (params?.refresh) queryParams.refresh = true;

    const res = await api.get("/api/entity-tracking/overview", { params: queryParams });
    return res.data;
}

export async function queryEntities(req: EntitySearchRequest): Promise<EntitySearchResponse> {
    const res = await api.post("/api/entity-tracking/query", req);
    return res.data;
}

export async function getEntityPosts(entity: string, platform?: string, limit = 15): Promise<EntityPostsResponse> {
    const params: Record<string, any> = { entity, limit };
    if (platform) params.platform = platform;
    const res = await api.get("/api/entity-tracking/posts", { params });
    return res.data;
}

export async function getEntityRiskProfile(
    entity: string,
    category?: string,
    subcategory?: string
): Promise<EntityRiskProfile> {
    const params: Record<string, any> = { entity };
    if (category) params.category = category;
    if (subcategory) params.subcategory = subcategory;
    const res = await api.get("/api/entity-tracking/risk-profile", { params });
    return res.data;
}

export async function getRiskFeed(params?: {
    category?: string;
    severity?: string;
    search?: string;
    window_days?: number;
    from_date?: string;
    to_date?: string;
    page?: number;
    page_size?: number;
    refresh?: boolean;
}): Promise<RiskFeedResponse> {
    const res = await api.get("/api/entity-tracking/risk-feed", { params });
    return res.data;
}

export async function challengeEntitySeverity(data: {
    entity_name: string;
    proposed_severity: string;
    reason: string;
    category?: string;
    user_id?: string;
    apply_immediately?: boolean;
}): Promise<any> {
    const res = await api.post("/api/entity-tracking/risk-challenge", data);
    return res.data;
}

export async function getWatchlist(userId: string = "analyst"): Promise<WatchlistEntity[]> {
    const res = await api.get("/api/entity-tracking/watchlist", { params: { user_id: userId } });
    return res.data;
}

export async function addToWatchlist(data: {
    entity_name: string;
    category?: string;
    subcategory?: string;
    notes?: string;
    is_custom?: boolean;
    user_id?: string;
}): Promise<any> {
    const res = await api.post("/api/entity-tracking/watchlist", data);
    return res.data;
}

export async function removeFromWatchlist(entityName: string, userId = "analyst"): Promise<any> {
    const res = await api.delete(`/api/entity-tracking/watchlist/${encodeURIComponent(entityName)}`, {
        params: { user_id: userId },
    });
    return res.data;
}

export async function submitEntityFeedback(data: {
    entity_name: string;
    feedback_type: string;
    user_comment?: string;
    category?: string;
    subcategory?: string;
    platform?: string;
    post_id?: string;
    reported_by?: string;
    corrected_category?: string;
    corrected_subcategory?: string;
    apply_immediately?: boolean;
}): Promise<any> {
    const res = await api.post("/api/entity-tracking/feedback", data);
    return res.data;
}

export async function getAdminReports(status?: string, limit = 50): Promise<AdminQualityReport[]> {
    const params: Record<string, any> = { limit };
    if (status) params.status = status;
    const res = await api.get("/api/entity-tracking/admin/reports", { params });
    return res.data;
}

export async function reviewAdminReport(data: {
    report_id: number;
    action: string;
    admin_notes?: string;
    corrected_entity_name?: string;
    corrected_category?: string;
    corrected_subcategory?: string;
    reviewed_by?: string;
}): Promise<any> {
    const res = await api.post("/api/entity-tracking/admin/review", data);
    return res.data;
}

export interface EntityVerificationHistoryItem {
    id: number;
    entity_name: string;
    category: string;
    subcategory: string;
    platform: string | null;
    post_id: string | null;
    reported_by: string;
    feedback_type: string;
    user_comment: string;
    status: "pending" | "approved_removed" | "corrected" | "approved_override" | "rejected";
    admin_notes: string | null;
    is_suppressed: boolean;
    created_at: string;
    reviewed_at: string | null;
    reviewed_by: string | null;
    corrected_category?: string | null;
    corrected_subcategory?: string | null;
    corrected_entity_name?: string | null;
}

export interface EntityHistoryResponse {
    entity_name: string;
    history: EntityVerificationHistoryItem[];
}

export async function getEntityHistory(entityName: string): Promise<EntityHistoryResponse> {
    const res = await api.get(`/api/entity-tracking/history/${encodeURIComponent(entityName)}`);
    return res.data;
}
