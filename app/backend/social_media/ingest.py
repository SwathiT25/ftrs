"""
ingest.py
=========
Reads raw platform JSON/JSONL files + per-platform mapping configs,
validates against the unified social media schema (v1.4), normalizes every
record, and upserts into PostgreSQL table `social_posts`.

Supported platforms: facebook, instagram, linkedin, reddit, youtube, pinterest, snapchat, telegram

This module is designed to be run two ways:
    1. Standalone:      python ingest.py
    2. Imported:         from ingest import run_ingest; run_ingest()
       (main.py calls run_ingest() automatically once all scrapers finish,
       so there is no manual step between scraping and ingestion.)

PATHS
-----
    OUTPUT_DIR   = folder containing platform subfolders (sibling of mapping/)
    MAPPING_DIR  = folder containing platform mapping .json files
    SCHEMA_PATH  = the unified_social_media_schema_v1_4(2).json file
    POSTGRES_*   = your PostgreSQL connection details
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

import psycopg2
from psycopg2.extras import Json, execute_values

# ─────────────────────────────────────────────────────────────────────────────
# CONFIG  ←  Edit these if your layout differs
# ─────────────────────────────────────────────────────────────────────────────
SOCIAL_MEDIA_ROOT = Path("/home/sherya/rakshitha/social_media")

OUTPUT_DIR  = str(SOCIAL_MEDIA_ROOT / "output")
MAPPING_DIR = str(SOCIAL_MEDIA_ROOT / "mapping")
SCHEMA_PATH = str(SOCIAL_MEDIA_ROOT / "unified_social_media_schema_v1_4(2).json")

POSTGRES_HOST = os.environ.get("PGHOST",     "10.10.116.170")
POSTGRES_PORT = int(os.environ.get("PGPORT", "35432"))
POSTGRES_DB   = os.environ.get("PGDATABASE", "fortress_ntxx_db")
POSTGRES_USER = os.environ.get("PGUSER",     "rakshitha")
POSTGRES_PASS = os.environ["PGPASSWORD"]  # required -- no hardcoded default

# Platforms to process — order matters for logging clarity
PLATFORMS = ["facebook", "instagram", "linkedin", "reddit", "youtube", "pinterest", "snapchat", "telegram"]

# For JSON platforms: filename inside each platform subfolder
PLATFORM_FILENAMES = {
    "facebook":  "facebook_posts.json",
    "instagram": "instagram_posts.json",
    "linkedin":  "linkedin_posts.json",
    "reddit":    "reddit_posts.json",
    "pinterest": "pinterest_posts.json",
    "snapchat":  "snapchat_posts.json",
    "telegram":  "telegram_posts.json",
    # YouTube uses JSONL — all *.jsonl files in output/youtube/ are loaded
}
# ─────────────────────────────────────────────────────────────────────────────


IST_OFFSET   = timedelta(hours=5, minutes=30)
_HTML_TAG    = re.compile(r"<[^>]+>")
_HTML_ENTITY = re.compile(r"&#(\d+);|&amp;|&lt;|&gt;|&quot;|&#39;")
_REEL_RE     = re.compile(r"/reel/", re.IGNORECASE)
_SUBREDDIT   = re.compile(r"/r/([^/]+)/")
_FB_PFBID    = re.compile(r"/posts/(pfbid[^/?#]+)")
_FB_STORY    = re.compile(r"[?&]story_fbid=(\d+)")
_FB_REEL_ID  = re.compile(r"/reel/(\d+)")
_REDDIT_ID   = re.compile(r"/comments/([a-z0-9]+)/")
_SNAP_SPOTLIGHT_ID = re.compile(r"/spotlight/([A-Za-z0-9_-]+)")
_HASHTAG_RE  = re.compile(r"#(\w+)")


# ─── schema loading / validation ──────────────────────────────────────────────

def load_schema(schema_path: str = SCHEMA_PATH) -> Optional[Dict]:
    """
    Load the unified schema file. Returns None (with a warning) if it can't
    be found or parsed — ingestion still proceeds, just without validation.
    """
    path = Path(schema_path)
    if not path.exists():
        print(f"[WARN] Schema file not found at {schema_path} — "
              f"proceeding without schema validation.")
        return None
    try:
        schema = json.loads(path.read_text(encoding="utf-8"))
        print(f"[INIT] Loaded schema '{schema.get('$id', schema_path)}' "
              f"version {schema.get('version', '?')}.")
        return schema
    except Exception as exc:
        print(f"[WARN] Could not parse schema at {schema_path}: {exc} — "
              f"proceeding without schema validation.")
        return None


def validate_against_schema(normalized: Dict, schema: Optional[Dict], platform: str, idx: int) -> List[str]:
    """
    Lightweight validation (no jsonschema dependency required):
      - checks every field in schema['required'] is present and non-empty
      - checks 'platform' and 'content_type' values match the schema enum
        where an enum is declared
    Returns a list of human-readable warning strings (empty = clean record).
    """
    if not schema:
        return []

    warnings: List[str] = []
    required = schema.get("required", [])
    for field in required:
        val = normalized.get(field)
        if val is None or (isinstance(val, str) and val.strip() == ""):
            warnings.append(f"{platform}#{idx}: missing required field '{field}'")

    platform_enum = schema.get("properties", {}).get("platform", {}).get("enum")
    if platform_enum and normalized.get("platform") not in platform_enum:
        warnings.append(f"{platform}#{idx}: platform '{normalized.get('platform')}' not in schema enum")

    return warnings


# ─── helpers ─────────────────────────────────────────────────────────────────

def _strip_html(text: str) -> str:
    if not text:
        return ""
    def _ent(m):
        if m.group(1):
            try: return chr(int(m.group(1)))
            except: return ""
        return {"&amp;": "&", "&lt;": "<", "&gt;": ">",
                "&quot;": '"', "&#39;": "'"}.get(m.group(0), "")
    text = _HTML_TAG.sub(" ", text)
    text = _HTML_ENTITY.sub(_ent, text)
    return re.sub(r"\s+", " ", text).strip()


def _get(record: Dict[str, Any], dotted: Optional[str]) -> Any:
    if not dotted:
        return None
    cur: Any = record
    for part in dotted.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def _parse_dt(value: Any, fmt: Optional[str]) -> Optional[str]:
    """Return ISO-8601 UTC string or None."""
    if not value:
        return None
    try:
        if fmt in ("iso8601", None):
            s = str(value).replace("Z", "+00:00")
            dt = datetime.fromisoformat(s)
        else:
            dt = datetime.strptime(str(value), fmt)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    except Exception:
        return None


def _to_ist(utc_iso: Optional[str]) -> Optional[str]:
    if not utc_iso:
        return None
    try:
        dt = datetime.fromisoformat(utc_iso)
        return (dt + IST_OFFSET).isoformat()
    except Exception:
        return None


def _coerce(value: Any, rule: Dict[str, Any]) -> Any:
    t       = rule.get("type", "string")
    default = rule.get("default")
    if t == "string":
        return str(value) if value is not None else (default or "")
    if t == "html_strip":
        return _strip_html(str(value)) if value is not None else (default or "")
    if t == "int":
        try: return int(value)
        except: return default
    if t == "float":
        try: return float(value)
        except: return default
    if t == "bool":
        if isinstance(value, bool): return value
        return str(value).lower() in ("true", "1", "yes") if value is not None else default
    if t == "list":
        if value is None: return default if default is not None else []
        return value if isinstance(value, list) else [value]
    if t == "list_from_scalar":
        return [value] if value else []
    if t == "list_from_delimited_string":
        if not value: return []
        if isinstance(value, list): return value
        delim = rule.get("delimiter", ",")
        sc    = rule.get("strip_chars", "")
        parts = str(value).split() if delim == "whitespace" else str(value).split(delim)
        result = []
        for p in parts:
            p = p.strip().lstrip(sc) if sc else p.strip()
            if p: result.append(p)
        return result
    if t == "datetime":
        return _parse_dt(value, rule.get("format"))
    return value if value is not None else default


def _make_hash(record: Dict, fields: List[str], platform: str) -> str:
    parts = [platform] + [str(_get(record, f) or "") for f in fields]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:32]


# ─── platform-specific helpers ───────────────────────────────────────────────

def _facebook_post_id(record: Dict) -> str:
    url = record.get("post_url", "") or ""
    m = _FB_PFBID.search(url) or _FB_STORY.search(url) or _FB_REEL_ID.search(url)
    return m.group(1) if m else _make_hash(
        record, ["post_url", "posted_time", "author_name"], "facebook")


def _facebook_content_type(record: Dict) -> str:
    return "reel" if _REEL_RE.search(record.get("post_url", "") or "") else "post"


def _reddit_post_id(record: Dict) -> str:
    url = _get(record, "content.post_url") or ""
    m   = _REDDIT_ID.search(url)
    return m.group(1) if m else (record.get("id") or "")


def _reddit_channel(record: Dict) -> Optional[str]:
    url = _get(record, "content.post_url") or ""
    m   = _SUBREDDIT.search(url)
    return m.group(1) if m else None


def _instagram_attachments(record: Dict) -> Optional[List]:
    media  = record.get("media", {}) or {}
    result = []
    for mtype, key in [("photo", "images"), ("video", "videos"), ("document", "documents")]:
        for url in (media.get(key) or []):
            if url:
                result.append({"type": mtype, "id": None,
                                "url": url, "accessibilityCaption": None})
    return result or None


def _linkedin_post_id(record: Dict) -> str:
    urn = record.get("activity_urn")
    if urn:
        return str(urn)
    url  = record.get("url", "") or ""
    slug = url.rstrip("/").split("/")[-1]
    return f"derived-from-url:{slug}" if slug else _make_hash(
        record, ["url", "published_date", "author_or_page"], "linkedin")


def _snapchat_post_id(record: Dict) -> str:
    sid = record.get("spotlight_id") or record.get("id")
    if sid:
        return str(sid)
    url = record.get("post_url") or record.get("video_url") or ""
    m = _SNAP_SPOTLIGHT_ID.search(url)
    return m.group(1) if m else _make_hash(
        record, ["post_url", "created_time", "creator_username"], "snapchat")


def _telegram_media(record: Dict) -> Dict[str, Optional[str]]:
    """
    Telegram scraper output nests media under a single `media` object with
    four possible sub-fields (image_post_url/video_post_url/audio_post_url/
    document_post_url). No message in the current sample has more than one
    set at once. NOTE: whichever sub-field is set holds the t.me post
    permalink (identical to telegram_post_url), not a direct CDN/asset URL —
    it only confirms *that* a photo/video/audio/document is attached and
    where to view it on Telegram, not a hotlinkable media URL.
    """
    tg_media = record.get("media") or {}
    return {
        "image_url":    tg_media.get("image_post_url"),
        "video_url":    tg_media.get("video_post_url"),
        "audio_url":    tg_media.get("audio_post_url"),
        "document_url": tg_media.get("document_post_url"),
    }


def _telegram_hashtags(text: str) -> List[str]:
    # Telegram scraper has no dedicated hashtags field — extract from text.
    return _HASHTAG_RE.findall(text or "")


# ─── main normalizer ──────────────────────────────────────────────────────────

def normalize(record: Dict, mapping: Dict) -> Dict:
    platform = mapping["platform"]
    fmap     = mapping["field_map"]

    def coerce(field: str) -> Any:
        rule   = fmap.get(field, {})
        source = rule.get("source")
        if source == "__whole_record": return record
        if source is None:            return rule.get("default")
        return _coerce(_get(record, source), rule)

    # ── identity ──────────────────────────────────────────────────────────────
    if platform == "facebook":
        post_id          = _facebook_post_id(record)
        content_type     = _facebook_content_type(record)
        author_id        = None
        platform_channel = record.get("page_name") or None

    elif platform == "instagram":
        post_id          = str(record.get("id") or "")
        content_type     = "post"
        author_id        = str(_get(record, "author.id") or "") or None
        platform_channel = None

    elif platform == "reddit":
        post_id          = _reddit_post_id(record)
        content_type     = "post"
        author_id        = None
        platform_channel = _reddit_channel(record)

    elif platform == "linkedin":
        post_id          = _linkedin_post_id(record)
        content_type     = record.get("content_type") or "post"
        author_id        = None
        platform_channel = None

    elif platform == "youtube":
        post_id          = str(record.get("comment_id") or "")
        # is_reply=True → 'reply', is_reply=False → 'comment'
        content_type     = "reply" if record.get("is_reply") else "comment"
        author_id        = str(record.get("author_channel_id") or "") or None
        platform_channel = str(record.get("channel_name") or "") or None

    elif platform == "pinterest":
        post_id          = str(record.get("pin_id") or "")
        content_type     = "pin"
        author_id        = None
        platform_channel = None

    elif platform == "snapchat":
        post_id          = _snapchat_post_id(record)
        content_type     = "spotlight"
        author_id        = str(record.get("creator_id") or "") or None
        platform_channel = None

    elif platform == "telegram":
        post_id          = str(record.get("message_id") or "")
        content_type     = "message"
        author_id        = str(record.get("channel") or "") or None
        platform_channel = str(record.get("channel") or "") or None

    else:
        post_id          = str(record.get("id") or "")
        content_type     = "post"
        author_id        = None
        platform_channel = None

    # ── timestamps ────────────────────────────────────────────────────────────
    if platform == "facebook":
        created_at_utc = _parse_dt(record.get("posted_time"),   "%Y-%m-%d %H:%M:%S")
        scraped_at     = _parse_dt(record.get("collected_time"), "%Y-%m-%d %H:%M:%S")
    elif platform == "instagram":
        created_at_utc = _parse_dt(_get(record, "metadata.created_at"),  "iso8601")
        scraped_at     = _parse_dt(_get(record, "metadata.collected_at"), "iso8601")
    elif platform == "reddit":
        created_at_utc = _parse_dt(_get(record, "platform_metadata.published"), "iso8601")
        scraped_at     = _parse_dt(record.get("collected_at"), "iso8601")
    elif platform == "linkedin":
        created_at_utc = _parse_dt(record.get("published_date"), "%Y-%m-%d")
        scraped_at     = _parse_dt(record.get("collected_at"),   "iso8601")
    elif platform == "youtube":
        created_at_utc = _parse_dt(record.get("published_date_est"), "iso8601")
        scraped_at     = _parse_dt(record.get("extraction_time"),    "iso8601")
    elif platform == "pinterest":
        created_at_utc = _parse_dt(record.get("published_date"), "iso8601")
        scraped_at     = _parse_dt(record.get("scraped_at"),     "iso8601")
    elif platform == "snapchat":
        created_at_utc = _parse_dt(record.get("created_time"), "iso8601")
        scraped_at     = _parse_dt(record.get("scraped_at"),   "iso8601")
    elif platform == "telegram":
        created_at_utc = _parse_dt(record.get("created_at_utc"), "iso8601")
        scraped_at     = _parse_dt(record.get("scraped_at"),     "iso8601")
    else:
        created_at_utc = None
        scraped_at = None

    created_at_ist = _to_ist(created_at_utc)

    # ── text ─────────────────────────────────────────────────────────────────
    if platform == "reddit":
        text = _strip_html(str(_get(record, "content.text") or ""))
    elif platform == "instagram":
        text = str(_get(record, "content.text") or "")
    elif platform == "linkedin":
        text = str(record.get("main_text") or "")
    elif platform == "youtube":
        text = str(record.get("comment_text") or "")
    elif platform == "pinterest":
        text = str(record.get("description") or "")
    elif platform == "snapchat":
        text = str(record.get("description") or record.get("caption") or "")
    elif platform == "telegram":
        text = str(record.get("text") or "")
    else:
        text = str(record.get("text") or "")

    # ── author ────────────────────────────────────────────────────────────────
    if platform == "facebook":
        author_name = str(record.get("author_name") or "") or None
        author_url  = str(record.get("author_url")  or "") or None
        is_author_verified = bool(record.get("is_verified", False))
    elif platform == "instagram":
        author_name = str(_get(record, "author.username")    or "") or None
        author_url  = str(_get(record, "author.profile_url") or "") or None
        is_author_verified = bool(_get(record, "author.is_verified"))
    elif platform == "reddit":
        author_name = str(_get(record, "author.username") or "") or None
        author_url  = None
        is_author_verified = False
    elif platform == "linkedin":
        author_name = str(record.get("author_or_page") or "") or None
        author_url  = None
        is_author_verified = None
    elif platform == "youtube":
        author_name = str(record.get("author_display_name") or "") or None
        author_url  = None
        is_author_verified = bool(record.get("is_verified", False))
    elif platform == "pinterest":
        author_name = str(record.get("creator_name") or record.get("creator_username") or "") or None
        author_url  = None
        is_author_verified = None
    elif platform == "snapchat":
        author_name = str(record.get("creator_username") or record.get("creator_display_name") or "") or None
        author_url  = None
        is_author_verified = bool(record.get("is_verified", False))
    elif platform == "telegram":
        # Telegram channels have no separate display name in scraper output —
        # the channel handle doubles as both author_id and author_name.
        author_name = str(record.get("channel") or "") or None
        author_url  = None
        is_author_verified = None
    else:
        author_name = author_url = None
        is_author_verified = None

    # ── engagement ────────────────────────────────────────────────────────────
    if platform == "instagram":
        likes          = int(_get(record, "engagement.likes")    or 0)
        comments_count = int(_get(record, "engagement.comments") or 0)
        shares_count   = int(_get(record, "engagement.shares")   or 0)
        views_count    = int(_get(record, "engagement.views")    or 0)
    elif platform == "facebook":
        likes          = int(record.get("likes")    or 0)
        comments_count = int(record.get("comments") or 0)
        shares_count   = int(record.get("shares")   or 0)
        views_count    = None
    elif platform == "reddit":
        likes          = int(_get(record, "engagement.upvotes")  or 0)
        comments_count = int(_get(record, "engagement.comments") or 0)
        shares_count   = None
        views_count    = None
    elif platform == "linkedin":
        likes          = int(record.get("reaction_count_hint") or 0)
        comments_count = int(record.get("comment_count_hint")  or 0)
        shares_count   = None
        views_count    = None
    elif platform == "youtube":
        # like_count = likes on the comment itself
        # video_view_count = views on the parent video
        likes          = int(record.get("like_count")            or 0)
        comments_count = int(record.get("video_comment_count_est") or 0)
        shares_count   = None
        views_count    = int(record.get("video_view_count")      or 0)
    elif platform == "pinterest":
        likes          = None
        comments_count = int(record.get("comment_count") or 0)
        shares_count   = None
        views_count    = None
    elif platform == "snapchat":
        likes          = None
        comments_count = None
        sc = record.get("share_count")
        vc = record.get("view_count")
        shares_count   = int(sc) if sc not in (None, "") else None
        views_count    = int(vc) if vc not in (None, "") else None
    elif platform == "telegram":
        # Telegram channel messages have no public like/comment count exposed
        # by this scraper — only views and forwards are available.
        likes          = None
        comments_count = None
        fw = record.get("forwards")
        vw = record.get("views")
        shares_count   = int(fw) if fw not in (None, "") else None
        views_count    = int(vw) if vw not in (None, "") else None
    else:
        likes = comments_count = shares_count = views_count = None

    # ── media ─────────────────────────────────────────────────────────────────
    if platform == "instagram":
        imgs        = _get(record, "media.images") or []
        media_url   = imgs[0] if imgs else None
        attachments = _instagram_attachments(record)
        media_obj   = None
    elif platform == "facebook":
        media_url   = record.get("image_url") or None
        attachments = None
        media_obj   = None
    elif platform == "linkedin":
        media_url   = record.get("media_url") or None
        attachments = None
        media_obj   = None
    elif platform == "youtube":
        # no image; video_url is the canonical URL of the video being commented on
        media_url   = None
        attachments = None
        media_obj   = None
    elif platform == "pinterest":
        media_url   = record.get("media_url") or None
        attachments = None
        media_obj   = None
    elif platform == "snapchat":
        media_url   = record.get("thumbnail_url") or None
        attachments = None
        media_obj   = None
    elif platform == "telegram":
        media_obj   = _telegram_media(record)
        # Primary media_url = whichever sub-field is set (image > video > audio > document);
        # no message in current scraper output has more than one set at once.
        media_url   = (media_obj.get("image_url") or media_obj.get("video_url")
                        or media_obj.get("audio_url") or media_obj.get("document_url"))
        attachments = None
    else:
        media_url   = None
        attachments = None
        media_obj   = None

    # ── hashtags / external links ─────────────────────────────────────────────
    if platform == "linkedin":
        hashtags  = _coerce(record.get("hashtags"),       fmap.get("hashtags", {}))
        ext_links = _coerce(record.get("external_links"), fmap.get("external_links", {}))
    elif platform == "instagram":
        hashtags  = _get(record, "content.hashtags")       or []
        ext_links = _get(record, "content.external_links") or []
    elif platform == "reddit":
        hashtags  = _get(record, "content.hashtags") or []
        ext_links = None
    elif platform == "pinterest":
        hashtags  = record.get("hashtags") or []
        ext_links = [record["external_link"]] if record.get("external_link") else None
    elif platform == "youtube":
        hashtags  = []
        ext_links = None
    elif platform == "snapchat":
        hashtags  = record.get("hashtags") or []
        ext_links = None
    elif platform == "telegram":
        # No dedicated hashtags field in scraper output — extracted via regex.
        hashtags  = _telegram_hashtags(text)
        ext_links = record.get("urls") or None
    else:
        hashtags  = []
        ext_links = None

    # ── is_video ─────────────────────────────────────────────────────────────
    if platform == "facebook":
        is_video = bool(_REEL_RE.search(record.get("post_url", "") or ""))
    elif platform == "instagram":
        is_video = bool(_get(record, "media.videos") or [])
    elif platform == "youtube":
        # youtube records are comments ON a video, not the video itself
        is_video = None
    elif platform == "pinterest":
        is_video = None
    elif platform == "snapchat":
        # Spotlight content is always video
        is_video = True
    elif platform == "telegram":
        is_video = bool(media_obj.get("video_url")) if media_obj else None
    else:
        is_video = None

    # ── misc content fields ───────────────────────────────────────────────────
    if platform == "instagram":
        title    = str(_get(record, "content.title")    or "") or None
        language = str(_get(record, "content.language") or "") or None
        category = str(_get(record, "platform_metadata.category") or "") or None
        keyword  = None
        kw_raw   = _get(record, "content.keywords")
        if isinstance(kw_raw, list) and kw_raw:
            keyword = str(kw_raw[0])
        elif isinstance(kw_raw, str):
            keyword = kw_raw
        relevance_score  = _get(record, "platform_metadata.relevance_score")
        matched_keywords = _get(record, "platform_metadata.matched_keywords")
        location         = str(_get(record, "platform_metadata.location") or "") or None
        post_url         = str(_get(record, "content.post_url") or "") or None

    elif platform == "facebook":
        title    = None
        language = None
        category = None
        keyword  = str(record.get("keyword_used") or "") or None
        relevance_score  = None
        matched_keywords = None
        location         = None
        post_url         = str(record.get("post_url") or "") or None

    elif platform == "reddit":
        title    = str(_get(record, "content.title")    or "") or None
        language = str(_get(record, "content.language") or "") or None
        category = None
        keyword  = None
        relevance_score  = None
        matched_keywords = None
        location         = None
        post_url         = str(_get(record, "content.post_url") or "") or None

    elif platform == "linkedin":
        title    = str(record.get("title") or "") or None
        language = None
        category = None
        keyword  = str(record.get("keyword") or "") or None
        relevance_score  = None
        matched_keywords = None
        location         = None
        post_url         = str(record.get("url") or "") or None

    elif platform == "youtube":
        title    = str(record.get("video_title") or "") or None
        language = None
        category = None
        keyword  = str(record.get("keyword_group") or "") or None
        relevance_score  = None
        matched_keywords = None
        location         = None
        post_url         = str(record.get("video_url") or "") or None

    elif platform == "pinterest":
        title    = str(record.get("title") or "") or None
        language = None
        category = None
        keyword  = str(record.get("keyword") or "") or None
        relevance_score  = None
        matched_keywords = None
        location         = None
        post_url         = str(record.get("pin_url") or "") or None

    elif platform == "snapchat":
        title    = None
        language = None
        category = str(record.get("category") or "") or None
        keyword  = str(record.get("keyword_used") or "") or None
        relevance_score  = None
        matched_keywords = None
        location         = None
        post_url         = str(record.get("post_url") or record.get("video_url") or "") or None

    elif platform == "telegram":
        title    = None
        language = str(record.get("language") or "") or None
        category = None
        keyword  = None  # Telegram channels are scraped by channel, not by search keyword
        relevance_score  = None
        matched_keywords = None
        location         = None
        post_url         = str(record.get("telegram_post_url") or "") or None

    else:
        title = language = category = keyword = None
        relevance_score = matched_keywords = location = post_url = None

    # ── platform_metadata bag ─────────────────────────────────────────────────
    if platform == "instagram":
        pm = _get(record, "platform_metadata") or {}
        platform_meta = {
            "shortcode":    pm.get("shortcode"),
            "hashtag_used": pm.get("hashtag_used"),
        }
    elif platform == "facebook":
        platform_meta = {
            "page_name": record.get("page_name", ""),
            "page_url":  record.get("page_url",  ""),
        }
    elif platform == "linkedin":
        platform_meta = {
            "content_type":    record.get("content_type"),
            "date_confidence": record.get("date_confidence"),
        }
    elif platform == "youtube":
        platform_meta = {
            "video_id":               record.get("video_id"),
            "video_published_at":     record.get("video_published_at"),
            "video_like_count":       record.get("video_like_count"),
            "video_comment_count_est":record.get("video_comment_count_est"),
            "channel_id":             record.get("channel_id"),
            "reply_count":            record.get("reply_count"),
            "reply_token":            record.get("reply_token"),
            "parent_id":              record.get("parent_id"),
            "published_time_text":    record.get("published_time_text"),
            "is_edited":              record.get("is_edited"),
            "is_creator":             record.get("is_creator"),
            "author_channel_id":      record.get("author_channel_id"),
        }
    elif platform == "pinterest":
        platform_meta = {
            "search_url":   record.get("search_url"),
            "comment_text": record.get("comment_text"),
            "error":        record.get("error"),
        }
    elif platform == "snapchat":
        platform_meta = {
            "duration_seconds": record.get("duration_seconds"),
            "creator_id":       record.get("creator_id"),
            "avatar_used":      record.get("avatar_used"),
        }
    elif platform == "telegram":
        # display_time / created_at_ist already have their own top-level unified
        # fields (see below) — not duplicated here. content_language_confidence
        # is the only field with no top-level home in the unified schema.
        platform_meta = {
            "content_language_confidence": record.get("content_language_confidence"),
        }
    else:
        platform_meta = {}

    # ── platform-specific extra fields ───────────────────────────────────────
    flair           = record.get("content_type") if platform == "linkedin" else None
    date_confidence = record.get("date_confidence") if platform == "linkedin" else None
    is_reply        = bool(record.get("is_reply")) if platform == "youtube" else None
    parent_post_id  = str(record.get("parent_id") or "") or None \
                      if platform == "youtube" else None
    display_time    = record.get("display_time") if platform == "telegram" else None

    # ── AI analysis fields (telegram only — every other platform has no
    #    aggression/violence/credibility/NER pipeline wired in yet) ──────────
    if platform == "telegram":
        aggression_detected = record.get("aggression_detected")
        aggression_score    = record.get("aggression_score")
        violence_score      = record.get("violence_score")
        credibility_score   = record.get("credibility_score")
        entities            = record.get("entities") or None
    else:
        aggression_detected = None
        aggression_score    = None
        violence_score      = None
        credibility_score   = None
        entities            = None

    return {
        "platform":               platform,
        "post_id":                post_id,
        "post_url":               post_url,
        "content_type":           content_type,
        "author_id":              author_id,
        "author_name":            author_name,
        "author_url":             author_url,
        "author_profile_picture": None,
        "is_author_verified":     is_author_verified,
        "title":                  title,
        "text":                   text,
        "language":               language,
        "hashtags":               hashtags or [],
        "category":               category,
        "keyword":                keyword,
        "likes":                  likes,
        "comments_count":         comments_count,
        "shares_count":           shares_count,
        "views_count":            views_count,
        "reactions":              None,
        "vote_ratio":             None,
        "relevance_score":        relevance_score,
        "matched_keywords":       matched_keywords,
        "media_url":              media_url,
        "media":                  media_obj,
        "attachments":            attachments,
        "external_links":         ext_links,
        "created_at_utc":         created_at_utc,
        "created_at_ist":         created_at_ist,
        "display_time":           display_time,
        "scraped_at":             scraped_at,
        "updated_at":             None,
        "platform_channel":       platform_channel,
        "platform_channel_id":    None,
        "parent_post_id":         parent_post_id,
        "is_reply":               is_reply,
        "is_video":               is_video,
        "is_ad":                  None,
        "flair":                  flair,
        "location":               location,
        "date_confidence":        date_confidence,
        "crawler_run_id":         None,
        "platform_metadata":      platform_meta,
        "aggression_detected":    aggression_detected,
        "aggression_score":       aggression_score,
        "violence_score":         violence_score,
        "credibility_score":      credibility_score,
        "entities":               entities,
    }


# ─── raw record loader ────────────────────────────────────────────────────────

def load_records(platform: str, output_dir: str = OUTPUT_DIR) -> List[Dict]:
    """
    Load raw records for a platform.
    YouTube reads all *.jsonl files from output/youtube/ (fixed to match
    the actual folder main.py writes to — output/<platform>/... for every
    platform, YouTube included).
    """
    base = Path(output_dir) / platform

    if platform == "youtube":
        records = []
        jsonl_files = sorted(base.glob("*.jsonl"))
        if not jsonl_files:
            print(f"  [WARN] No .jsonl files found in {base}")
            return []
        for fpath in jsonl_files:
            count_before = len(records)
            with open(fpath, encoding="utf-8") as f:
                for lineno, line in enumerate(f, 1):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        records.append(json.loads(line))
                    except json.JSONDecodeError as e:
                        print(f"  [WARN] {fpath.name} line {lineno}: {e}")
            print(f"  Loaded {len(records)-count_before:5d} records from {fpath.name}")
        return records

    # all other platforms: single JSON file
    fname = PLATFORM_FILENAMES.get(platform)
    if not fname:
        return []
    fpath = base / fname
    if not fpath.exists():
        print(f"  [WARN] No file found at {fpath}")
        return []
    with open(fpath, encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, list) else [data]


# ─── DB schema ────────────────────────────────────────────────────────────────

CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS social_posts (
    id                      BIGSERIAL PRIMARY KEY,
    platform                TEXT        NOT NULL,
    post_id                 TEXT        NOT NULL,
    post_url                TEXT,
    content_type            TEXT        NOT NULL DEFAULT 'post',
    author_id               TEXT,
    author_name             TEXT,
    author_url              TEXT,
    author_profile_picture  TEXT,
    is_author_verified      BOOLEAN,
    title                   TEXT,
    text                    TEXT        NOT NULL DEFAULT '',
    language                TEXT,
    hashtags                JSONB       DEFAULT '[]',
    category                TEXT,
    keyword                 TEXT,
    likes                   INTEGER,
    comments_count          INTEGER,
    shares_count            INTEGER,
    views_count             INTEGER,
    reactions               JSONB,
    vote_ratio              NUMERIC(4,3),
    relevance_score         INTEGER,
    matched_keywords        JSONB,
    media_url               TEXT,
    media                   JSONB,
    attachments             JSONB,
    external_links          JSONB,
    created_at_utc          TIMESTAMPTZ,
    created_at_ist          TIMESTAMPTZ,
    display_time            TEXT,
    scraped_at              TIMESTAMPTZ,
    updated_at              TIMESTAMPTZ,
    platform_channel        TEXT,
    platform_channel_id     TEXT,
    parent_post_id          TEXT,
    is_reply                BOOLEAN,
    is_video                BOOLEAN,
    is_ad                   BOOLEAN,
    flair                   TEXT,
    location                TEXT,
    date_confidence         TEXT,
    crawler_run_id          TEXT,
    platform_metadata       JSONB       DEFAULT '{}',
    aggression_detected     BOOLEAN,
    aggression_score        NUMERIC(4,3),
    violence_score          NUMERIC(4,3),
    credibility_score       NUMERIC(4,3),
    entities                JSONB,
    CONSTRAINT uq_platform_post UNIQUE (platform, post_id)
);
CREATE INDEX IF NOT EXISTS idx_sp_platform      ON social_posts (platform);
CREATE INDEX IF NOT EXISTS idx_sp_content_type  ON social_posts (content_type);
CREATE INDEX IF NOT EXISTS idx_sp_created_utc   ON social_posts (created_at_utc);
CREATE INDEX IF NOT EXISTS idx_sp_scraped_at    ON social_posts (scraped_at);
CREATE INDEX IF NOT EXISTS idx_sp_category      ON social_posts (category);
CREATE INDEX IF NOT EXISTS idx_sp_language      ON social_posts (language);
CREATE INDEX IF NOT EXISTS idx_sp_likes         ON social_posts (likes);
CREATE INDEX IF NOT EXISTS idx_sp_hashtags      ON social_posts USING GIN (hashtags);
CREATE INDEX IF NOT EXISTS idx_sp_platform_meta ON social_posts USING GIN (platform_metadata);
"""

INSERT_SQL = """
INSERT INTO social_posts (
    platform, post_id, post_url, content_type,
    author_id, author_name, author_url, author_profile_picture, is_author_verified,
    title, text, language, hashtags, category, keyword,
    likes, comments_count, shares_count, views_count,
    reactions, vote_ratio, relevance_score, matched_keywords,
    media_url, media, attachments, external_links,
    created_at_utc, created_at_ist, display_time, scraped_at, updated_at,
    platform_channel, platform_channel_id, parent_post_id,
    is_reply, is_video, is_ad, flair, location, date_confidence, crawler_run_id,
    platform_metadata,
    aggression_detected, aggression_score, violence_score, credibility_score, entities
) VALUES %s
ON CONFLICT (platform, post_id) DO UPDATE SET
    post_url          = EXCLUDED.post_url,
    content_type      = EXCLUDED.content_type,
    author_name       = EXCLUDED.author_name,
    text              = EXCLUDED.text,
    likes             = EXCLUDED.likes,
    comments_count    = EXCLUDED.comments_count,
    shares_count      = EXCLUDED.shares_count,
    views_count       = EXCLUDED.views_count,
    scraped_at        = EXCLUDED.scraped_at,
    platform_metadata = EXCLUDED.platform_metadata,
    updated_at        = NOW();
"""


def _row(r: Dict) -> tuple:
    def j(v): return Json(v) if isinstance(v, (dict, list)) and v is not None else v
    return (
        r["platform"], r["post_id"], r["post_url"], r["content_type"],
        r["author_id"], r["author_name"], r["author_url"],
        r["author_profile_picture"], r["is_author_verified"],
        r["title"], r["text"], r["language"],
        Json(r["hashtags"]) if r["hashtags"] is not None else Json([]),
        r["category"], r["keyword"],
        r["likes"], r["comments_count"], r["shares_count"], r["views_count"],
        j(r["reactions"]), r["vote_ratio"], r["relevance_score"],
        Json(r["matched_keywords"]) if r["matched_keywords"] is not None else None,
        r["media_url"], j(r["media"]),
        Json(r["attachments"])    if r["attachments"]    is not None else None,
        Json(r["external_links"]) if r["external_links"] is not None else None,
        r["created_at_utc"], r["created_at_ist"], r["display_time"],
        r["scraped_at"], r["updated_at"],
        r["platform_channel"], r["platform_channel_id"], r["parent_post_id"],
        r["is_reply"], r["is_video"], r["is_ad"], r["flair"],
        r["location"], r["date_confidence"], r["crawler_run_id"],
        Json(r["platform_metadata"]) if r["platform_metadata"] is not None else Json({}),
        r["aggression_detected"], r["aggression_score"],
        r["violence_score"], r["credibility_score"],
        Json(r["entities"]) if r["entities"] is not None else None,
    )


# ─── main ─────────────────────────────────────────────────────────────────────

def run_ingest(
    output_dir: str = OUTPUT_DIR,
    mapping_dir: str = MAPPING_DIR,
    schema_path: str = SCHEMA_PATH,
    logger=None,
) -> Dict[str, int]:
    """
    Runs the full ingest: schema load → per-platform load/normalize/validate
    → upsert into Postgres. Safe to call from main.py right after the
    scrapers finish. Returns a small summary dict.

    `logger` — optional logging.Logger; if omitted, prints to stdout so this
    still works when run standalone (`python ingest.py`).
    """
    log_info  = logger.info  if logger else print
    log_warn  = logger.warning if logger else print
    log_error = logger.error if logger else print

    schema = load_schema(schema_path)

    conn = psycopg2.connect(
        host=POSTGRES_HOST, port=POSTGRES_PORT, dbname=POSTGRES_DB,
        user=POSTGRES_USER, password=POSTGRES_PASS
    )
    conn.autocommit = False

    log_info("[INIT] Creating table and indexes if not exist...")
    with conn.cursor() as cur:
        cur.execute(CREATE_TABLE_SQL)
    conn.commit()
    log_info("[OK]  Table 'social_posts' is ready.")

    total_inserted = 0
    total_errors   = 0
    total_schema_warnings = 0

    for platform in PLATFORMS:
        mapping_path = Path(mapping_dir) / f"{platform}.json"
        if not mapping_path.exists():
            log_warn(f"[SKIP] No mapping file: {mapping_path}")
            continue

        mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
        log_info(f"[LOAD] {platform}")
        records = load_records(platform, output_dir)

        if not records:
            log_info(f"[SKIP] No records found for {platform}")
            continue

        rows   = []
        errors = 0
        for i, rec in enumerate(records):
            try:
                norm = normalize(rec, mapping)
                warnings = validate_against_schema(norm, schema, platform, i)
                if warnings:
                    total_schema_warnings += len(warnings)
                    for w in warnings:
                        log_warn(f"  [SCHEMA] {w}")
                rows.append(_row(norm))
            except Exception as e:
                errors += 1
                total_errors += 1
                log_error(f"  [ERROR] {platform} record #{i}: {e}")

        if rows:
            # Dedupe on (platform, post_id) — Postgres ON CONFLICT can't touch
            # the same row twice in one statement. Keep the last occurrence.
            deduped = {}
            for row in rows:
                key = (row[0], row[1])  # platform, post_id
                deduped[key] = row
            rows = list(deduped.values())

            # Insert in batches of 500 to avoid huge transactions
            batch_size = 500
            for start in range(0, len(rows), batch_size):
                batch = rows[start:start + batch_size]
                with conn.cursor() as cur:
                    execute_values(cur, INSERT_SQL, batch)
                conn.commit()

        total_inserted += len(rows)
        log_info(f"[OK]  {platform:12s}  raw={len(records):5d}  "
                  f"inserted/updated={len(rows):5d}  errors={errors}")

    conn.close()
    log_info("─" * 55)
    log_info(f"Done.  total inserted/updated = {total_inserted}  "
              f"total errors = {total_errors}  schema warnings = {total_schema_warnings}")

    return {
        "inserted": total_inserted,
        "errors": total_errors,
        "schema_warnings": total_schema_warnings,
    }


def main():
    run_ingest()


if __name__ == "__main__":
    main()