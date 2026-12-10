

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

# --------------------------------------------------------------------------- #
# EDIT THIS if you want to hardcode the path instead of passing it as an arg
# --------------------------------------------------------------------------- #
OUTPUT_FOLDER_PATH = r"D:\NEW TASK\NEW TASK\sm_automation_framework 22\sm\output"

# Platform -> the filename(s) we expect to find inside <folder>/<platform>/
# YouTube uses .jsonl; we list both naming patterns seen in the wild.
PLATFORM_FILENAMES = {
    "facebook":  ["facebook_posts.json",  "facebook.json"],
    "instagram": ["instagram_posts.json", "instagram.json"],
    "linkedin":  ["linkedin_posts.json",  "linkedin.json"],
    "reddit":    ["reddit_posts.json",    "reddit.json"],
    # YouTube scraper emits .jsonl files; both channel-level and keyword-level
    # naming patterns are supported — we prefer the most-recent keyword file.
    "youtube":   [
        "youtube_results.jsonl",
        "youtube_posts.jsonl",
        "youtube_posts.json",
        "youtube.jsonl",
        "youtube.json",
    ],
    "pinterest": ["pinterest_posts.json", "pinterest.json"],
    "snapchat":  ["snapchat_posts.json",  "snapchat.json"],
    # Telegram scraper emits a flat JSON array (one record per channel message).
    "telegram":  ["telegram_posts.json",  "telegram_messages.json", "telegram.json"],
}

# Platforms whose files are newline-delimited JSON (one record per line)
JSONL_PLATFORMS = {"youtube"}


# --------------------------------------------------------------------------- #
# Step 1: locate each platform's raw file inside the given folder
# --------------------------------------------------------------------------- #

def find_platform_file(base_folder: Path, platform: str) -> Optional[Path]:
    """Look inside <base_folder>/<platform>/ for the platform's data file.

    For YouTube, prefer the most-recently-modified .jsonl file (the keyword
    results file is smaller and more representative than the full channel dump).
    Falls back to any *.json / *.jsonl in the subfolder if the expected names
    aren't present.
    """
    platform_dir = base_folder / platform
    if not platform_dir.is_dir():
        return None

    # Check expected names first (in order)
    for fname in PLATFORM_FILENAMES[platform]:
        candidate = platform_dir / fname
        if candidate.exists():
            return candidate

    # YouTube fallback: pick the most-recently-modified .jsonl, then .json
    if platform == "youtube":
        jsonl_files = sorted(platform_dir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
        if jsonl_files:
            return jsonl_files[0]

    # Generic fallback: any .json file
    json_files = sorted(platform_dir.glob("*.json"))
    if json_files:
        return json_files[0]

    return None


def load_records(src_file: Path, platform: str) -> List[Dict[str, Any]]:
    """Load records from a JSON array file or a JSONL file."""
    if platform in JSONL_PLATFORMS or src_file.suffix.lower() == ".jsonl":
        records = []
        with open(src_file, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        records.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        return records
    else:
        with open(src_file, "r", encoding="utf-8") as f:
            raw = json.load(f)
        return raw if isinstance(raw, list) else [raw]


# --------------------------------------------------------------------------- #
# Step 2: analyze structure of a list of raw records
# --------------------------------------------------------------------------- #

def get_path(record: Dict[str, Any], dotted_path: str) -> Any:
    cur: Any = record
    for part in dotted_path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def collect_field_paths(record: Any, prefix: str = "", out: Optional[Set[str]] = None) -> Set[str]:
    """Recursively collect dotted field paths from a record.
    Stops descending into lists (lists are treated as leaf values)."""
    if out is None:
        out = set()
    if isinstance(record, dict):
        for k, v in record.items():
            path = f"{prefix}.{k}" if prefix else k
            if isinstance(v, dict):
                collect_field_paths(v, path, out)
            else:
                out.add(path)
    return out


def value_type(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float"
    if isinstance(v, list):
        return "list"
    if isinstance(v, dict):
        return "dict"
    if isinstance(v, str):
        return "str"
    return type(v).__name__


_ISO_DATE_RE      = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")
_SQL_DATETIME_RE  = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
_DATE_ONLY_RE     = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def guess_date_format(sample_values: List[str]) -> Optional[str]:
    for v in sample_values:
        if not isinstance(v, str) or not v:
            continue
        if _ISO_DATE_RE.match(v):
            return "iso8601"
        if _SQL_DATETIME_RE.match(v):
            return "%Y-%m-%d %H:%M:%S"
        if _DATE_ONLY_RE.match(v):
            return "%Y-%m-%d"
    return None


_URL_RE = re.compile(r"^https?://", re.IGNORECASE)
_HASHTAG_IN_TEXT_RE = re.compile(r"#\w+")


def analyze_field(records: List[Dict[str, Any]], dotted_path: str) -> Dict[str, Any]:
    """Look at this field across all records and report what we see."""
    values = [get_path(r, dotted_path) for r in records]
    present_values = [v for v in values if v is not None]
    types_seen = sorted({value_type(v) for v in values})
    missing = sum(1 for v in values if v is None)

    sample_non_empty = next((v for v in present_values if v not in (None, "", [])), None)

    info = {
        "types_seen": types_seen,
        "missing_or_null_count": missing,
        "total_records": len(records),
        "sample_value": sample_non_empty,
    }

    # detect date-like strings
    str_samples = [v for v in present_values if isinstance(v, str)]
    date_fmt = guess_date_format(str_samples[:20])
    if date_fmt:
        info["looks_like_date"] = True
        info["date_format_guess"] = date_fmt
    else:
        info["looks_like_date"] = False

    # detect "delimited string that's really a list" pattern (linkedin-style)
    if "str" in types_seen and "list" not in types_seen:
        looks_like_csv_links = any(
            isinstance(v, str) and "," in v and _URL_RE.search(v) for v in str_samples[:30]
        )
        looks_like_single_url = any(
            isinstance(v, str) and _URL_RE.match(v) for v in str_samples[:30]
        )
        looks_like_hashtag_string = any(
            isinstance(v, str) and v.strip().startswith("#") and " " in v.strip()
            for v in str_samples[:30]
        )
        info["looks_like_delimited_link_string"] = looks_like_csv_links
        info["looks_like_single_url_string"]      = looks_like_single_url and not looks_like_csv_links
        info["looks_like_space_separated_hashtags"] = looks_like_hashtag_string

    return info


def analyze_platform_records(records: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Build a field->analysis map covering every field path seen across all records."""
    all_paths: Set[str] = set()
    for r in records:
        all_paths |= collect_field_paths(r)

    analysis = {}
    for path in sorted(all_paths):
        analysis[path] = analyze_field(records, path)
    return analysis


# --------------------------------------------------------------------------- #
# Step 3: map analyzed fields onto our unified target schema
# --------------------------------------------------------------------------- #

# Unified schema fields and the candidate source-field name fragments we
# look for (checked in order, first match wins). Matching is done against
# the *last segment* of each dotted path, case-insensitively.
TARGET_FIELD_CANDIDATES: Dict[str, List[str]] = {
    "post_id":             ["id", "post_id", "activity_urn"],
    "post_url":            ["post_url", "url", "link"],
    "author_username":     ["username", "author_name", "author_or_page", "author"],
    "author_display_name": ["author_name", "author_or_page", "username", "display_name"],
    "author_profile_url":  ["profile_url", "author_url"],
    "author_is_verified":  ["is_verified", "verified"],
    "page_name":           ["page_name"],
    "page_url":            ["page_url"],
    "title":               ["title"],
    "text":                ["text", "main_text", "caption"],
    "language":            ["language"],
    "hashtags":            ["hashtags"],
    "external_links":      ["external_links"],
    "keyword_used":        ["keyword_used", "keyword", "hashtag_used"],
    "image_urls":          ["images", "image_url", "media_url"],
    "video_urls":          ["videos", "video_url"],
    "likes":               ["likes"],
    "comments":            ["comments", "comment_count_hint"],
    "shares":              ["shares"],
    "views":               ["views"],
    "reactions":           ["reactions", "upvotes", "reaction_count_hint"],
    "published_at":        ["posted_time", "published_date", "published", "created_at"],
    "collected_at":        ["collected_time", "collected_at"],
    "category":            ["category", "content_type"],
    "relevance_score":     ["relevance_score"],
}

# Per-platform field overrides: when a platform's actual field names don't
# match the generic candidates above, we specify the exact source path here.
# These take priority over the generic candidate search.
PLATFORM_FIELD_OVERRIDES: Dict[str, Dict[str, str]] = {
    "youtube": {
        # Identity
        "post_id":             "comment_id",
        "post_url":            "video_url",
        # Author
        "author_username":     "author_display_name",
        "author_display_name": "author_display_name",
        "author_profile_url":  None,           # not captured
        "author_is_verified":  "is_verified",
        # Content
        "title":               "video_title",
        "text":                "comment_text",
        "keyword_used":        "keyword_group",
        "image_urls":          None,           # not captured
        "video_urls":          "video_url",
        # Engagement — comment-level
        "likes":               "like_count",
        # Engagement — video-level (stored in platform_metadata by the normalizer)
        "comments":            "video_comment_count_est",
        "views":               "video_view_count",
        "shares":              None,
        "reactions":           None,
        # Timestamps
        "published_at":        "published_date_est",   # comment publish UTC ISO-8601
        "collected_at":        "extraction_time",
        # Channel / community
        "page_name":           "channel_name",
        "page_url":            None,
    },
    "pinterest": {
        # Identity
        "post_id":             "pin_id",
        "post_url":            "pin_url",
        # Author — always empty string in current scraper output (login overlay)
        "author_username":     "creator_username",
        "author_display_name": "creator_name",
        "author_profile_url":  None,
        "author_is_verified":  None,
        # Content
        "title":               "title",
        "text":                "description",
        "keyword_used":        "keyword",
        "image_urls":          "media_url",
        "video_urls":          None,
        # Engagement
        "likes":               None,
        "comments":            "comment_count",
        "shares":              None,
        "views":               None,
        "reactions":           None,
        # Timestamps — published_date is null in current scraper output
        "published_at":        "published_date",
        "collected_at":        "scraped_at",
        # Channel / community
        "page_name":           None,
        "page_url":            None,
    },
    "snapchat": {
        # Identity — no native numeric ID; use hash of spotlight_url
        "post_id":             None,               # -> __generated_id (hash)
        "post_url":            "spotlight_url",
        # Author — creator field is a full profile URL like https://www.snapchat.com/@handle
        "author_username":     "creator",          # normalizer should extract @handle
        "author_display_name": "creator",
        "author_profile_url":  "creator",
        "author_is_verified":  None,               # not captured
        # Content
        "title":               "title",
        "text":                "caption",
        "language":            "language",
        "hashtags":            "hashtags",         # comma-separated string or null
        "external_links":      None,               # not captured
        "keyword_used":        "search_term",
        "image_urls":          None,               # not captured (video-only platform)
        "video_urls":          "spotlight_url",    # spotlight URL is the video link
        # Engagement
        "likes":               "likes",
        "comments":            "comments",
        "shares":              "shares",
        "views":               "view_count",
        "reactions":           None,               # not captured
        # Timestamps
        "published_at":        "posted_at",        # date-only string: YYYY-MM-DD
        "collected_at":        "collected_at_utc", # ISO-8601 with UTC offset
        # Channel / community
        "page_name":           None,
        "page_url":            None,
    },
    "telegram": {
        # Identity — message_id is an int in raw output; must be cast to string
        "post_id":             "message_id",
        "post_url":            "telegram_post_url",
        # Author — Telegram channel posts have no distinct "author"; the
        # channel itself is the author/page. No profile URL or verification
        # flag is exposed by the scraper.
        "author_username":     "channel",
        "author_display_name": "channel",
        "author_profile_url":  None,               # not captured
        "author_is_verified":  None,               # Telegram scraper has no verification flag
        # Content — Telegram messages have no separate title field.
        "title":               None,
        "text":                "text",
        "language":            "language",
        # No dedicated hashtags field — hashtags (if any) live inline in `text`
        # and must be regex-extracted (see decide_type_and_rule).
        "hashtags":            "text",
        "external_links":      "urls",
        # Telegram channels are scraped by channel, not by search keyword.
        "keyword_used":        None,
        # CAUTION (see build_mapping_config note): media.image_post_url /
        # media.video_post_url are NOT direct CDN asset links in current
        # scraper output — they're identical to telegram_post_url, i.e. an
        # "attached, view at this link" signal rather than a hotlinkable URL.
        "image_urls":          "media.image_post_url",
        "video_urls":          "media.video_post_url",
        # Engagement — Telegram channel posts expose no public like/comment
        # count; only view count and forward ("share") count are available.
        "likes":               None,
        "comments":            None,
        "shares":              "forwards",
        "views":               "views",
        "reactions":           None,
        # Timestamps
        "published_at":        "created_at_utc",
        "collected_at":        "scraped_at",
        # Channel / community — page_name mirrors the channel; no separate page_url.
        "page_name":           "channel",
        "page_url":            None,
    },
}


def last_segment(path: str) -> str:
    return path.split(".")[-1]


def find_best_source(
    platform: str,
    target_field: str,
    field_analysis: Dict[str, Dict[str, Any]],
) -> Optional[str]:
    """Return the source field path for target_field, using per-platform
    overrides first, then falling back to the generic candidate search."""

    # Per-platform override takes priority
    overrides = PLATFORM_FIELD_OVERRIDES.get(platform, {})
    if target_field in overrides:
        explicit = overrides[target_field]
        # None means "intentionally unmapped for this platform"
        if explicit is None:
            return None
        # Verify the field actually exists in the data
        if explicit in field_analysis:
            return explicit
        # Field named in override but not found in data — still honour it
        # (the normalizer will produce the default value)
        return explicit

    # Generic candidate search (original logic)
    candidates = TARGET_FIELD_CANDIDATES.get(target_field, [])
    by_last_segment: Dict[str, List[str]] = {}
    for path in field_analysis:
        by_last_segment.setdefault(last_segment(path).lower(), []).append(path)

    for cand in candidates:
        matches = by_last_segment.get(cand.lower())
        if matches:
            return sorted(matches, key=len)[0]
    return None


def decide_type_and_rule(
    platform: str,
    target_field: str,
    source_path: Optional[str],
    field_analysis: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """Decide the coercion 'type' + extra rule params for a mapping entry."""
    info = field_analysis.get(source_path, {}) if source_path else {}
    types_seen = set(info.get("types_seen", []))

    # Telegram: hashtags have no dedicated field — extract inline "#word"
    # tokens out of the message text instead of treating it as a normal
    # delimited-string/list field.
    if platform == "telegram" and target_field == "hashtags" and source_path == "text":
        return {"type": "hashtags_from_text", "pattern": r"#\w+"}

    if target_field in ("published_at", "collected_at"):
        fmt = info.get("date_format_guess")
        return {"type": "datetime", "format": fmt or "iso8601"}

    if target_field == "author_is_verified":
        return {"type": "bool"}

    if target_field in ("likes", "comments", "shares", "views", "reactions"):
        return {"type": "int"}

    if target_field == "relevance_score":
        return {"type": "float"}

    if target_field in ("hashtags", "external_links"):
        if source_path is None:
            return {"type": "list"}
        if "list" in types_seen and "str" not in types_seen:
            return {"type": "list"}
        if info.get("looks_like_delimited_link_string"):
            return {"type": "list_from_delimited_string", "delimiter": ","}
        if info.get("looks_like_space_separated_hashtags"):
            return {"type": "list_from_delimited_string", "delimiter": "whitespace", "strip_chars": "#"}
        if "list" in types_seen:
            return {"type": "list"}
        return {"type": "list_from_delimited_string", "delimiter": ","}

    if target_field in ("image_urls", "video_urls"):
        if "list" in types_seen:
            return {"type": "list"}
        if "str" in types_seen:
            return {"type": "list_from_scalar"}
        return {"type": "list"}

    if target_field == "text":
        sample = info.get("sample_value")
        if isinstance(sample, str) and ("<" in sample and ">" in sample):
            return {"type": "html_strip"}
        return {"type": "string"}

    return {"type": "string"}


def build_field_map(
    platform: str,
    field_analysis: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    field_map: Dict[str, Any] = {
        "platform": {"source": None, "default": platform},
    }

    default_by_type = {
        "string":                    "",
        "html_strip":                "",
        "int":                       0,
        "float":                     None,
        "bool":                      False,
        "list":                      [],
        "list_from_scalar":          [],
        "list_from_delimited_string": [],
        "hashtags_from_text":        [],
        "datetime":                  None,
    }

    for target_field in TARGET_FIELD_CANDIDATES:
        source_path = find_best_source(platform, target_field, field_analysis)
        rule = decide_type_and_rule(platform, target_field, source_path, field_analysis)

        entry: Dict[str, Any] = {
            "source":  source_path,
            "type":    rule["type"],
            "default": default_by_type.get(rule["type"], None),
        }
        for k, v in rule.items():
            if k != "type":
                entry[k] = v

        # Telegram-specific caution: media.image_post_url / media.video_post_url
        # are not real hotlinkable asset URLs in current scraper output — flag
        # this directly on the mapping entry so the normalizer/downstream
        # consumer doesn't treat them as CDN links.
        if platform == "telegram" and target_field in ("image_urls", "video_urls") and source_path:
            entry["caution"] = (
                "In current Telegram scraper output this field holds the t.me post "
                "permalink (identical to telegram_post_url), not a direct CDN/asset URL. "
                "Treat as an 'attached, view at this link' signal, not a hotlinkable media URL."
            )

        field_map[target_field] = entry

    # Always keep the full original record for traceability
    field_map["raw"] = {"source": "__whole_record"}

    return field_map


# --------------------------------------------------------------------------- #
# Platform-specific platform_metadata bags
# --------------------------------------------------------------------------- #

PLATFORM_METADATA_FIELDS: Dict[str, Dict[str, str]] = {
    # Fields that don't fit the unified schema but should be preserved
    # per-platform in the platform_metadata bag.
    # Format: { unified_key_name: source_field_path }
    "youtube": {
        "video_id":               "video_id",
        "video_published_at":     "video_published_at",   # PDT-offset ISO-8601
        "video_like_count":       "video_like_count",
        "video_comment_count_est": "video_comment_count_est",
        "channel_id":             "channel_id",
        "reply_count":            "reply_count",
        "reply_token":            "reply_token",          # optional, top-level comments only
        "parent_id":              "parent_id",
        "is_reply":               "is_reply",
        "published_time_text":    "published_time_text",  # human-readable relative time
        "is_edited":              "is_edited",
        "is_creator":             "is_creator",
    },
    "pinterest": {
        "search_url":   "search_url",
        "comment_text": "comment_text",
        "error":        "error",                           # e.g. "success_with_login_overlay"
    },
    "snapchat": {
        # Raw engagement string extracted from the search-results anchor element
        # e.g. "13k 682 4" represents views/likes/comments concatenated
        "anchor_text":    "anchor_text",
        # Internal run bookkeeping — useful for dedup / re-processing
        "crawler_run_id": "crawler_run_id",
        "scraped_at_utc": "scraped_at_utc",
    },
    "telegram": {
        # NEW in v1.5 — present on every record; 0.0-1.0 confidence score for
        # the detected `language` value.
        "content_language_confidence": "content_language_confidence",
        # Human-readable / IST-local timestamps kept alongside the canonical
        # UTC published_at.
        "display_time":    "display_time",
        "created_at_ist":  "created_at_ist",
        # Full media object preserved verbatim — see the image_urls/video_urls
        # caution note; the *_post_url fields inside are permalinks, not assets.
        "media":            "media",
        # Moderation signals — aggression_detected is populated; the *_score
        # fields are always null in current scraper output (scorers not wired up).
        "aggression_detected": "aggression_detected",
        "aggression_score":    "aggression_score",
        "violence_score":      "violence_score",
        "credibility_score":   "credibility_score",
        "entities":             "entities",               # always [] in current sample
    },
}


def build_platform_metadata_config(platform: str) -> Optional[Dict[str, Any]]:
    """Return the platform_metadata section for platforms that need it."""
    fields = PLATFORM_METADATA_FIELDS.get(platform)
    if not fields:
        return None
    return {
        "description": (
            "Extra platform-specific fields that have no home in the unified schema. "
            "Preserved verbatim for downstream use."
        ),
        "fields": fields,
    }


# --------------------------------------------------------------------------- #
# ID strategy
# --------------------------------------------------------------------------- #

def decide_id_strategy(
    platform: str,
    field_analysis: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    id_path = find_best_source(platform, "post_id", field_analysis)
    if id_path and field_analysis.get(id_path, {}).get("missing_or_null_count", 1) == 0:
        return {"type": "field", "field": id_path}

    # No reliable native id -> hash from a stable combination of fields
    url_path    = find_best_source(platform, "post_url",    field_analysis) or "post_url"
    date_path   = find_best_source(platform, "published_at", field_analysis) or "posted_time"
    author_path = find_best_source(platform, "author_username", field_analysis) or "author_name"
    return {"type": "hash", "fields": [p for p in [url_path, date_path, author_path] if p]}


# --------------------------------------------------------------------------- #
# Top-level config builder
# --------------------------------------------------------------------------- #

def build_mapping_config(platform: str, records: List[Dict[str, Any]]) -> Dict[str, Any]:
    field_analysis = analyze_platform_records(records)
    is_nested = any(
        isinstance(records[0].get(k), dict) for k in records[0]
    ) if records else False

    config: Dict[str, Any] = {
        "platform":      platform,
        "source_format": "nested" if is_nested else "flat",
        "id_strategy":   decide_id_strategy(platform, field_analysis),
        "field_map":     build_field_map(platform, field_analysis),
    }

    # Keep field_map.post_id consistent with id_strategy
    if config["id_strategy"]["type"] == "field":
        config["field_map"]["post_id"] = {
            "source":  config["id_strategy"]["field"],
            "type":    "string",
            "default": "",
        }
    else:
        config["field_map"]["post_id"] = {"source": "__generated_id"}

    # Attach platform_metadata config where applicable
    pm = build_platform_metadata_config(platform)
    if pm:
        config["platform_metadata"] = pm

    # YouTube: record that this is a JSONL source with comment-level records
    if platform == "youtube":
        config["source_format"] = "flat_jsonl"
        config["content_type_notes"] = (
            "All records in the JSONL are comment-level. "
            "Video metadata (title, description, counts) is embedded in every row. "
            "Derive content_type from is_reply: false -> 'comment', true -> 'reply'."
        )

    # Pinterest: flag that creator fields are unreliable due to login overlay
    if platform == "pinterest":
        config["data_quality_notes"] = (
            "creator_name and creator_username are always empty string in current "
            "scraper output due to the Pinterest login overlay. "
            "published_date is null for the same reason. "
            "Check platform_metadata.error for 'success_with_login_overlay'."
        )

    # Snapchat: note that author fields contain the full profile URL, not a bare username;
    # likes/comments/shares are strings that may contain K/M suffixes (e.g. '2.3K');
    # view_count is captured but currently always empty (Snapchat hides it).
    if platform == "snapchat":
        config["data_quality_notes"] = (
            "author_username and author_display_name contain the full Snapchat profile URL "
            "(https://www.snapchat.com/@handle). Extract the handle after '/@' for a bare username. "
            "likes, comments, and shares are strings and may use K/M suffixes (e.g. '2.3K'). "
            "view_count is always empty — Snapchat Spotlight does not expose view counts publicly. "
            "anchor_text in platform_metadata holds the raw engagement string scraped from the "
            "search-results page (e.g. '13k 682 4' = approx views / likes / comments)."
        )

    # Telegram: content_type is always hardcoded, several fields are genuinely
    # not exposed by the platform (not mapping gaps), and the media/hashtag
    # fields need special handling — see notes below and the per-field
    # "caution" keys attached in build_field_map.
    if platform == "telegram":
        config["content_type_notes"] = (
            "content_type is hardcoded to 'message' — the Telegram scraper does not "
            "emit a per-record type field (every record is a channel post/message)."
        )
        config["data_quality_notes"] = (
            "post_id (message_id) is an integer in raw output and must be cast to string. "
            "likes and comments are always null — Telegram does not expose a public "
            "reaction/comment count on channel messages. author_profile_url and "
            "author_is_verified are always null — not captured by this scraper. "
            "keyword_used is always null — Telegram channels are scraped by channel, "
            "not by search keyword. hashtags has no dedicated source field; it is "
            "extracted via regex (#\\w+) from the text field. image_urls/video_urls are "
            "sourced from media.image_post_url / media.video_post_url, but in current "
            "scraper output these are identical to telegram_post_url (the post's own "
            "permalink) rather than direct CDN asset URLs — treat as an 'attached, view "
            "at this link' signal, not a hotlinkable media URL (see per-field 'caution' "
            "note in field_map). aggression_score, violence_score, and credibility_score "
            "are always null in the current sample, even on records where "
            "aggression_detected is true — those scorers are not yet wired into this "
            "scraper. entities is always [] in the current sample."
        )

    return config


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def main() -> None:
    if len(sys.argv) > 1:
        folder_path = sys.argv[1]
    else:
        folder_path = OUTPUT_FOLDER_PATH

    base_folder = Path(folder_path)
    if not base_folder.is_dir():
        print(f"ERROR: folder not found: {base_folder}")
        sys.exit(1)

    mapping_dir = base_folder / "mapping"
    mapping_dir.mkdir(exist_ok=True)

    print(f"Analyzing platform files inside:     {base_folder}")
    print(f"Mapping configs will be written to:  {mapping_dir}\n")

    found_any = False

    for platform in PLATFORM_FILENAMES:
        src_file = find_platform_file(base_folder, platform)
        if src_file is None:
            print(f"  [SKIP] {platform}: no data file found in {base_folder / platform}")
            continue

        try:
            records = load_records(src_file, platform)
        except Exception as e:
            print(f"  [ERROR] {platform}: failed to read/parse {src_file}: {e}")
            continue

        if not records:
            print(f"  [SKIP] {platform}: {src_file.name} is empty")
            continue

        # For large JSONL files (YouTube), analyze a representative sample
        # to keep runtime manageable while still covering field variance.
        sample = records[:500] if len(records) > 500 else records

        config = build_mapping_config(platform, sample)

        out_path = mapping_dir / f"{platform}.json"
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2, ensure_ascii=False)

        found_any = True
        sample_note = f" (sampled {len(sample)} of {len(records)})" if len(records) > 500 else ""
        print(f"  [OK] {platform}: analyzed {len(records)} records{sample_note} from {src_file.name}")
        print(f"        -> wrote {out_path}")

    if not found_any:
        print(
            "\nNo platform files were found. Check that your folder contains "
            "subfolders like facebook/, instagram/, linkedin/, reddit/, "
            "youtube/, pinterest/, telegram/ each with a *.json or *.jsonl file inside."
        )
    else:
        print(f"\nDone. Mapping configs are in: {mapping_dir}")


if __name__ == "__main__":
    main()