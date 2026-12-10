"""
Post Viewer Service:
Directly interfaces with PostgreSQL tables for all monitored social media platforms,
supports multi-table logical platform groups (e.g. Twitter/X combining twitter_posts + x_posts,
Baidu combining baidu_images + baidu_tieba_posts + baidu_video_posts), live auto-discovery
of newly added platform tables in PostgreSQL, strictly scoped per-platform filter options,
and dedicated Truecaller phone number filtering with full DB record details.
"""
from __future__ import annotations

import json
import math
import os
import time
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import text
from socialmon_backend.database import engine
from socialmon_backend.platform_config import PLATFORMS, PLATFORM_GROUPS

PAGE_SIZE_DEFAULT = int(os.getenv("PAGE_SIZE", "50"))

LANGUAGE_MAP = {
    'af': 'Afrikaans', 'am': 'Amharic', 'ar': 'Arabic', 'as': 'Assamese', 'az': 'Azerbaijani',
    'bal': 'Balochi', 'be': 'Belarusian', 'bg': 'Bulgarian', 'bn': 'Bengali', 'bo': 'Tibetan',
    'bs': 'Bosnian', 'ca': 'Catalan', 'ceb': 'Cebuano', 'chinese': 'Chinese', 'cs': 'Czech',
    'cy': 'Welsh', 'da': 'Danish', 'de': 'German', 'dh': 'Dhivehi', 'dhiv': 'Dhivehi',
    'dhivethi': 'Dhivehi', 'dv': 'Dhivehi', 'el': 'Greek', 'en': 'English', 'english': 'English',
    'es': 'Spanish', 'et': 'Estonian', 'eu': 'Basque', 'fa': 'Persian', 'fi': 'Finnish',
    'fr': 'French', 'french': 'French', 'german': 'German', 'gu': 'Gujarati', 'he': 'Hebrew',
    'hi': 'Hindi', 'hindi': 'Hindi', 'hinglish': 'Hinglish', 'hr': 'Croatian', 'ht': 'Haitian Creole',
    'hu': 'Hungarian', 'id': 'Indonesian', 'in': 'Indonesian', 'indonesian': 'Indonesian',
    'is': 'Icelandic', 'it': 'Italian', 'ja': 'Japanese', 'jv': 'Javanese', 'km': 'Khmer',
    'kn': 'Kannada', 'ko': 'Korean', 'ku': 'Kurdish', 'ky': 'Kyrgyz', 'kyrgyz': 'Kyrgyz',
    'la': 'Latin', 'lo': 'Lao', 'lt': 'Lithuanian', 'lv': 'Latvian', 'malagasy': 'Malagasy',
    'malay': 'Malay', 'malayalam': 'Malayalam', 'maldivian': 'Dhivehi', 'marathi': 'Marathi',
    'mk': 'Macedonian', 'ml': 'Malayalam', 'mn': 'Mongolian', 'mni': 'Manipuri', 'mr': 'Marathi',
    'ms': 'Malay', 'my': 'Burmese', 'ne': 'Nepali', 'nl': 'Dutch', 'no': 'Norwegian',
    'or': 'Odia', 'pa': 'Punjabi', 'pl': 'Polish', 'pnb': 'Western Punjabi', 'ps': 'Pashto',
    'pt': 'Portuguese', 'ro': 'Romanian', 'ru': 'Russian', 'sa': 'Sanskrit', 'sd': 'Sindhi',
    'si': 'Sinhala', 'sk': 'Slovak', 'sl': 'Slovenian', 'so': 'Somali', 'sq': 'Albanian',
    'sr': 'Serbian', 'sv': 'Swedish', 'sw': 'Swahili', 'ta': 'Tamil', 'te': 'Telugu',
    'th': 'Thai', 'tl': 'Tagalog', 'tr': 'Turkish', 'uk': 'Ukrainian', 'ur': 'Urdu',
    'uz': 'Uzbek', 'vi': 'Vietnamese', 'yi': 'Yiddish', 'yo': 'Yoruba', 'zh': 'Chinese',
    'zh-cn': 'Chinese (Simplified)', 'zh-tw': 'Chinese (Traditional)'
}

IGNORED_LANGS = {'und', 'unknown', 'zxx', 'qaa', 'mis', 'mul', 'art', ''}

# Suffixes indicating a platform content table for live auto-discovery
_CONTENT_TABLE_SUFFIXES = (
    "_posts", "_messages", "_videos", "_images", "_pins",
    "_numbers", "_tweets", "_articles", "_comments", "_feeds", "_items",
)

# Internal / system / auxiliary tables that must NOT be auto-discovered as platforms
_EXCLUDED_TABLE_EXACT = {
    "social_posts",
    "whatsapp_messages",
    "pinterest_pins",
    "snap_spotlight_metadata",
    "comment_enrichment",
    "post_enrichment",
    "users",
}
_EXCLUDED_TABLE_PREFIXES = (
    "cross_platform_",
    "sm_",
    "entity_",
    "et_",
    "platform_log_",
    "pipeline_",
    "alert_",
    "audience_",
    "avatar_",
    "backfill_",
    "burst_",
    "crawler_",
    "metrics_",
    "monitor_",
    "scraper_",
    "sent_",
    "social_",
    "translation_",
    "user_",
    "reddit_ensembledata_",
)

_REGISTRY_TTL = 30.0  # Refresh live DB table discovery every 30s
_REGISTRY_CACHE: Optional[Tuple[Dict[str, dict], List[dict], Dict[str, set], float]] = None

_COUNTS_TTL = 30.0
_COUNTS_CACHE: Optional[Tuple[Dict[str, int], float]] = None

OPTIONS_CACHE: Dict[str, Tuple[Dict[str, Any], float]] = {}
OPTIONS_TTL = 15.0


def invalidate_options_cache() -> None:
    """Clear Post Viewer filter options cache when monitor_targets change."""
    OPTIONS_CACHE.clear()

_DEFAULT_POSTS_CACHE: Optional[Tuple[Dict[str, Any], float]] = None
DEFAULT_POSTS_CACHE_TTL = 30.0


def _infer_dynamic_table_config(table_name: str, cols: set) -> dict:
    """Auto-infer a Post Viewer table config from a newly discovered PostgreSQL table's columns."""
    base = table_name
    for suf in _CONTENT_TABLE_SUFFIXES:
        if base.endswith(suf):
            base = base[: -len(suf)]
            break
    label = base.replace("_", " ").strip().title() or table_name

    def pick(*candidates):
        for c in candidates:
            if c in cols:
                return c
        return None

    id_col = pick("id", "post_id", "message_id", "video_id", "tweet_id", "pin_id", "item_id", "url") or next(iter(sorted(cols)), "id")
    text_candidates = [
        c for c in (
            "title", "text", "content", "post_text", "body", "caption", "desc",
            "description", "message", "message_content", "content_text", "text_plain",
            "main_text", "source_page_title", "comment_text", "summary",
        )
        if c in cols
    ][:2]
    trans_candidates = [
        f"translated_{c}" for c in text_candidates if f"translated_{c}" in cols
    ]
    if not trans_candidates:
        trans_candidates = [c for c in sorted(cols) if c.startswith("translated_")][:2]

    handle_col = pick("author_username", "author_name", "author_handle", "author", "username", "user_name", "creator", "creator_username", "account_acct", "author_page", "source_site")
    keyword_col = pick("keyword", "keyword_used", "keyword_original", "keywords", "search_term", "matched_hashtag", "hashtag_queried", "topic")
    channel_col = pick("channel_name", "channel_id", "room_name", "subreddit", "forum", "group_name")
    time_col = pick("posted_at", "posted_time", "created_at", "timestamp", "collected_time", "collected_at", "scraped_at", "ingested_at", "last_seen_time", "published_at")
    url_col = pick("post_url", "url", "video_url", "source_url", "source_page_url", "pin_url", "share_url", "thread_url", "channel_url")

    return {
        "label": label,
        "icon": "🌐",
        "id_col": id_col,
        "text_cols": text_candidates,
        "translated_cols": trans_candidates,
        "handle_col": handle_col,
        "handle_label": "Authors / Handles" if handle_col else None,
        "keyword_col": keyword_col,
        "keyword_label": "Keywords" if keyword_col else None,
        "channel_col": channel_col,
        "channel_label": "Channels" if channel_col else None,
        "time_col": time_col,
        "url_col": url_col,
        "extra_cols": [],
        "is_dynamic": True,
    }


def get_live_registry(force: bool = False) -> Tuple[Dict[str, dict], List[dict], Dict[str, set]]:
    """
    Returns (table_configs, platform_groups, schema_columns).
    Includes all statically configured platforms plus any new platform content tables
    discovered live in PostgreSQL public schema.
    """
    global _REGISTRY_CACHE
    now = time.time()
    if not force and _REGISTRY_CACHE is not None and (now - _REGISTRY_CACHE[3]) < _REGISTRY_TTL:
        return _REGISTRY_CACHE[0], _REGISTRY_CACHE[1], _REGISTRY_CACHE[2]

    schema_cols: Dict[str, set] = {}
    with engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'public'"
        )).fetchall()
        for t, c in rows:
            schema_cols.setdefault(t, set()).add(c)

    table_configs: Dict[str, dict] = {}
    for t_name, cfg in PLATFORMS.items():
        if t_name in schema_cols:
            table_configs[t_name] = dict(cfg)

    known_tables = set()
    groups: List[dict] = []
    for g in PLATFORM_GROUPS:
        existing = [t for t in g["tables"] if t in table_configs]
        if existing:
            known_tables.update(existing)
            groups.append({
                "key": g["key"],
                "label": g["label"],
                "icon": g["icon"],
                "tables": existing,
            })

    # Live discovery of any newly added platform content tables in DB
    for t_name in sorted(schema_cols.keys()):
        if t_name in known_tables or t_name in _EXCLUDED_TABLE_EXACT:
            continue
        if any(t_name.startswith(pref) for pref in _EXCLUDED_TABLE_PREFIXES):
            continue
        if "_pipeline" in t_name or t_name.endswith("_runs") or t_name.endswith("_run") or t_name.endswith("_profiles"):
            continue
        if not t_name.endswith(_CONTENT_TABLE_SUFFIXES):
            continue
        cols = schema_cols[t_name]
        cfg = _infer_dynamic_table_config(t_name, cols)
        table_configs[t_name] = cfg
        known_tables.add(t_name)
        groups.append({
            "key": t_name,
            "label": cfg["label"],
            "icon": cfg["icon"],
            "tables": [t_name],
            "is_dynamic": True,
        })

    _REGISTRY_CACHE = (table_configs, groups, schema_cols, now)
    return table_configs, groups, schema_cols


def _column_exists(schema_cols: Dict[str, set], table: str, col: Optional[str]) -> bool:
    if not col:
        return False
    return col in schema_cols.get(table, set())


def expand_tables(
    keys_or_tables: Optional[List[str]],
    table_configs: Dict[str, dict],
    platform_groups: List[dict],
) -> List[str]:
    """Expand logical platform keys (e.g. 'twitter', 'baidu') or raw table names to DB table names."""
    if not keys_or_tables:
        return list(table_configs.keys())

    group_map = {g["key"]: g["tables"] for g in platform_groups}
    result: List[str] = []
    seen: set = set()
    for item in keys_or_tables:
        if not item:
            continue
        k = item.strip()
        if k in group_map:
            for t in group_map[k]:
                if t in table_configs and t not in seen:
                    result.append(t)
                    seen.add(t)
        elif k in table_configs and k not in seen:
            result.append(k)
            seen.add(k)
    return result


def get_row_counts(force: bool = False) -> Dict[str, int]:
    """
    Fast live row counts for all tables in registry:
    uses pg_class.reltuples for large tables and exact COUNT(*) for small tables (< 5000 est rows).
    """
    global _COUNTS_CACHE
    now = time.time()
    if not force and _COUNTS_CACHE is not None and (now - _COUNTS_CACHE[1]) < _COUNTS_TTL:
        return _COUNTS_CACHE[0]

    table_configs, _, _ = get_live_registry(force=force)
    counts: Dict[str, int] = {}
    with engine.connect() as conn:
        est_rows = dict(conn.execute(text("""
            SELECT c.relname, GREATEST(c.reltuples::bigint, 0)
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
        """)).fetchall())

        for t in table_configs.keys():
            est = int(est_rows.get(t, 0) or 0)
            if est < 5000:
                try:
                    exact = conn.execute(text(f'SELECT COUNT(*) FROM public."{t}"')).scalar()
                    counts[t] = int(exact or 0)
                except Exception:
                    counts[t] = est
            else:
                counts[t] = est

    _COUNTS_CACHE = (counts, now)
    return counts


def get_platforms_list(force: bool = False) -> Dict[str, Any]:
    """Returns grouped platform definitions with combined live row counts and capabilities."""
    table_configs, platform_groups, schema_cols = get_live_registry(force=force)
    counts = get_row_counts(force=force)

    platforms_out: List[dict] = []
    total_posts = 0

    for g in platform_groups:
        member_tables = g["tables"]
        cnt = sum(counts.get(t, 0) for t in member_tables)
        total_posts += cnt

        has_handle = any(_column_exists(schema_cols, t, table_configs[t].get("handle_col")) for t in member_tables)
        has_keyword = any(
            _column_exists(schema_cols, t, table_configs[t].get("keyword_col"))
            or (t == "snapchat_posts" and _column_exists(schema_cols, t, "search_term"))
            for t in member_tables
        )
        has_channel = any(_column_exists(schema_cols, t, table_configs[t].get("channel_col")) for t in member_tables)
        has_language = any(
            _column_exists(schema_cols, t, "language") or _column_exists(schema_cols, t, "detected_language")
            for t in member_tables
        )
        has_number = any(bool(table_configs[t].get("number_col")) for t in member_tables)
        has_time = any(_column_exists(schema_cols, t, table_configs[t].get("time_col")) for t in member_tables)

        first_cfg = table_configs[member_tables[0]]
        platforms_out.append({
            "key": g["key"],
            "table": g["key"],  # kept as primary identifier for UI compatibility
            "tables": member_tables,
            "label": g["label"],
            "icon": g["icon"],
            "count": cnt,
            "handle_label": first_cfg.get("handle_label") or "Handles / Profiles",
            "keyword_label": first_cfg.get("keyword_label") or "Keywords",
            "channel_label": first_cfg.get("channel_label") or "Channels",
            "has_handle": has_handle,
            "has_keyword": has_keyword,
            "has_channel": has_channel,
            "has_language": has_language,
            "has_number": has_number,
            "has_time": has_time,
            "extra_cols": first_cfg.get("extra_cols", []),
            "is_dynamic": bool(g.get("is_dynamic")),
        })

    return {
        "platforms": platforms_out,
        "total_posts": total_posts,
    }


def _keyword_expr(table: str, col: str, schema_cols: Dict[str, set]) -> str:
    if table == "snapchat_posts" and _column_exists(schema_cols, table, "search_term"):
        return 'COALESCE(NULLIF(TRIM("keyword"), \'\'), NULLIF(TRIM("search_term"), \'\'))'
    return f'NULLIF(TRIM(CAST("{col}" AS text)), \'\')'


def get_platform_options(tables: Optional[List[str]] = None, force: bool = False) -> Dict[str, Any]:
    """
    Returns strictly platform-scoped channels, keywords, handles/profiles, languages,
    and (when Truecaller is selected) available numbers from DB.
    """
    table_configs, platform_groups, schema_cols = get_live_registry(force=force)
    target_tables = expand_tables(tables, table_configs, platform_groups)

    if not target_tables:
        return {
            "channels": [],
            "keywords": [],
            "handles": [],
            "languages": [],
            "numbers": [],
            "has_channels": False,
            "has_keywords": False,
            "has_handles": False,
            "has_languages": False,
            "has_numbers": False,
        }

    cache_key = ",".join(sorted(target_tables))
    now = time.time()
    if not force and cache_key in OPTIONS_CACHE:
        cached_data, cached_ts = OPTIONS_CACHE[cache_key]
        if now - cached_ts < OPTIONS_TTL:
            return cached_data

    channels_list: List[str] = []
    keywords_list: List[str] = []
    handles_list: List[str] = []
    languages_list: List[Dict[str, str]] = []
    numbers_list: List[Dict[str, Any]] = []

    has_channels = any(_column_exists(schema_cols, t, table_configs[t].get("channel_col")) for t in target_tables)
    has_keywords = any(
        _column_exists(schema_cols, t, table_configs[t].get("keyword_col"))
        or (t == "snapchat_posts" and _column_exists(schema_cols, t, "search_term"))
        for t in target_tables
    )
    has_handles = any(_column_exists(schema_cols, t, table_configs[t].get("handle_col")) for t in target_tables)
    has_languages = any(
        _column_exists(schema_cols, t, "language") or _column_exists(schema_cols, t, "detected_language")
        for t in target_tables
    )
    has_numbers = "truecaller_numbers" in target_tables and "truecaller_numbers" in schema_cols

    with engine.connect() as conn:
        # 1. Channels (strictly from selected target_tables)
        if has_channels:
            subqueries = []
            for t in target_tables:
                col = table_configs[t].get("channel_col")
                if _column_exists(schema_cols, t, col):
                    subqueries.append(
                        f'(SELECT DISTINCT TRIM(CAST("{col}" AS text)) AS ch FROM public."{t}" '
                        f'WHERE "{col}" IS NOT NULL AND TRIM(CAST("{col}" AS text)) <> \'\' LIMIT 300)'
                    )
            if subqueries:
                try:
                    union_sql = f"SELECT DISTINCT ch FROM ({' UNION '.join(subqueries)}) s ORDER BY 1 LIMIT 300"
                    rows = conn.execute(text(union_sql)).fetchall()
                    channels_list = [str(r[0]).strip() for r in rows if r[0] and str(r[0]).strip()]
                except Exception as e:
                    print(f"[post_viewer] Error fetching channels: {e}")

        # 2. Keywords (strictly from selected target_tables)
        if has_keywords:
            subqueries = []
            for t in target_tables:
                col = table_configs[t].get("keyword_col")
                if _column_exists(schema_cols, t, col) or (t == "snapchat_posts" and _column_exists(schema_cols, t, "search_term")):
                    expr = _keyword_expr(t, col or "keyword", schema_cols)
                    subqueries.append(
                        f'(SELECT DISTINCT {expr} AS kw FROM public."{t}" '
                        f'WHERE {expr} IS NOT NULL LIMIT 300)'
                    )
            if subqueries:
                try:
                    union_sql = f"SELECT DISTINCT kw FROM ({' UNION '.join(subqueries)}) s ORDER BY 1 LIMIT 300"
                    rows = conn.execute(text(union_sql)).fetchall()
                    keywords_list = [str(r[0]).strip() for r in rows if r[0] and str(r[0]).strip()]
                except Exception as e:
                    print(f"[post_viewer] Error fetching keywords: {e}")

        # 3. Handles / Profiles (strictly from selected target_tables)
        if has_handles:
            subqueries = []
            for t in target_tables:
                col = table_configs[t].get("handle_col")
                if _column_exists(schema_cols, t, col):
                    subqueries.append(
                        f'(SELECT DISTINCT TRIM(CAST("{col}" AS text)) AS hd FROM public."{t}" '
                        f'WHERE "{col}" IS NOT NULL AND TRIM(CAST("{col}" AS text)) <> \'\' LIMIT 300)'
                    )
            if subqueries:
                try:
                    union_sql = f"SELECT DISTINCT hd FROM ({' UNION '.join(subqueries)}) s ORDER BY 1 LIMIT 300"
                    rows = conn.execute(text(union_sql)).fetchall()
                    handles_list = [str(r[0]).strip() for r in rows if r[0] and str(r[0]).strip()]
                except Exception as e:
                    print(f"[post_viewer] Error fetching handles: {e}")

        # 4. Languages (strictly from selected target_tables that actually have language cols)
        if has_languages:
            subqueries = []
            for t in target_tables:
                has_l = _column_exists(schema_cols, t, "language")
                has_dl = _column_exists(schema_cols, t, "detected_language")
                if has_l and has_dl:
                    expr = 'COALESCE(NULLIF(TRIM("detected_language"), \'\'), NULLIF(TRIM("language"), \'\'))'
                elif has_dl:
                    expr = 'NULLIF(TRIM("detected_language"), \'\')'
                elif has_l:
                    expr = 'NULLIF(TRIM("language"), \'\')'
                else:
                    continue
                subqueries.append(f'(SELECT DISTINCT {expr} AS lg FROM public."{t}" WHERE {expr} IS NOT NULL LIMIT 100)')
            if subqueries:
                try:
                    union_sql = f"SELECT DISTINCT lg FROM ({' UNION '.join(subqueries)}) s ORDER BY 1 LIMIT 100"
                    rows = conn.execute(text(union_sql)).fetchall()
                    raw_langs = [str(r[0]).strip().lower() for r in rows if r[0] and str(r[0]).strip()]
                    seen_codes = set()
                    for c in raw_langs:
                        if c in IGNORED_LANGS or c in seen_codes:
                            continue
                        seen_codes.add(c)
                        name = LANGUAGE_MAP.get(c, c.title() if len(c) > 3 else c.upper())
                        languages_list.append({"code": c, "name": name})
                    languages_list = sorted(languages_list, key=lambda x: x["name"].lower())
                except Exception as e:
                    print(f"[post_viewer] Error fetching languages: {e}")

        # 5. Truecaller Numbers (when Truecaller is selected)
        if has_numbers:
            try:
                rows = conn.execute(text("""
                    SELECT e164, input_number, caller_name, country_name, carrier
                    FROM public.truecaller_numbers
                    ORDER BY last_seen_time DESC NULLS LAST, id DESC
                    LIMIT 500
                """)).mappings().all()
                for r in rows:
                    val = r["e164"] or r["input_number"]
                    if not val:
                        continue
                    parts = [str(val)]
                    if r.get("caller_name"):
                        parts.append(str(r["caller_name"]))
                    if r.get("country_name"):
                        parts.append(f"({r['country_name']})")
                    numbers_list.append({
                        "value": str(val),
                        "e164": r.get("e164"),
                        "input_number": r.get("input_number"),
                        "caller_name": r.get("caller_name"),
                        "country_name": r.get("country_name"),
                        "carrier": r.get("carrier"),
                        "label": " — ".join(parts[:2]) + (f" {parts[2]}" if len(parts) > 2 else ""),
                    })
            except Exception as e:
                print(f"[post_viewer] Error fetching truecaller numbers: {e}")

        # 5b. Live merge from public.monitor_targets (enabled = TRUE) so newly added
        # keywords, hashtags, channels, rooms, and profiles/handles appear immediately
        # in Post Viewer dropdowns without waiting for the next scrape cycle.
        try:
            _TABLE_TO_MT_PLATFORM = {
                "baidu_images": "baidu_image",
                "baidu_tieba_posts": "baidu_tieba",
                "baidu_video_posts": "baidu_video",
                "chirpwire_posts": "chirpwire",
                "discord_posts": "discord",
                "kashmirfight_posts": "element",
                "facebook_posts": "facebook",
                "facebook_profile_posts": "facebook",
                "instagram_posts": "instagram",
                "linkedin_posts": "linkedin",
                "mastodon_posts": "mastodon",
                "pinterest_posts": "pinterest",
                "reddit_posts": "reddit",
                "rocketchat_messages": "rocketchat",
                "snapchat_posts": "snapchat",
                "telegram_posts": "telegram",
                "tiktok_posts": "tiktok",
                "truecaller_numbers": "truecaller",
                "truthsocial_posts": "truthsocial",
                "twitter_posts": "twitter",
                "x_posts": "twitter",
                "wechat_posts": "wechat",
                "weibo_posts": "weibo",
                "whatsapp_posts": "whatsapp",
                "youtube_videos": "youtube",
                "youtube_comments": "youtube",
            }
            mt_platforms = sorted({_TABLE_TO_MT_PLATFORM[t] for t in target_tables if t in _TABLE_TO_MT_PLATFORM})
            if mt_platforms:
                mt_rows = conn.execute(
                    text("""
                        SELECT target_type, value
                        FROM public.monitor_targets
                        WHERE enabled = TRUE
                          AND platform = ANY(:plats)
                          AND value IS NOT NULL
                          AND TRIM(value) <> ''
                        ORDER BY value
                    """),
                    {"plats": mt_platforms},
                ).fetchall()
                ch_set = set(channels_list)
                kw_set = set(keywords_list)
                hd_set = set(handles_list)
                for ttype, val in mt_rows:
                    tt = (ttype or "").strip().lower()
                    v = str(val).strip()
                    if not v:
                        continue
                    if tt in ("keyword", "hashtag", "forum", "aggression_keyword", "topic"):
                        kw_set.add(v)
                    elif tt in ("channel", "room", "source", "server", "group"):
                        ch_set.add(v)
                    elif tt in ("profile", "username", "account", "handle"):
                        hd_set.add(v)
                channels_list = sorted(ch_set, key=str.lower)[:500]
                keywords_list = sorted(kw_set, key=str.lower)[:800]
                handles_list = sorted(hd_set, key=str.lower)[:500]
                if channels_list:
                    has_channels = True
                if keywords_list:
                    has_keywords = True
                if handles_list:
                    has_handles = True
        except Exception as e:
            print(f"[post_viewer] Error merging monitor_targets into options: {e}")

    result = {
        "channels": channels_list,
        "keywords": keywords_list,
        "handles": handles_list,
        "languages": languages_list,
        "numbers": numbers_list,
        "has_channels": has_channels,
        "has_keywords": has_keywords,
        "has_handles": has_handles,
        "has_languages": has_languages,
        "has_numbers": has_numbers,
    }
    OPTIONS_CACHE[cache_key] = (result, now)
    return result


def query_posts(
    tables: Optional[List[str]] = None,
    handles: Optional[List[str]] = None,
    keywords: Optional[List[str]] = None,
    channels: Optional[List[str]] = None,
    languages: Optional[List[str]] = None,
    numbers: Optional[List[str]] = None,
    search: str = "",
    from_date: str = "",
    to_date: str = "",
    page: int = 1,
    page_size: int = PAGE_SIZE_DEFAULT,
) -> Dict[str, Any]:
    """
    Executes a paginated multi-platform or single-platform search query with filters.
    Supports logical platform keys (e.g. 'twitter' -> twitter_posts + x_posts,
    'baidu' -> baidu_images + baidu_tieba_posts + baidu_video_posts) as well as raw table names.
    """
    table_configs, platform_groups, schema_cols = get_live_registry()
    target_tables = expand_tables(tables, table_configs, platform_groups)
    if not target_tables:
        target_tables = list(table_configs.keys())

    page = max(1, page)
    page_size = max(1, min(page_size, 100))
    offset = (page - 1) * page_size

    search_clean = search.strip() if search else ""
    handles_clean = [h.strip() for h in (handles or []) if h and str(h).strip()]
    keywords_clean = [k.strip() for k in (keywords or []) if k and str(k).strip()]
    channels_clean = [c.strip() for c in (channels or []) if c and str(c).strip()]
    languages_clean = [l.strip().lower() for l in (languages or []) if l and str(l).strip()]
    numbers_clean = [n.strip() for n in (numbers or []) if n and str(n).strip()]

    has_any_filter = bool(
        search_clean
        or handles_clean
        or keywords_clean
        or channels_clean
        or languages_clean
        or numbers_clean
        or from_date
        or to_date
        or (tables and len(target_tables) < len(table_configs))
    )

    global _DEFAULT_POSTS_CACHE
    now = time.time()
    if not has_any_filter and page == 1 and page_size == PAGE_SIZE_DEFAULT and _DEFAULT_POSTS_CACHE is not None:
        cached_result, cached_ts = _DEFAULT_POSTS_CACHE
        if now - cached_ts < DEFAULT_POSTS_CACHE_TTL:
            return cached_result

    with engine.connect() as conn:
        table_select_queries = []
        table_count_queries = []
        global_params: Dict[str, Any] = {
            "limit": page_size,
            "offset": offset,
        }

        for table in target_tables:
            cfg = table_configs[table]
            conditions = []

            # 0. Numbers filter (Truecaller)
            if numbers_clean:
                if table == "truecaller_numbers":
                    pname = f"num_{table}"
                    conditions.append(
                        f'("{table}"."e164" IN :{pname} OR "{table}"."input_number" IN :{pname})'
                    )
                    global_params[pname] = tuple(numbers_clean)
                else:
                    continue

            # 1. Text Search
            if search_clean:
                if table == "truecaller_numbers":
                    tc_cols = ["e164", "input_number", "caller_name", "carrier", "country_name", "region_geo", "location", "line_type", "category"]
                    text_conds = []
                    for idx, col in enumerate(tc_cols):
                        if _column_exists(schema_cols, table, col):
                            pname = f"s_{table}_{idx}"
                            text_conds.append(f'CAST("{table}"."{col}" AS text) ILIKE :{pname}')
                            global_params[pname] = f"%{search_clean}%"
                    if text_conds:
                        conditions.append("(" + " OR ".join(text_conds) + ")")
                elif _column_exists(schema_cols, table, "text_search") and any(c.isalnum() for c in search_clean):
                    pname = f"ts_{table}"
                    conditions.append(f'"{table}"."text_search" @@ websearch_to_tsquery(\'simple\', :{pname})')
                    global_params[pname] = search_clean
                else:
                    text_conds = []
                    for idx, col in enumerate(cfg.get("text_cols", [])):
                        if _column_exists(schema_cols, table, col):
                            pname = f"s_{table}_{idx}"
                            text_conds.append(f'CAST("{table}"."{col}" AS text) ILIKE :{pname}')
                            global_params[pname] = f"%{search_clean}%"
                    if text_conds:
                        conditions.append("(" + " OR ".join(text_conds) + ")")

            # 2. Handles filter (case-insensitive, tolerant of leading '@')
            if handles_clean:
                h_col = cfg.get("handle_col")
                if _column_exists(schema_cols, table, h_col):
                    pname = f"h_{table}"
                    norm_handles = [h.lstrip("@").strip().lower() for h in handles_clean if h.lstrip("@").strip()]
                    if norm_handles:
                        conditions.append(
                            f'LOWER(LTRIM(TRIM(CAST("{table}"."{h_col}" AS text)), \'@\')) IN :{pname}'
                        )
                        global_params[pname] = tuple(norm_handles)
                else:
                    continue

            # 3. Keywords filter (case-insensitive, tolerant of leading '#')
            if keywords_clean:
                k_col = cfg.get("keyword_col")
                if _column_exists(schema_cols, table, k_col) or (table == "snapchat_posts" and _column_exists(schema_cols, table, "search_term")):
                    pname = f"k_{table}"
                    expr = _keyword_expr(table, k_col or "keyword", schema_cols)
                    norm_keywords = [k.lstrip("#").strip().lower() for k in keywords_clean if k.lstrip("#").strip()]
                    if norm_keywords:
                        conditions.append(f'LOWER(LTRIM({expr}, \'#\')) IN :{pname}')
                        global_params[pname] = tuple(norm_keywords)
                else:
                    continue

            # 4. Channels filter (case-insensitive, tolerant of leading '@')
            if channels_clean:
                c_col = cfg.get("channel_col")
                if _column_exists(schema_cols, table, c_col):
                    pname = f"c_{table}"
                    norm_channels = [c.lstrip("@").strip().lower() for c in channels_clean if c.lstrip("@").strip()]
                    if norm_channels:
                        conditions.append(
                            f'LOWER(LTRIM(TRIM(CAST("{table}"."{c_col}" AS text)), \'@\')) IN :{pname}'
                        )
                        global_params[pname] = tuple(norm_channels)
                else:
                    continue

            # 5. Language filter
            if languages_clean:
                pname = f"l_{table}"
                has_lang = _column_exists(schema_cols, table, "language")
                has_det_lang = _column_exists(schema_cols, table, "detected_language")
                lang_parts = []
                if has_lang:
                    lang_parts.append(f'LOWER("{table}"."language") IN :{pname}')
                if has_det_lang:
                    lang_parts.append(f'LOWER("{table}"."detected_language") IN :{pname}')
                if lang_parts:
                    conditions.append("(" + " OR ".join(lang_parts) + ")")
                    global_params[pname] = tuple(languages_clean)
                else:
                    continue

            # 6. Date Range
            time_col = cfg.get("time_col")
            if from_date and _column_exists(schema_cols, table, time_col):
                pname = f"fd_{table}"
                conditions.append(f'"{table}"."{time_col}" >= :{pname}')
                global_params[pname] = f"{from_date} 00:00:00"

            if to_date and _column_exists(schema_cols, table, time_col):
                pname = f"td_{table}"
                conditions.append(f'"{table}"."{time_col}" <= :{pname}')
                global_params[pname] = f"{to_date} 23:59:59"

            where_str = ("WHERE " + " AND ".join(conditions)) if conditions else ""

            id_col = cfg["id_col"]
            h_col = cfg.get("handle_col")
            c_col = cfg.get("channel_col")
            k_col = cfg.get("keyword_col")
            url_col = cfg.get("url_col")
            text_cols = cfg.get("text_cols", [])
            trans_cols = cfg.get("translated_cols", [])

            like_col = next((c for c in ['like_count', 'likes_count', 'likes', 'reactions_count', 'reaction_count', 'digg_count', 'favourites_count', 'score', 'attitudes_count', 'video_like_count'] if _column_exists(schema_cols, table, c)), None)
            share_col = next((c for c in ['retweet_count', 'shares_count', 'share_count', 'reblogs_count', 'reposts_count', 'forwards'] if _column_exists(schema_cols, table, c)), None)
            comment_col = next((c for c in ['reply_count', 'comments_count', 'comment_count', 'replies_count', 'video_comment_count'] if _column_exists(schema_cols, table, c)), None)
            view_col = next((c for c in ['views', 'view_count', 'play_count', 'video_view_count', 'impression_count'] if _column_exists(schema_cols, table, c)), None)

            kw_select = "NULL as _keyword"
            if _column_exists(schema_cols, table, k_col) or (table == "snapchat_posts" and _column_exists(schema_cols, table, "search_term")):
                kw_select = f'{_keyword_expr(table, k_col or "keyword", schema_cols)} as _keyword'

            if table == "truecaller_numbers":
                extra_json_expr = f'row_to_json(public."{table}".*)::text as _extra_json'
                author_expr = 'COALESCE(NULLIF(TRIM("caller_name"), \'\'), "e164", "input_number") as _author'
                text0_expr = 'CONCAT_WS(\' | \', "e164", "caller_name", "carrier", "location", "country_name", "line_type") as _text_0'
            elif table == "facebook_posts" and _column_exists(schema_cols, table, "attachments_captions"):
                extra_json_expr = 'json_build_object(\'attachment_captions\', "attachments_captions")::text as _extra_json'
                author_expr = f'CAST("{h_col}" as text) as _author' if _column_exists(schema_cols, table, h_col) else "NULL as _author"
                text0_expr = f'CAST("{text_cols[0]}" as text) as _text_0' if (len(text_cols) > 0 and _column_exists(schema_cols, table, text_cols[0])) else "NULL as _text_0"
            elif table == "youtube_videos" and _column_exists(schema_cols, table, "transcript_text"):
                extra_json_expr = 'json_build_object(\'has_transcript\', ("transcript_text" IS NOT NULL AND "transcript_text" <> \'\'), \'transcript_language\', "transcript_language")::text as _extra_json'
                author_expr = f'CAST("{h_col}" as text) as _author' if _column_exists(schema_cols, table, h_col) else "NULL as _author"
                text0_expr = f'CAST("{text_cols[0]}" as text) as _text_0' if (len(text_cols) > 0 and _column_exists(schema_cols, table, text_cols[0])) else "NULL as _text_0"
            elif table == "baidu_images":
                extra_json_expr = 'json_build_object(\'image_url\', "image_url", \'thumb_url\', "thumb_url", \'category\', "category", \'source_site\', "source_site")::text as _extra_json'
                author_expr = f'CAST("{h_col}" as text) as _author' if _column_exists(schema_cols, table, h_col) else "NULL as _author"
                text0_expr = f'CAST("{text_cols[0]}" as text) as _text_0' if (len(text_cols) > 0 and _column_exists(schema_cols, table, text_cols[0])) else "NULL as _text_0"
            else:
                extra_json_expr = "NULL as _extra_json"
                author_expr = f'CAST("{h_col}" as text) as _author' if _column_exists(schema_cols, table, h_col) else "NULL as _author"
                text0_expr = f'CAST("{text_cols[0]}" as text) as _text_0' if (len(text_cols) > 0 and _column_exists(schema_cols, table, text_cols[0])) else "NULL as _text_0"

            safe_label = str(cfg["label"]).replace("'", "''")
            safe_icon = str(cfg.get("icon", "📱")).replace("'", "''")

            select_fields = [
                f"'{table}' as _table",
                f"'{safe_label}' as _platform_label",
                f"'{safe_icon}' as _platform_icon",
                f'CAST("{id_col}" as text) as _id',
                author_expr,
                f'CAST("{c_col}" as text) as _channel' if _column_exists(schema_cols, table, c_col) else "NULL as _channel",
                kw_select,
                f'CAST("{time_col}" as timestamptz) as _time' if _column_exists(schema_cols, table, time_col) else "NULL as _time",
                f'CAST("{url_col}" as text) as _url' if _column_exists(schema_cols, table, url_col) else "NULL as _url",
                'CAST("language" as text) as language' if _column_exists(schema_cols, table, "language") else "NULL as language",
                'CAST("detected_language" as text) as detected_language' if _column_exists(schema_cols, table, "detected_language") else "NULL as detected_language",
                text0_expr,
                f'CAST("{text_cols[1]}" as text) as _text_1' if (len(text_cols) > 1 and _column_exists(schema_cols, table, text_cols[1])) else "NULL as _text_1",
                f'CAST("{trans_cols[0]}" as text) as _translated_0' if (len(trans_cols) > 0 and _column_exists(schema_cols, table, trans_cols[0])) else "NULL as _translated_0",
                f'CAST("{trans_cols[1]}" as text) as _translated_1' if (len(trans_cols) > 1 and _column_exists(schema_cols, table, trans_cols[1])) else "NULL as _translated_1",
                f'COALESCE(CAST("{like_col}" as bigint), 0) as _likes' if like_col else "0 as _likes",
                f'COALESCE(CAST("{share_col}" as bigint), 0) as _shares' if share_col else "0 as _shares",
                f'COALESCE(CAST("{comment_col}" as bigint), 0) as _comments' if comment_col else "0 as _comments",
                f'COALESCE(CAST("{view_col}" as bigint), 0) as _views' if view_col else "0 as _views",
                extra_json_expr,
            ]

            sub_limit = offset + page_size
            sub_order = f'ORDER BY "{time_col}" DESC NULLS LAST' if _column_exists(schema_cols, table, time_col) else ""
            table_select_queries.append(
                f'(SELECT {", ".join(select_fields)} FROM public."{table}" {where_str} {sub_order} LIMIT {sub_limit})'
            )
            table_count_queries.append(
                f'(SELECT COUNT(*) as cnt FROM public."{table}" {where_str})'
            )

        if not table_select_queries:
            return {
                "posts": [],
                "page": page,
                "page_size": page_size,
                "total_rows": 0,
                "total_pages": 1,
            }

        has_row_filter = bool(
            search_clean
            or handles_clean
            or keywords_clean
            or channels_clean
            or languages_clean
            or numbers_clean
            or from_date
            or to_date
        )
        if not has_row_filter:
            cached_counts = get_row_counts()
            total_rows = sum(cached_counts.get(t, 0) for t in target_tables)
        else:
            count_sql = f"SELECT SUM(cnt) FROM ({' UNION ALL '.join(table_count_queries)}) counts_sub"
            total_rows_val = conn.execute(text(count_sql), global_params).scalar()
            total_rows = int(total_rows_val) if total_rows_val is not None else 0
        total_pages = max(1, math.ceil(total_rows / page_size))

        union_data_sql = f"""
            SELECT * FROM ({' UNION ALL '.join(table_select_queries)}) combined_posts
            ORDER BY _time DESC NULLS LAST
            LIMIT :limit OFFSET :offset
        """
        raw_rows = conn.execute(text(union_data_sql), global_params).mappings().fetchall()
        posts = []
        for r in raw_rows:
            d = dict(r)
            if d.get("_time") and hasattr(d["_time"], "isoformat"):
                d["_time"] = d["_time"].isoformat()
            extra_raw = d.pop("_extra_json", None)
            if extra_raw:
                try:
                    d["_extra"] = json.loads(extra_raw)
                except Exception:
                    d["_extra"] = None
            else:
                d["_extra"] = None
            posts.append(d)

        try:
            _annotate_comment_availability(conn, posts, schema_cols)
        except Exception:
            for _p in posts:
                _p.setdefault("_comments_available", 0)

    res = {
        "posts": posts,
        "page": page,
        "page_size": page_size,
        "total_rows": total_rows,
        "total_pages": total_pages,
    }
    if not has_any_filter and page == 1 and page_size == PAGE_SIZE_DEFAULT:
        _DEFAULT_POSTS_CACHE = (res, now)
    return res


def update_translation(table: str, post_id: Any, field_name: str, new_text: str) -> bool:
    table_configs, _, schema_cols = get_live_registry()
    if table not in table_configs:
        raise ValueError(f"Unknown table: {table}")

    cfg = table_configs[table]
    id_col = cfg["id_col"]

    with engine.begin() as conn:
        if not _column_exists(schema_cols, table, field_name):
            raise ValueError(f"Column {field_name} does not exist in table {table}")

        id_type = conn.execute(
            text(
                "SELECT data_type FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = :t AND column_name = :c"
            ),
            {"t": table, "c": id_col}
        ).scalar()

        if id_type in ("integer", "bigint", "smallint"):
            try:
                pid = int(post_id)
            except Exception:
                pid = post_id
        else:
            pid = str(post_id)

        sql = f'UPDATE public."{table}" SET "{field_name}" = :val WHERE "{id_col}" = :id'
        res = conn.execute(text(sql), {"val": new_text, "id": pid})
        return res.rowcount > 0


# ─────────────────────────────────────────────────────────────────────────────
# Scraped comments / replies (only where the text is actually stored in the DB)
# ─────────────────────────────────────────────────────────────────────────────

# JSONB comment arrays stored on the post row itself: table -> (id_col, jsonb_col, json path of text)
_JSONB_COMMENT_SOURCES = {
    "snapchat_posts": ("id", "top_comments"),
    "linkedin_posts": ("id", "comments"),
    "instagram_posts": ("id", "comments_data"),
    "facebook_posts": ("post_id", "comments"),
}

# Reply rows stored as separate rows in the same (or sibling) tables
_TWITTER_TABLES = ("twitter_posts", "x_posts")


def _jsonb_count_expr(col: str) -> str:
    return (
        f"CASE WHEN jsonb_typeof(\"{col}\") = 'array' "
        f"THEN jsonb_array_length(jsonb_path_query_array(\"{col}\", '$[*].text')) ELSE 0 END"
    )


def _annotate_comment_availability(conn, posts: List[Dict[str, Any]], schema_cols: Dict[str, set]) -> None:
    """Sets `_comments_available` (number of scraped comment/reply texts we can show) on each post."""
    by_table: Dict[str, List[Dict[str, Any]]] = {}
    for p in posts:
        p["_comments_available"] = 0
        by_table.setdefault(p.get("_table"), []).append(p)

    for table, items in by_table.items():
        ids = [str(p["_id"]) for p in items]
        counts: Dict[str, int] = {}

        if table in _JSONB_COMMENT_SOURCES and _column_exists(schema_cols, table, _JSONB_COMMENT_SOURCES[table][1]):
            id_col, col = _JSONB_COMMENT_SOURCES[table]
            rows = conn.execute(
                text(
                    f'SELECT CAST("{id_col}" AS text), {_jsonb_count_expr(col)} FROM public."{table}" '
                    f'WHERE CAST("{id_col}" AS text) = ANY(:ids)'
                ),
                {"ids": ids},
            ).fetchall()
            counts = {r[0]: int(r[1] or 0) for r in rows}

        elif table == "youtube_videos":
            rows = conn.execute(
                text("SELECT video_id, COUNT(*) FROM public.youtube_comments WHERE video_id = ANY(:ids) GROUP BY video_id"),
                {"ids": ids},
            ).fetchall()
            counts = {r[0]: int(r[1]) for r in rows}

        elif table == "youtube_comments":
            rows = conn.execute(
                text("SELECT parent_comment_id, COUNT(*) FROM public.youtube_comments WHERE parent_comment_id = ANY(:ids) GROUP BY parent_comment_id"),
                {"ids": ids},
            ).fetchall()
            counts = {r[0]: int(r[1]) for r in rows}

        elif table in _TWITTER_TABLES:
            for src in _TWITTER_TABLES:
                if src not in schema_cols:
                    continue
                rows = conn.execute(
                    text(
                        f"SELECT k, COUNT(*) FROM unnest(CAST(:ids AS text[])) k "
                        f"JOIN public.\"{src}\" r ON r.is_reply AND CAST(r.tweet_id AS text) <> k "
                        f"AND (CAST(r.parent_tweet_id AS text) = k OR CAST(r.conversation_id AS text) = k) GROUP BY k"
                    ),
                    {"ids": ids},
                ).fetchall()
                for k, c in rows:
                    counts[k] = counts.get(k, 0) + int(c)

        elif table == "reddit_posts":
            rows = conn.execute(
                text(
                    "SELECT CAST(p.id AS text), COUNT(*) FROM public.reddit_posts p "
                    "JOIN public.reddit_posts r ON r.is_reply AND r.id <> p.id "
                    "AND (CAST(r.parent_post_id AS text) = CAST(p.post_id AS text) OR CAST(r.conversation_id AS text) = CAST(p.post_id AS text)) "
                    "WHERE CAST(p.id AS text) = ANY(:ids) GROUP BY p.id"
                ),
                {"ids": ids},
            ).fetchall()
            counts = {r[0]: int(r[1]) for r in rows}

        else:
            continue

        for p in items:
            p["_comments_available"] = counts.get(str(p["_id"]), 0)


def _iso(v: Any) -> Optional[str]:
    if v is None:
        return None
    return v.isoformat() if hasattr(v, "isoformat") else str(v)


def _norm_comment(
    cid: Any, author: Any, body: Any, translated: Any = None, likes: Any = None,
    published: Any = None, is_reply: bool = False, parent_id: Any = None,
) -> Dict[str, Any]:
    return {
        "id": None if cid is None else str(cid),
        "author": None if author is None else str(author),
        "text": body or "",
        "translated_text": translated or None,
        "likes": int(likes) if isinstance(likes, (int, float)) else (int(likes) if str(likes or "").isdigit() else 0),
        "published_at": _iso(published),
        "is_reply": bool(is_reply),
        "parent_id": None if parent_id is None else str(parent_id),
        "replies": [],
    }


def _jsonb_comments(conn, table: str, post_id: str, limit: int, offset: int) -> Dict[str, Any]:
    id_col, col = _JSONB_COMMENT_SOURCES[table]
    raw = conn.execute(
        text(f'SELECT "{col}" FROM public."{table}" WHERE CAST("{id_col}" AS text) = :id LIMIT 1'),
        {"id": post_id},
    ).scalar()
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raw = []
    entries = [e for e in (raw or []) if isinstance(e, dict) and (e.get("text") or "").strip()]

    items: List[Dict[str, Any]] = []
    stack: Dict[int, Dict[str, Any]] = {}  # facebook depth nesting
    for idx, e in enumerate(entries):
        author = e.get("author")
        if isinstance(author, dict):
            author = author.get("name") or author.get("id")
        likes = e.get("likes", e.get("like_count", e.get("reactions_count")))
        depth = e.get("depth") if isinstance(e.get("depth"), int) else 0
        node = _norm_comment(
            e.get("id") or e.get("reply_id") or f"{post_id}-{idx}",
            author, e.get("text"), e.get("translated_text"), likes,
            e.get("published_at") or e.get("date") or e.get("created_at"), depth > 0,
        )
        if table == "snapchat_posts" and e.get("reply_count"):
            node["reply_count"] = e.get("reply_count")
        stack[depth] = node
        if depth > 0 and (depth - 1) in stack:
            parent = stack[depth - 1]
            node["parent_id"] = parent["id"]
            parent["replies"].append(node)
        else:
            items.append(node)

    total = len(items)
    return {"total": total, "total_with_replies": len(entries), "items": items[offset:offset + limit]}


def get_post_comments(table: str, post_id: str, limit: int = 50, offset: int = 0) -> Dict[str, Any]:
    """Returns the scraped comments / replies stored for one post (only where text exists in DB)."""
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    post_id = str(post_id)
    table_configs, _, schema_cols = get_live_registry()
    if table not in table_configs:
        raise ValueError(f"Unknown table: {table}")

    with engine.connect() as conn:
        if table in _JSONB_COMMENT_SOURCES:
            return _jsonb_comments(conn, table, post_id, limit, offset)

        if table in ("youtube_videos", "youtube_comments"):
            if table == "youtube_videos":
                top_where = (
                    "c.video_id = :id AND (c.parent_comment_id IS NULL OR NOT EXISTS "
                    "(SELECT 1 FROM public.youtube_comments pc WHERE pc.comment_id = c.parent_comment_id))"
                )
            else:
                top_where = "c.parent_comment_id = :id"
            total = conn.execute(text(f"SELECT COUNT(*) FROM public.youtube_comments c WHERE {top_where}"), {"id": post_id}).scalar() or 0
            cols = (
                "c.comment_id, c.author_display_name, c.comment_text, c.translated_comment_text, "
                "c.like_count, c.published_at, c.is_reply, c.parent_comment_id"
            )
            top_rows = conn.execute(
                text(
                    f"SELECT {cols} FROM public.youtube_comments c WHERE {top_where} "
                    f"ORDER BY c.like_count DESC NULLS LAST, c.published_at DESC NULLS LAST LIMIT :lim OFFSET :off"
                ),
                {"id": post_id, "lim": limit, "off": offset},
            ).fetchall()
            items = [
                _norm_comment(r[0], r[1], r[2], r[3], r[4], r[5], bool(r[6]), r[7]) for r in top_rows
            ]
            by_id = {it["id"]: it for it in items}
            if by_id and table == "youtube_videos":
                rep_rows = conn.execute(
                    text(
                        f"SELECT {cols} FROM public.youtube_comments c WHERE c.parent_comment_id = ANY(:pids) "
                        f"ORDER BY c.published_at ASC NULLS LAST LIMIT 1000"
                    ),
                    {"pids": list(by_id.keys())},
                ).fetchall()
                for r in rep_rows:
                    node = _norm_comment(r[0], r[1], r[2], r[3], r[4], r[5], True, r[7])
                    parent = by_id.get(str(r[7]))
                    if parent is not None:
                        parent["replies"].append(node)
            return {"total": int(total), "items": items}

        if table in _TWITTER_TABLES:
            row_union = []
            for src in _TWITTER_TABLES:
                if src not in schema_cols:
                    continue
                trans = "translated_text" if _column_exists(schema_cols, src, "translated_text") else "NULL"
                row_union.append(
                    f"SELECT CAST(r.tweet_id AS text) AS cid, r.author_username AS author, r.text AS body, "
                    f"{'r.' + trans if trans != 'NULL' else 'NULL'} AS trans, r.like_count AS likes, r.posted_at AS ts, "
                    f"CAST(r.parent_tweet_id AS text) AS parent FROM public.\"{src}\" r "
                    f"WHERE r.is_reply AND CAST(r.tweet_id AS text) <> :id "
                    f"AND (CAST(r.parent_tweet_id AS text) = :id OR CAST(r.conversation_id AS text) = :id)"
                )
            sql = " UNION ".join(row_union)
            total = conn.execute(text(f"SELECT COUNT(*) FROM ({sql}) q"), {"id": post_id}).scalar() or 0
            rows = conn.execute(
                text(f"SELECT * FROM ({sql}) q ORDER BY ts ASC NULLS LAST LIMIT :lim OFFSET :off"),
                {"id": post_id, "lim": limit, "off": offset},
            ).fetchall()
            items = [_norm_comment(r[0], r[1], r[2], r[3], r[4], r[5], True, r[6]) for r in rows]
            return {"total": int(total), "items": items}

        if table == "reddit_posts":
            where = (
                "r.is_reply AND r.id <> p.id AND CAST(p.id AS text) = :id AND "
                "(CAST(r.parent_post_id AS text) = CAST(p.post_id AS text) OR CAST(r.conversation_id AS text) = CAST(p.post_id AS text))"
            )
            base = "FROM public.reddit_posts p JOIN public.reddit_posts r ON TRUE"
            total = conn.execute(text(f"SELECT COUNT(*) {base} WHERE {where}"), {"id": post_id}).scalar() or 0
            rows = conn.execute(
                text(
                    f"SELECT CAST(r.id AS text), r.author, COALESCE(NULLIF(r.body, ''), r.title), r.translated_body, "
                    f"r.score, r.posted_at, r.parent_post_id {base} WHERE {where} "
                    f"ORDER BY r.posted_at ASC NULLS LAST LIMIT :lim OFFSET :off"
                ),
                {"id": post_id, "lim": limit, "off": offset},
            ).fetchall()
            items = [_norm_comment(r[0], r[1], r[2], r[3], r[4], r[5], True, r[6]) for r in rows]
            return {"total": int(total), "items": items}

    return {"total": 0, "items": []}


def get_youtube_transcript(post_id: str) -> Dict[str, Any]:
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT transcript_text, transcript_language, transcript_word_count FROM public.youtube_videos "
                "WHERE video_id = :id LIMIT 1"
            ),
            {"id": str(post_id)},
        ).fetchone()
    if not row or not row[0]:
        return {"available": False, "transcript_text": "", "language": None, "word_count": 0}
    return {"available": True, "transcript_text": row[0], "language": row[1], "word_count": row[2] or 0}
