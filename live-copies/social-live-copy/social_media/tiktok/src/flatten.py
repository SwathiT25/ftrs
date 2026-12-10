"""Flattens raw TikTok keyword_search post JSON into clean rows."""

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

logger = logging.getLogger("tiktok_scraper.flatten")


def _get(d: Optional[dict], *path, default=None):
    """Safely walk a chain of nested dict keys, returning `default` if
    any key is missing or an intermediate value is not a dict."""
    current: Any = d
    for key in path:
        if not isinstance(current, dict) or key not in current:
            return default
        current = current[key]
    return current if current is not None else default


def _format_unix_timestamp(value: Any) -> Optional[str]:
    """Convert a Unix epoch (seconds) timestamp to a human-readable date
    string in the local system timezone, or None if value is missing/not
    a valid timestamp."""
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(int(value)).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OSError):
        logger.warning("Could not parse create_time value %r as a timestamp", value)
        return None


def get_post_id(raw_post: Dict[str, Any]) -> Optional[str]:
    """Extract a raw post's unique id (aweme_id) as a string, or None if it
    can't be determined. Returned as a string (not int) so it survives a
    CSV round-trip without floating-point precision loss on TikTok's large
    numeric ids. Shared by flatten_post() and by cross-run deduplication.
    """
    info = raw_post.get("aweme_info", raw_post) or {}
    video_id = info.get("aweme_id") or info.get("id")
    return str(video_id) if video_id is not None else None


def flatten_post(
    raw_post: Dict[str, Any],
    keyword_id: Optional[int] = None,
    keyword: Optional[str] = None,
    collected_at: Optional[str] = None,
) -> Dict[str, Any]:
    """Flatten a single raw post (as returned in result.data["data"]) into
    a flat dict with the fields required for the CSV output. keyword_id/
    keyword are carried through as columns so a row stays traceable back
    to config/keywords.json once multiple keywords share one output file.
    collected_at is the (caller-supplied) local-timezone timestamp
    string for when this post was scraped - None for posts backfilled
    before this field existed, since that real moment isn't recoverable
    after the fact.
    """
    info = raw_post.get("aweme_info", raw_post) or {}

    author = _get(info, "author", default={}) or {}
    statistics = _get(info, "statistics", default={}) or {}
    music = _get(info, "music", default={}) or {}
    video = _get(info, "video", default={}) or {}
    status = _get(info, "status", default={}) or {}

    post_id = get_post_id(raw_post)
    video_url = f"https://www.tiktok.com/@{author.get('unique_id', '')}/video/{post_id}" if post_id else None

    return {
        "keyword_id": keyword_id,
        "keyword": keyword,
        "post_id": post_id,
        "create_time": info.get("create_time"),
        "create_time_local": _format_unix_timestamp(info.get("create_time")),
        "collected_at": collected_at,
        "desc": info.get("desc"),
        "author_username": author.get("unique_id"),
        "author_nickname": author.get("nickname"),
        "author_followers": _get(author, "follower_count", default=_get(author, "stats", "follower_count")),
        "play_count": statistics.get("play_count"),
        "digg_count": statistics.get("digg_count"),
        "comment_count": statistics.get("comment_count"),
        "share_count": statistics.get("share_count"),
        "collect_count": statistics.get("collect_count"),
        "music_title": music.get("title"),
        "music_author": music.get("author"),
        "video_url": video_url,
        "region": info.get("region"),
        "share_url": info.get("share_url"),
        "desc_language": info.get("desc_language"),
        "author_uid": author.get("uid"),
        "author_following_count": author.get("following_count"),
        "author_verification_type": author.get("verification_type"),
        "author_signature": author.get("signature"),
        "author_region": author.get("region"),
        "download_count": statistics.get("download_count"),
        "forward_count": statistics.get("forward_count"),
        "repost_count": statistics.get("repost_count"),
        "is_delete": status.get("is_delete"),
        "is_prohibited": status.get("is_prohibited"),
        "private_status": status.get("private_status"),
        "allow_comment": status.get("allow_comment"),
        "allow_share": status.get("allow_share"),
    }


def flatten_posts(
    raw_posts: List[Dict[str, Any]],
    keyword_id: Optional[int] = None,
    keyword: Optional[str] = None,
    collected_at: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Flatten a list of raw posts, skipping (and logging) any post that
    fails to flatten rather than aborting the whole batch."""
    rows = []
    for i, raw_post in enumerate(raw_posts):
        try:
            rows.append(flatten_post(raw_post, keyword_id=keyword_id, keyword=keyword, collected_at=collected_at))
        except Exception:
            logger.exception("Failed to flatten post at index %d, skipping it", i)
    return rows
