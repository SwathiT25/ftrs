import api from "./api";

export interface PlatformInfo {
    key?: string;
    table: string;
    tables?: string[];
    label: string;
    icon: string;
    count: number;
    handle_label?: string;
    keyword_label?: string;
    channel_label?: string;
    has_handle: boolean;
    has_keyword: boolean;
    has_channel: boolean;
    has_language?: boolean;
    has_number?: boolean;
    has_time?: boolean;
    extra_cols?: string[];
    is_dynamic?: boolean;
}

export interface TruecallerNumberOption {
    value: string;
    e164?: string | null;
    input_number?: string | null;
    caller_name?: string | null;
    country_name?: string | null;
    carrier?: string | null;
    label: string;
}

export interface PlatformOptions {
    channels: string[];
    keywords: string[];
    handles: string[];
    languages: { code: string; name: string }[];
    numbers?: TruecallerNumberOption[];
    has_channels: boolean;
    has_keywords: boolean;
    has_handles: boolean;
    has_languages?: boolean;
    has_numbers?: boolean;
}

export interface PostItem {
    _id: string | number;
    _table: string;
    _platform_label: string;
    _platform_icon: string;
    _author?: string | null;
    _channel?: string | null;
    _keyword?: string | null;
    _time?: string | null;
    _url?: string | null;
    language?: string | null;
    detected_language?: string | null;
    _text_0?: string | null;
    _text_1?: string | null;
    _translated_0?: string | null;
    _translated_1?: string | null;
    _likes?: number;
    _shares?: number;
    _comments?: number;
    _views?: number;
    _extra?: Record<string, any> | null;
    [key: string]: any;
}

export interface PostViewerQueryRequest {
    tables?: string[];
    handles?: string[];
    keywords?: string[];
    channels?: string[];
    languages?: string[];
    numbers?: string[];
    search?: string;
    from_date?: string;
    to_date?: string;
    page?: number;
    page_size?: number;
}

export interface PostViewerQueryResponse {
    posts: PostItem[];
    page: number;
    page_size: number;
    total_rows: number;
    total_pages: number;
}

export async function getPlatforms(refresh = false): Promise<{ platforms: PlatformInfo[]; total_posts: number }> {
    const res = await api.get("/api/post-viewer/platforms", {
        params: { refresh },
    });
    return res.data;
}

export async function getOptions(tables?: string[], refresh = false): Promise<PlatformOptions> {
    const params: Record<string, any> = { refresh };
    if (tables && tables.length > 0) {
        params.tables = tables.join(",");
    }
    const res = await api.get("/api/post-viewer/options", { params });
    return res.data;
}

export async function queryPosts(req: PostViewerQueryRequest): Promise<PostViewerQueryResponse> {
    const res = await api.post("/api/post-viewer/query", req);
    return res.data;
}

export async function updateTranslation(
    table: string,
    postId: string | number,
    field: string,
    newText: string
): Promise<{ status: string; message: string }> {
    const res = await api.post("/api/post-viewer/translation", {
        table,
        post_id: postId,
        field,
        new_text: newText,
    });
    return res.data;
}

export interface PostCommentItem {
    id?: string | null;
    author?: string | null;
    text: string;
    translated_text?: string | null;
    likes?: number;
    published_at?: string | null;
    is_reply?: boolean;
    parent_id?: string | null;
    reply_count?: number;
    replies?: PostCommentItem[];
}

export interface PostCommentsResponse {
    total: number;
    items: PostCommentItem[];
}

export async function getPostComments(
    table: string,
    postId: string | number,
    limit = 50,
    offset = 0
): Promise<PostCommentsResponse> {
    const res = await api.get("/api/post-viewer/comments", {
        params: { table, post_id: String(postId), limit, offset },
    });
    return res.data;
}

export async function getYoutubeTranscript(
    postId: string | number
): Promise<{ available: boolean; transcript_text: string; language?: string | null; word_count?: number }> {
    const res = await api.get("/api/post-viewer/transcript", { params: { post_id: String(postId) } });
    return res.data;
}
