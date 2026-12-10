import api from "./api";

export interface TrendingTopicItem {
    topic_id: string;
    topic: string;
    posts: number;
    prev_posts: number;
    growth: number | null;
    growth_pct: number | null;
    emergence: number;
    min_q: number;
    alert_days: number;
    burst_days: number;
    momentum: number;
    platforms: number;
    top_platform: string;
    top_share: number;
    stage: string;
    trending_score: number;
}

export interface WhyTrendingItem {
    rank: number;
    topic: string;
    stage: string;
    bullets: string[];
}

export interface TrendingResponse {
    topics: TrendingTopicItem[];
    total_topics: number;
    why_trending: WhyTrendingItem[];
    date_window: {
        from: string;
        to: string;
        prev_from: string;
        prev_to: string;
        num_days: number;
    };
    grain: string;
}

export interface TrendSearchPost {
    post_uid: string;
    platform: string;
    native_id: string;
    posted_at: string | null;
    tone_score: number;
    virality_percentile: number;
    is_viral: boolean;
    topic: string;
    subtopic: string;
}

export interface SearchTrendResponse {
    query: string;
    total_matches: number;
    platform_totals: Record<string, number>;
    timeline: Array<{ day: string; platforms: Record<string, number>; total: number }>;
    sample_posts: TrendSearchPost[];
}

export interface BreakoutGroup {
    topic: string;
    theme?: string;
    platform: string;
    posts: number;
    n_rated: number;
    virality_pct: number;
    engagement: number;
}

export interface ViralPostItem {
    rank: number;
    post_uid: string;
    platform: string;
    native_id: string;
    posted_at: string | null;
    author_name?: string;
    text?: string;
    translated_text?: string;
    url?: string;
    views?: number | null;
    likes?: number | null;
    comments?: number | null;
    shares?: number | null;
    engagement: number;
    is_retweet?: boolean;
    tone_score: number;
    virality_percentile: number;
    virality_pct_display: string;
    attention_mult: number;
    attention_mult_display: string;
    is_viral: boolean;
    topic: string;
    subtopic: string;
}

export interface ViralResponse {
    breakout_groups: BreakoutGroup[];
    posts: ViralPostItem[];
    with_views?: ViralPostItem[];
    without_views?: ViralPostItem[];
    by_virality?: ViralPostItem[];
    total_breakouts: number;
    total_posts: number;
    rank_by?: string;
    order: string;
    floor: string;
    threshold: string;
}

export interface SpreadStoryItem {
    rank: number;
    id: string;
    snippet: string;
    n_platforms: number;
    platforms: string[];
    origin_platform: string;
    first_seen: string | null;
    spread_duration_hours: number;
    spread_display: string;
    posts_count: number;
    views: number;
    engagement: number;
    confidence: string;
    same_publisher: boolean;
    publisher_label: string | null;
}

export interface SpreadResponse {
    sub_type: string;
    stories: SpreadStoryItem[];
    total_stories: number;
    hide_same_publisher: boolean;
}

export interface PlatformSentimentItem {
    platform: string;
    total_posts: number;
    scored_posts: number;
    pos_pct: number;
    neu_pct: number;
    neg_pct: number;
    nss: number;
    mean_tone: number;
}

export interface ThemeSentimentItem {
    theme: string;
    total_posts: number;
    scored_posts: number;
    pos_pct: number;
    neu_pct: number;
    neg_pct: number;
    nss?: number;
    mean_tone: number;
}

export interface ToneDropItem {
    day: string;
    topic: string;
    platform: string;
    tone: number;
    posts: number;
}

export interface AudiencePlatformItem {
    platform: string;
    layer: string;
    posts: number;
    scored_comments: number;
    pos_pct: number;
    neu_pct: number;
    neg_pct: number;
    net_sentiment: number;
    mean_tone: number;
    gap: number;
}

export interface TopSentimentPost {
    post_uid: string;
    platform: string;
    native_id: string;
    author_name: string;
    text: string;
    translated_text?: string;
    url: string;
    tone_score: number;
    posted_at: string | null;
    topic: string;
    subtopic: string;
    sentiment_reason: string;
    is_reply?: boolean;
}

export interface SentimentResponse {
    view_type: "post" | "aud";
    by_platform?: PlatformSentimentItem[];
    by_theme?: ThemeSentimentItem[];
    tone_drops?: ToneDropItem[];
    summary?: {
        total_comments_analyzed: number;
        average_sentiment_gap: number;
        aligned_share: string;
        divergent_negative_share: string;
        divergent_positive_share: string;
    };
    platforms_data?: AudiencePlatformItem[];
    top_posts?: {
        positive: TopSentimentPost[];
        neutral: TopSentimentPost[];
        negative: TopSentimentPost[];
    };
}

export interface DrilldownPost {
    post_uid: string;
    platform: string;
    native_id: string;
    posted_at: string | null;
    author_name?: string;
    text?: string;
    translated_text?: string;
    url?: string;
    views?: number | null;
    likes?: number | null;
    comments?: number | null;
    shares?: number | null;
    tone_score: number;
    virality_percentile: number;
    is_viral: boolean;
    engagement: number;
    topic: string;
    subtopic: string;
}

export interface DrilldownResponse {
    view: string;
    key: string;
    total_returned: number;
    posts: DrilldownPost[];
}

export const fetchTrendingTopics = async (params: {
    from_date?: string;
    to_date?: string;
    platforms?: string;
    grain?: string;
    theme?: string;
    subtopic?: string;
    min_platforms?: number;
    limit?: number;
    refresh?: boolean;
}): Promise<TrendingResponse> => {
    const res = await api.get<TrendingResponse>("/social-analytics/trending", { params });
    return res.data;
};

export const searchTopicTrend = async (params: {
    q: string;
    from_date?: string;
    to_date?: string;
    platforms?: string;
    limit?: number;
}): Promise<SearchTrendResponse> => {
    const res = await api.get<SearchTrendResponse>("/social-analytics/trending/search", { params });
    return res.data;
};

export const fetchViralPosts = async (params: {
    from_date?: string;
    to_date?: string;
    platforms?: string;
    theme?: string;
    subtopic?: string;
    include_not_relevant?: boolean;
    include_needs_review?: boolean;
    rank_by?: string;
    order?: string;
    floor?: string;
    threshold?: string;
    retweets?: string;
    per_platform?: number;
    q?: string;
    limit?: number;
    refresh?: boolean;
}): Promise<ViralResponse> => {
    const res = await api.get<ViralResponse>("/social-analytics/viral", { params });
    return res.data;
};

export const fetchCrossPlatformSpread = async (params: {
    from_date?: string;
    to_date?: string;
    platforms?: string;
    sub_type?: string;
    hide_same_publisher?: boolean;
    limit?: number;
    refresh?: boolean;
}): Promise<SpreadResponse> => {
    const res = await api.get<SpreadResponse>("/social-analytics/spread", { params });
    return res.data;
};

export const fetchSentimentAudience = async (params: {
    from_date?: string;
    to_date?: string;
    platforms?: string;
    theme?: string;
    subtopic?: string;
    search?: string;
    view_type?: string;
    min_scored?: number;
    refresh?: boolean;
}): Promise<SentimentResponse> => {
    const res = await api.get<SentimentResponse>("/social-analytics/sentiment", { params });
    return res.data;
};

export const fetchDrilldownPosts = async (params: {
    view: string;
    key: string;
    from_date?: string;
    to_date?: string;
    platform?: string;
    sentiment?: string;
    limit?: number;
    offset?: number;
}): Promise<DrilldownResponse> => {
    const res = await api.get<DrilldownResponse>("/social-analytics/drill", { params });
    return res.data;
};
