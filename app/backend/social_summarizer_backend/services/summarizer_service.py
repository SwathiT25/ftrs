"""Core search + LLM-summarization engine for the Social Media Summarizer.

Ported from the standalone `sm_summarizer/summarizer_service.py` (the
"Social Media Insights" app). The query-building, relevance-filtering and
prompt logic are unchanged; only configuration became environment-driven:
the database and the LLM endpoint come from this platform's DB_HOST/PORT/USER/
PASSWORD/NAME (filled from PG_* by env_aliases) and LLM_BASE/LLM_MODEL. There are
no fallback values: a missing key raises ConfigError where it is used, never a
silent connection to a hardcoded host (CLAUDE.md "No production defaults").
"""

import logging
import os
import re
from datetime import datetime, timedelta

import psycopg2
from concurrent.futures import ThreadPoolExecutor
from openai import OpenAI

logger = logging.getLogger("backend.social_summarizer.summarizer_service")

class ConfigError(RuntimeError):
    """A required setting is missing from the environment."""


def _require(name: str) -> str:
    value = (os.environ.get(name) or "").strip()
    if not value:
        raise ConfigError(f"{name} is not set (backend/.env); the Social Summarizer has no default for it")
    return value


_client = None


def _llm():
    """(client, model), built on first use: an OpenAI client with no base_url would call api.openai.com."""
    global _client
    if _client is None:
        _client = OpenAI(api_key=os.environ.get("LLM_API_KEY") or "sk-no-key-required", base_url=_require("LLM_BASE"))
    return _client, _require("LLM_MODEL")

# The 14 platforms _build_platform_query knows how to query -- kept here as the single
# source of truth for request validation (schemas/summarizer.py) and the /handles listing
# endpoint; the frontend's PlatformHandlePicker mirrors this same list for its tabs.
SUPPORTED_PLATFORMS = [
    "twitter", "instagram", "linkedin", "reddit", "youtube", "facebook", "mastodon",
    "whatsapp", "telegram", "pinterest", "snapchat", "truthsocial", "tiktok", "baidu",
]

# Social media DB (shaktidb_social) -- same database/instance the platform's own
# DB_* / PG_* keys in backend/.env already point at for socialmon_backend.
def db_config() -> dict:
    """psycopg2 connect kwargs, read at use (never at import, CLAUDE.md quirk #11)."""
    return {
        "host": _require("DB_HOST"),
        "database": _require("DB_NAME"),
        "user": _require("DB_USER"),
        "password": _require("DB_PASSWORD"),
        "port": _require("DB_PORT"),
        "connect_timeout": 10,
    }

# Table and columns per platform. `pk` identifies a row across the two retrieval lanes; `translation`
# is the pipeline's English translation, searched and shown next to the original; `indexed` marks the
# ten tables the OpenSearch `social-posts` index holds (services/retrieval.py). Reddit's text is
# title + body: `body` alone is empty on most rows, which dropped 241 of 241 Reddit matches in a
# 90-day test on 2026-10-28.
PLATFORM_MAP = {
    "twitter":     {"table": "twitter_posts",     "pk": "id",       "handle_col": "author_username",  "text_col": "text",          "translation": "translated_text",       "kw_cols": ["keyword"],                  "date_col": "posted_at",          "url_col": "post_url",      "indexed": True},
    "instagram":   {"table": "instagram_posts",   "pk": "id",       "handle_col": "user_name",        "text_col": "caption",       "translation": "translated_caption",    "kw_cols": ["keyword"],                  "date_col": "posted_at",          "url_col": "post_url",      "indexed": True},
    "linkedin":    {"table": "linkedin_posts",    "pk": "id",       "handle_col": "author_page",      "text_col": "main_text",     "translation": "translated_main_text",  "kw_cols": ["keyword"],                  "date_col": "posted_at",          "url_col": "post_url",      "indexed": True},
    "reddit":      {"table": "reddit_posts",      "pk": "id",       "handle_col": "author",           "text_col": "btrim(COALESCE(title, '') || E'\\n' || COALESCE(body, ''))", "translation": "NULLIF(btrim(COALESCE(translated_title, '') || E'\\n' || COALESCE(translated_body, '')), '')", "kw_cols": ["keyword"], "date_col": "posted_at", "url_col": "url", "indexed": True},
    "youtube":     {"table": "youtube_videos",    "pk": "video_id", "handle_col": "channel_name",     "text_col": "COALESCE(video_title || E': ' || video_description, video_description, video_title)", "translation": "COALESCE(translated_video_title || E': ' || translated_video_description, translated_video_description, translated_video_title)", "kw_cols": [], "date_col": "video_published_at", "url_col": "video_url", "indexed": True},
    "facebook":    {"table": "facebook_posts",    "pk": "id",       "handle_col": "author_name",      "text_col": "post_text",     "translation": "translated_post_text",  "kw_cols": ["keywords"],                 "date_col": "posted_time",        "url_col": "url",           "indexed": True},
    "mastodon":    {"table": "mastodon_posts",    "pk": "id",       "handle_col": "account_acct",     "text_col": "content_text",  "translation": "translated_content_text", "kw_cols": ["matched_hashtag"],        "date_col": "created_at",         "url_col": "url",           "indexed": False},
    "whatsapp":    {"table": "whatsapp_posts",    "pk": "id",       "handle_col": "channel_id",       "text_col": "text",          "translation": "translated_text",       "kw_cols": [],                           "date_col": "scraped_at",         "url_col": "external_link", "indexed": False},
    "telegram":    {"table": "telegram_posts",    "pk": "id",       "handle_col": "channel_name",     "text_col": "text",          "translation": "translated_text",       "kw_cols": [],                           "date_col": "posted_at",          "url_col": "post_url",      "indexed": True},
    "pinterest":   {"table": "pinterest_posts",   "pk": "id",       "handle_col": "creator_username", "text_col": "description",   "translation": "translated_description", "kw_cols": ["keyword"],                 "date_col": "scraped_at",         "url_col": "pin_url",       "indexed": True},
    "snapchat":    {"table": "snapchat_posts",    "pk": "id",       "handle_col": "creator",          "text_col": "caption",       "translation": "translated_caption",    "kw_cols": ["keyword", "search_term"],   "date_col": "posted_at",          "url_col": "spotlight_url", "indexed": True},
    "truthsocial": {"table": "truthsocial_posts", "pk": "post_id",  "handle_col": "author_handle",    "text_col": "text_plain",    "translation": "translated_text_plain", "kw_cols": ["topic", "matched_variant"], "date_col": "created_at",         "url_col": "url",           "indexed": False},
    "tiktok":      {"table": "tiktok_posts",      "pk": "post_id",  "handle_col": "author_username",  "text_col": "\"desc\"",      "translation": "translated_desc",       "kw_cols": ["keyword"],                  "date_col": "create_time_local",  "url_col": "video_url",     "indexed": False},
    "baidu":       {"table": "baidu_tieba_posts", "pk": "id",       "handle_col": "author_name",      "text_col": "content",       "translation": "translated_content",    "kw_cols": ["keyword_used", "title"],    "date_col": "posted_time",        "url_col": "post_url",      "indexed": False},
}


def _strip_handle(value) -> str:
    """'@name' / 'u/name' -> 'name'. str.lstrip('u/') strips characters, not a prefix: it turned
    '@usman_ali' into 'sman_ali'."""
    h = str(value or "").strip()
    h = h[1:] if h.startswith("@") else h
    h = h[2:] if h.lower().startswith("u/") else h
    return h.strip().lower()


def split_terms(keyword, handles) -> tuple[list[str], set[str]]:
    """(keyword phrases, handles): comma-separated keywords, with '@x' / 'u/x' entries moved to handles."""
    items = keyword if isinstance(keyword, list) else [p for p in str(keyword or "").split(",")]
    phrases: list[str] = []
    found = {_strip_handle(h) for h in (handles or [])}
    for item in items:
        s = str(item).strip()
        if not s:
            continue
        if s.startswith("@") or s.lower().startswith("u/"):
            found.add(_strip_handle(s))
        elif s not in phrases:
            phrases.append(s)
    return phrases, {h for h in found if h}


def _escape_like(s: str) -> str:
    """Escapes SQL LIKE wildcards % and _ so user input matches literally."""
    return str(s).replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')

def _clean_alpha(s: str) -> str:
    """Extracts lowercase alphanumeric characters for fuzzy author matching."""
    return re.sub(r'[^a-zA-Z0-9]', '', str(s)).lower()

def _normalize_to_iso_date(d_str: str) -> str:
    """Normalizes any date string (YYYY-MM-DD, DD/MM/YYYY, DD-MM-YYYY) to YYYY-MM-DD."""
    if not d_str:
        return ""
    s = str(d_str).strip().split()[0]
    # Check if DD/MM/YYYY or DD-MM-YYYY
    m = re.match(r'^(\d{1,2})[-/](\d{1,2})[-/](\d{4})$', s)
    if m:
        day, month, year = m.groups()
        return f"{year}-{int(month):02d}-{int(day):02d}"
    # Check if YYYY-MM-DD or YYYY/MM/DD
    m2 = re.match(r'^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$', s)
    if m2:
        year, month, day = m2.groups()
        return f"{year}-{int(month):02d}-{int(day):02d}"
    return s

def _build_word_regex_sql(w: str) -> str:
    """Builds a Postgres regex pattern for word matching with word boundaries and inflections."""
    w_clean = w.strip().lower()
    if not w_clean:
        return ""
    if w_clean.endswith('ies') and len(w_clean) > 4:
        stem = w_clean[:-3]
        return r'\y' + re.escape(stem) + r'(y|ies)\y'
    elif w_clean.endswith('es') and len(w_clean) > 4:
        stem = w_clean[:-2]
        return r'\y' + re.escape(stem) + r'(e|es|ed|ing)?\y'
    elif w_clean.endswith('s') and len(w_clean) > 3 and not w_clean.endswith('ss'):
        stem = w_clean[:-1]
        return r'\y' + re.escape(stem) + r'(s|ed|ing)?\y'
    elif w_clean.endswith('ing') and len(w_clean) > 5:
        stem = w_clean[:-3]
        return r'\y' + re.escape(stem) + r'(s|ed|ing)?\y'
    elif w_clean.endswith('ed') and len(w_clean) > 4:
        stem = w_clean[:-2]
        return r'\y' + re.escape(stem) + r'(s|ed|ing)?\y'
    else:
        return r'\y' + re.escape(w_clean) + r'(s|ed|ing)?\y'

def _matches_keyword_phrase(text: str, phrase: str) -> bool:
    """Checks if text contains all words in the keyword phrase with word-boundary precision and inflection support."""
    if not text or not phrase:
        return False
    words = [w for w in re.split(r'\s+', phrase) if w]
    if not words:
        return False
    for w in words:
        w_clean = w.strip().lower()
        if not w_clean:
            continue
        if w_clean.endswith('ies') and len(w_clean) > 4:
            stem = w_clean[:-3]
            pat = r'\b' + re.escape(stem) + r'(y|ies)\b'
        elif w_clean.endswith('es') and len(w_clean) > 4:
            stem = w_clean[:-2]
            pat = r'\b' + re.escape(stem) + r'(e|es|ed|ing)?\b'
        elif w_clean.endswith('s') and len(w_clean) > 3 and not w_clean.endswith('ss'):
            stem = w_clean[:-1]
            pat = r'\b' + re.escape(stem) + r'(s|ed|ing)?\b'
        elif w_clean.endswith('ing') and len(w_clean) > 5:
            stem = w_clean[:-3]
            pat = r'\b' + re.escape(stem) + r'(s|ed|ing)?\b'
        elif w_clean.endswith('ed') and len(w_clean) > 4:
            stem = w_clean[:-2]
            pat = r'\b' + re.escape(stem) + r'(s|ed|ing)?\b'
        else:
            pat = r'\b' + re.escape(w_clean) + r'(s|ed|ing)?\b'
        if not re.search(pat, text, re.IGNORECASE):
            return False
    return True

def _handle_clause(handle_col: str, handles: set[str]) -> tuple[str, list]:
    clauses, params = [], []
    for h in sorted(handles):
        h_alpha = _clean_alpha(h)
        if len(h_alpha) >= 3:
            clauses.append(f"(LOWER({handle_col}) = %s OR LTRIM(LOWER({handle_col}), '@') = %s OR "
                           f"REPLACE(REPLACE(REPLACE(LTRIM(LOWER({handle_col}), '@'), '_', ''), '.', ''), '-', '') = %s)")
            params.extend([h, h, h_alpha])
        else:
            clauses.append(f"(LOWER({handle_col}) = %s OR LTRIM(LOWER({handle_col}), '@') = %s)")
            params.extend([h, h])
    return (f"({' OR '.join(clauses)})" if clauses else ""), params


def build_lane_query(channel: str, phrases: list[str], handles: set[str], start_date: str, end_date: str,
                     *, cap: int, per_author: int, per_day: int):
    """(sql, params) for the Postgres lane of services/retrieval.py.

    With handles: every post of those accounts in the window (the keyword is applied afterwards by the
    reranker, so a handle's posts about the topic count even when they use other words). Without:
    posts whose text, translation or scraper keyword column contains every word of at least one phrase
    (word boundaries, simple inflections). Newest first, at most `per_author` per account and `per_day`
    per calendar day, `cap` in all.
    """
    p = PLATFORM_MAP.get(channel.lower())
    if not p:
        return "", []
    text_col, date_col, handle_col = p["text_col"], p["date_col"], p["handle_col"]
    parts = [f"COALESCE(({text_col})::text, '')"]
    if p.get("translation"):
        parts.append(f"COALESCE(({p['translation']})::text, '')")
    parts += [f"COALESCE({c}::text, '')" for c in p["kw_cols"]]
    search_expr = " || ' ' || ".join(parts)

    where, params = [], []
    s_iso, e_iso = _normalize_to_iso_date(start_date), _normalize_to_iso_date(end_date)
    if s_iso:
        where.append(f"{date_col} >= %s::timestamp")
        params.append(s_iso)
    if e_iso:
        where.append(f"{date_col} < %s::timestamp + interval '1 day'")
        params.append(e_iso)
    if not (s_iso or e_iso):
        where.append(f"{date_col} IS NOT NULL")
    if handles:
        clause, h_params = _handle_clause(handle_col, handles)
        where.append(clause)
        params.extend(h_params)
    elif phrases:
        phrase_clauses = []
        for phrase in phrases:
            words = [w for w in re.split(r"\s+", phrase) if w]
            if not words:
                continue
            phrase_clauses.append("(" + " AND ".join(f"({search_expr}) ~* %s" for _ in words) + ")")
            params.extend(_build_word_regex_sql(w) for w in words)
        if phrase_clauses:
            where.append("(" + " OR ".join(phrase_clauses) + ")")
    translation = f"({p['translation']})::text" if p.get("translation") else "NULL::text"
    query = f"""
        WITH base AS (
            SELECT {p['pk']}::text AS pk, {handle_col}::text AS author, ({text_col})::text AS content,
                   {translation} AS translation, {date_col} AS date, {p['url_col']}::text AS url
            FROM {p['table']}
            WHERE {' AND '.join(where)}
        ), ranked AS (
            SELECT *, ROW_NUMBER() OVER (PARTITION BY LOWER(author) ORDER BY date DESC) AS rn_author,
                      ROW_NUMBER() OVER (PARTITION BY date::date ORDER BY date DESC) AS rn_day
            FROM base
        )
        SELECT pk, author, content, translation, date, url
        FROM ranked
        WHERE rn_author <= {int(per_author)} AND rn_day <= {int(per_day)}
        ORDER BY date DESC
        LIMIT {int(cap)}
    """
    return query, params


def build_pk_query(channel: str) -> str:
    """SQL (one `%s` = list of pk strings) returning the same columns as build_lane_query."""
    p = PLATFORM_MAP.get(channel.lower())
    if not p:
        return ""
    translation = f"({p['translation']})::text" if p.get("translation") else "NULL::text"
    return (f"SELECT {p['pk']}::text, {p['handle_col']}::text, ({p['text_col']})::text, {translation}, "
            f"{p['date_col']}, {p['url_col']}::text FROM {p['table']} WHERE {p['pk']}::text = ANY(%s)")

FOOTER_PATTERNS = [
    # Publisher bios / channel boilerplate
    r'times of india \(toi\)',
    r'times of india videos',
    r"we track india's global rise",
    r'india today global is the',
    r'india today group',
    r"india's most trusted media",
    r'connects india to the world',
    r'about india today',
    r'crux is your daily video news guide',
    r'follow crux on',
    r'follow (us|the toi|the channel) on',
    r'follow .* on (instagram|telegram|twitter|x|facebook|whatsapp)',
    r'subscribe to (the |our )?(channel|newsletter|youtube|times of india|toi|itg)',
    r'subscribe for (more|updates|daily)',
    r'^\s*subscribe\b',
    r'press the bell icon',
    r'download (our|the|toi) app',
    r'download the .* app',
    r'visit our website',
    r'join millions reading',
    r'all rights reserved',
    r'copyright disclaimer',
    r'getclosertothenews',

    # Secondary roundups / chapter lists / side stories in long videos
    r'also in this episode:',
    r'in other news:',
    r'other stories:',
    r'timestamps:',
    r'chapters:',
    r'also watch:',
    r'watch more:',
    r'related videos:',
    r'^\s*0:00\b',
    r'^\s*00:00\b'
]

def _clean_content_for_matching(text: str, is_youtube: bool = False) -> str:
    """Strips publisher bio boilerplate footers, social links, and secondary roundups
    so keyword relevance is evaluated against actual editorial content rather than
    channel bios or passing footnotes."""
    if not text:
        return ""
    lines = text.split('\n')
    clean_lines = []
    for line in lines:
        lower = line.strip().lower()
        if any(re.search(pat, lower) for pat in FOOTER_PATTERNS):
            break
        clean_lines.append(line)
    return "\n".join(clean_lines).strip()

def _filter_relevant_posts(posts: list[dict], handles: list[str], keyword: str | list[str], start_date: str = "", end_date: str = "") -> list[dict]:
    """Strict post-filtering in Python:
    - Strictly enforces requested date boundaries.
    - If keywords are entered, EVERY retrieved post MUST be relevant to at least one keyword.
    - Promotional channel bios, boilerplates, and passing footnotes are stripped before relevance matching.
    - Posts not matching the entered keywords are dropped regardless of author.
    """
    if not posts:
        return []

    s_iso = _normalize_to_iso_date(start_date)
    e_iso = _normalize_to_iso_date(end_date)

    # Clean handles set
    clean_handles = set()
    clean_handles_alpha = set()
    if handles:
        for h in handles:
            ch = _strip_handle(h)
            if ch:
                clean_handles.add(ch)
                alpha = _clean_alpha(ch)
                if alpha:
                    clean_handles_alpha.add(alpha)

    # Clean keywords list and separate pure keywords from @handles
    kw_items = []
    if isinstance(keyword, list):
        kw_items = keyword
    elif isinstance(keyword, str) and keyword.strip():
        kw_items = [p.strip() for p in keyword.split(",") if p.strip()]

    pure_keywords = []
    for k in kw_items:
        k_str = str(k).strip()
        if not k_str:
            continue
        if k_str.startswith('@') or k_str.startswith('u/'):
            ch = _strip_handle(k_str)
            if ch:
                clean_handles.add(ch)
                alpha = _clean_alpha(ch)
                if alpha:
                    clean_handles_alpha.add(alpha)
        else:
            pure_keywords.append(k_str)

    # If neither handles nor keywords specified, return as-is
    if not clean_handles and not pure_keywords:
        return posts

    filtered = []
    for p in posts:
        # 1. Strict Date Filter: Post MUST be within [s_iso, e_iso]
        if s_iso or e_iso:
            p_date = p.get("date")
            p_date_str = ""
            if p_date:
                if hasattr(p_date, 'strftime'):
                    p_date_str = p_date.strftime('%Y-%m-%d')
                else:
                    p_date_str = _normalize_to_iso_date(str(p_date).strip()[:10])

            if s_iso and p_date_str and p_date_str < s_iso:
                continue
            if e_iso and p_date_str and p_date_str > e_iso:
                continue

        author = str(p.get("author", "")).strip().lower()
        author_clean = _strip_handle(author)
        content = str(p.get("content", ""))
        platform = str(p.get("platform", "")).lower()

        # Clean promotional boilerplates, channel bios, and secondary roundups
        clean_content = _clean_content_for_matching(content, is_youtube=(platform == "youtube"))

        # 2. Strict Keyword Relevance:
        # If the analyst entered keywords, EVERY retrieved post MUST be relevant to at least one keyword!
        if pure_keywords:
            is_keyword_match = any(_matches_keyword_phrase(clean_content, kw) for kw in pure_keywords)
            if not is_keyword_match:
                continue

        # 3. Handle filter: If ONLY handles were entered (no keywords entered)
        if not pure_keywords and clean_handles:
            is_handle_match = (
                author in clean_handles or
                author_clean in clean_handles or
                (_clean_alpha(author_clean) in clean_handles_alpha if author_clean else False)
            )
            if not is_handle_match:
                continue

        filtered.append(p)

    return filtered

def fetch_social_media_posts(keyword: str, start_date: str, end_date: str, handles: list[str], channels: list[str], limit: int) -> list[dict]:
    """Up to `limit` (<= 200) posts for the keyword/handles in the window, from the hybrid retrieval in
    services/retrieval.py. Raises retrieval.RetrievalUnavailable when nothing could be searched, rather
    than returning [] and reporting "no posts"."""
    from .retrieval import retrieve

    posts, _metrics = retrieve(keyword, start_date, end_date, handles or [], channels or [], max(1, min(200, int(limit))))
    return posts


LLM_CHUNK = 100             # posts per LLM call (~35k tokens of a 131k context); more are first summarised chunk by chunk into notes
LLM_NOTES_WORKERS = 3
LLM_TIMEOUT_S = 180.0


class SummaryError(RuntimeError):
    """The LLM could not produce the summary (unconfigured, unreachable, timed out or empty)."""


def _display_date(value) -> str:
    if hasattr(value, "strftime"):
        return value.strftime("%d/%m/%Y")
    parts = str(value or "")[:10].split("-")
    return f"{parts[2]}/{parts[1]}/{parts[0]}" if len(parts) == 3 else str(value or "")[:10]


def _format_post(i: int, p: dict) -> str:
    content = str(p.get("content") or "")[:1000].replace("\n", " ")
    translation = str(p.get("translation") or "").strip()
    if translation and translation.casefold() not in content.casefold():
        content += f" [English translation: {translation[:600].replace(chr(10), ' ')}]"
    return f"[#{i}] [{str(p.get('platform', '')).upper()}] @{p.get('author')} ({_display_date(p.get('date'))}): {content}"


def _complete(client, model: str, system: str, prompt: str, max_tokens: int) -> str:
    response = client.with_options(timeout=LLM_TIMEOUT_S, max_retries=0).chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        temperature=0.3,
        max_tokens=max_tokens,
    )
    text = (response.choices[0].message.content or "").strip()
    if not text:
        raise SummaryError("the LLM returned an empty response")
    return text


def _chunk_notes(client, model: str, topic_label: str, numbered: list[str]) -> str:
    """Map step for large post sets: terse findings per chunk, each citing its global [#N] numbers."""
    system = "You extract findings from social media posts for an intelligence analyst. You are terse and exact."

    def notes(chunk: list[str]) -> str:
        prompt = (
            f'Below are numbered social media posts about "{topic_label}". List every distinct relevant fact, claim, '
            "event, actor, figure and stance as short bullet points. End each bullet with the numbers of the posts it "
            "comes from, like [#3] or [#3], [#7]; merge posts that say the same thing into one bullet citing all of "
            "them. Skip posts unrelated to the topic. No introduction and no conclusion.\n\nPosts:\n" + "\n".join(chunk)
        )
        return _complete(client, model, system, prompt, 1200)

    chunks = [numbered[i:i + LLM_CHUNK] for i in range(0, len(numbered), LLM_CHUNK)]
    with ThreadPoolExecutor(max_workers=LLM_NOTES_WORKERS) as pool:
        return "\n".join(pool.map(notes, chunks))


def _generate_llm_summary(keyword: str, posts: list[dict], mode: str = "summary", handles: list[str] = None, start_date: str = "", end_date: str = "") -> str:
    """The report text over every post given (not only the first 50: above LLM_CHUNK posts they are
    summarised in chunks first). Raises SummaryError on any LLM failure -- the error used to be
    returned as the summary text, so a failed report looked like a successful one."""
    if not posts:
        return "No relevant social media posts were found for this period."

    try:
        client, llm_model = _llm()
    except ConfigError as exc:
        logger.error("social summarizer LLM not configured: %s", exc)
        raise SummaryError("the LLM is not configured") from exc

    label_parts = []
    if handles:
        label_parts.append(", ".join(h if h.startswith("@") else f"@{h}" for h in handles))
    if keyword:
        label_parts.append(keyword)

    topic_label = " & ".join(label_parts).title() if label_parts else "Social Media Analysis"

    numbered = [_format_post(i, p) for i, p in enumerate(posts, start=1)]
    try:
        if len(numbered) > LLM_CHUNK:
            formatted_posts = _chunk_notes(client, llm_model, topic_label, numbered)
            material = f"the analyst notes below, drawn from {len(numbered)} numbered social media posts (cite the post numbers the notes carry)"
            heading = "Analyst Notes"
        else:
            formatted_posts = "\n".join(numbered)
            material = "the numbered social media posts below"
            heading = "Monitored Posts"
    except Exception as exc:
        logger.error("social summarizer chunk notes failed: %s", type(exc).__name__)
        raise SummaryError("the LLM could not summarise the posts") from exc

    is_detailed_report = mode in ("report", "detailed", "complete")

    if is_detailed_report:
        system_role = (
            "You are a senior intelligence analyst producing comprehensive, highly detailed, and elaborative intelligence reports. "
            "You provide exhaustive contextual breakdowns, strategic impact assessments, and thorough narrative explanations with numbered inline citations like (see [#1]). "
            "You never provide brief or generic summaries, and you never include DATE headers, classification labels, document IDs, or TO/FROM/SUBJECT headers."
        )
        prompt = f"""You are a senior intelligence analyst. Write an elaborative, highly detailed, and comprehensive intelligence report about "{topic_label}" based on {material}.

CRITICAL INSTRUCTIONS ON DEPTH & EXPLANATION (follow strictly):
- Do NOT provide a brief, shallow, or generic response. Even if there are few posts, provide extensive, in-depth contextual analysis, operational background, and strategic evaluation.
- Title line: "{topic_label} — Detailed Situation & Intelligence Report"
- EXECUTIVE SUMMARY / STRATEGIC OVERVIEW:
  * Provide an in-depth strategic overview (2 to 3 detailed paragraphs).
  * Establish the broader geopolitical, security, or socio-economic context and synthesize key dynamics across all sources.
- THEMATIC & EVENT ANALYSIS SECTIONS (3 to 5 named sections in ALL CAPS, e.g. MARITIME & MILITARY DEVELOPMENTS, REGIONAL DIPLOMACY & HISTORICAL DISPUTES, STRATEGIC POSTURING, ALLIANCE DYNAMICS):
  * Under each section, write comprehensive, multi-paragraph narrative explanations.
  * For every event, thoroughly elaborate on what occurred, who the key figures or organizations are, specific claims or statements made, relevant background history, and the operational significance.
  * Explicitly analyze the cause-and-effect relationships, strategic motives of the involved actors, and regional or global implications.
- STRATEGIC IMPLICATIONS & RISK ASSESSMENT:
  * Provide an elaborate assessment of the immediate and medium-term consequences for regional stability, alliances, and defense postures.
- FORWARD OUTLOOK & INFERRED TRENDS:
  * Conclude with an in-depth forward-looking trajectory detailing emerging indicators, potential escalation or stabilization paths, and key factors analysts should monitor next.
- CITATIONS: After each factual assertion or claim, strictly cite the originating source using its reference number like: (see [#1]) or (see [#2], [#5]).
- Do NOT include any DATE: header line, CLASSIFICATION labels, DOCUMENT ID, or TO/FROM/SUBJECT email headers.
- Exhaustively cover all relevant findings from the provided posts; synthesize all available details.

{heading}:
{formatted_posts}
"""
        max_tok = 3500
    else:
        # Substantive executive summary for daily digests and quick overviews
        system_role = (
            "You are a professional intelligence analyst. You write clean, substantive, and informative situation summaries with numbered inline source citations like (see [#1]). "
            "You provide meaningful operational context and strategic significance. You never add DATE lines, classification labels, document IDs, or TO/FROM/SUBJECT headers."
        )
        prompt = f"""You are an intelligence analyst. Write a substantive situation summary about "{topic_label}" based on {material}.

FORMATTING & DEPTH RULES (follow strictly):
- Start with: SITUATION REPORT: {topic_label.upper()}\nOVERVIEW:
- Write a substantive, well-explained strategic overview (2 to 3 paragraphs).
- Do NOT simply restate the posts in 1-2 brief sentences. For every event, statement, or action, provide the operational background, the key actors involved, and the broader geopolitical or security significance.
- Conclude with a clear paragraph on the strategic implications and what this signals for the region.
- After each factual statement or claim, cite the source like: (see [#1]) or (see [#2]).
- Do NOT include any DATE: header line, CLASSIFICATION labels, DOCUMENT ID, or TO/FROM/SUBJECT headers.

{heading}:
{formatted_posts}
"""
        max_tok = 1500

    try:
        summary_text = _complete(client, llm_model, system_role, prompt, max_tok)
    except Exception as exc:
        logger.error("social summarizer LLM generation failed: %s", type(exc).__name__)
        raise SummaryError("the LLM could not generate the summary") from exc
    return re.sub(r'(?m)^DATE:\s*[^\n]*\n?', '', summary_text)


def search_and_summarize(
    keyword: str,
    start_date: str,
    end_date: str,
    limit: int = 20,
    handles: list[str] = None,
    channels: list[str] = None,
    mode: str = "current"
) -> dict:
    """Retrieve (services/retrieval.py) and summarise. The report covers up to 3 x `limit` posts
    (20..150), all of which the LLM reads. Raises retrieval.RetrievalUnavailable / SummaryError."""
    from .retrieval import retrieve

    handles = handles or []
    channels = channels or []
    total = max(20, min(150, int(limit) * 3))
    logger.info("Social summarizer search keyword=%r handles=%d channels=%s %s..%s total=%d",
                keyword, len(handles), channels, start_date, end_date, total)

    fetched_posts, metrics = retrieve(keyword, start_date, end_date, handles, channels, total)
    summary_text = _generate_llm_summary(keyword, fetched_posts, mode, handles=handles, start_date=start_date, end_date=end_date)

    # Sources numbered to match the [#N] citations in the summary.
    all_sources = []
    for i, p in enumerate(fetched_posts, start=1):
        content_str = str(p.get('content', '')).strip()
        relevance = p.get("relevance")
        all_sources.append({
            "num": i,
            "url": p.get("url", ""),
            "platform": p.get("platform", ""),
            "author": p.get("author", ""),
            "date": _display_date(p.get("date")),
            "keyword": keyword,
            "snippet": content_str[:300].replace('\n', ' '),
            "content": content_str,
            "translation": str(p.get("translation") or "").strip(),
            "relevance": round(float(relevance), 3) if relevance is not None else None,
            "duplicates": int(p.get("duplicates") or 0),
        })

    def _format_out_date(d_val):
        if not d_val:
            return ""
        iso = _normalize_to_iso_date(d_val)
        parts = iso.split("-")
        if len(parts) == 3 and len(parts[0]) == 4:
            return f"{parts[2]}/{parts[1]}/{parts[0]}"
        return iso

    return {
        "count": len(fetched_posts),
        "matched": metrics.get("matched", len(fetched_posts)),
        "summary": summary_text,
        "events": [],
        "all_sources": all_sources,
        "keyword": keyword,
        "start_date": _format_out_date(start_date),
        "end_date": _format_out_date(end_date),
        "retrieval": {k: metrics.get(k) for k in ("aliases", "candidates", "matched", "selected", "scored", "judged", "judge_rejected",
                                                  "low_relevance_dropped", "index_candidates", "index_failed", "postgres_failed")},
    }
