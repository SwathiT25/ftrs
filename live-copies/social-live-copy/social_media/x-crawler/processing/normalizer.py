"""Turn raw scraped dicts into a clean, consistent schema."""
import re
from datetime import datetime, timezone
from typing import Optional

HREF_RE = re.compile(r"^/([^/]+)/status/(\d+)")
HASHTAG_RE = re.compile(r"(?<!\w)#(\w+)")
MENTION_RE = re.compile(r"(?<!\w)@(\w{1,15})")
METRIC_RE = re.compile(r"([\d.,]+\s*[KMB]?)\s+(repl|repost|like|bookmark|view)", re.I)


def parse_count(value) -> int:
    """'1.2K' -> 1200, '3,450' -> 3450, None -> 0"""
    if value is None:
        return 0
    s = str(value).strip().upper().replace(",", "").replace(" ", "")
    if not s:
        return 0
    mult = 1
    if s[-1] in "KMB":
        mult = {"K": 1_000, "M": 1_000_000, "B": 1_000_000_000}[s[-1]]
        s = s[:-1]
    try:
        return int(float(s) * mult)
    except ValueError:
        return 0


def _parse_metrics(label: Optional[str]) -> dict:
    out = {"replies": 0, "reposts": 0, "likes": 0, "bookmarks": 0, "views": 0}
    if not label:
        return out
    keymap = {"repl": "replies", "repost": "reposts", "like": "likes",
              "bookmark": "bookmarks", "view": "views"}
    for num, kind in METRIC_RE.findall(label):
        out[keymap[kind.lower()]] = parse_count(num)
    return out


def _clean_text(text: str) -> str:
    text = (text or "").replace("\u200b", "")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def normalize_tweet(raw: dict) -> Optional[dict]:
    m = HREF_RE.match(raw.get("href") or "")
    if not m:
        return None
    author, tweet_id = m.group(1), m.group(2)

    display_name = None
    if raw.get("user_block"):
        display_name = raw["user_block"].split("\n")[0].strip() or None

    text = _clean_text(raw.get("text", ""))
    created_at = raw.get("datetime")
    if created_at:
        try:
            created_at = datetime.fromisoformat(created_at.replace("Z", "+00:00")).isoformat()
        except ValueError:
            pass

    social = (raw.get("social_context") or "").lower()
    media = [m for m in (raw.get("media") or []) if isinstance(m, dict)]
    media_urls = [m["url"] for m in media if m.get("url")]

    return {
        "id": tweet_id,
        "url": f"https://x.com/{author}/status/{tweet_id}",
        "author_username": author,
        "author_name": display_name,
        "text": text,
        "lang": raw.get("lang"),
        "created_at": created_at,
        "hashtags": sorted({h.lower() for h in HASHTAG_RE.findall(text)}),
        "mentions": sorted({u.lower() for u in MENTION_RE.findall(text)}),
        "urls": [u for u in (raw.get("links") or []) if u.startswith("http")],
        "media": media,            # [{type, url, thumbnail_url, ...}]
        "media_urls": media_urls,  # flat list of direct photo/video file URLs
        "in_reply_to_id": raw.get("in_reply_to_id"),
        "conversation_id": raw.get("conversation_id"),
        "has_video": bool(raw.get("has_video")) or any(
            m.get("type") in ("video", "animated_gif") for m in media),
        "is_repost": "reposted" in social,
        "is_pinned": "pinned" in social,
        **{f"{k}_count": v for k, v in _parse_metrics(raw.get("metrics_label")).items()},
        "sources": [{"type": raw.get("source_type"), "value": raw.get("source_value")}],
        "scraped_at": datetime.now(timezone.utc).isoformat(),
    }


def normalize_all(raw_tweets: list) -> list:
    out = []
    for r in raw_tweets:
        n = normalize_tweet(r)
        if n:
            out.append(n)
    return out
