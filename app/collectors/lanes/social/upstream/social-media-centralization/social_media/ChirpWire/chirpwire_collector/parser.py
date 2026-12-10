from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from bs4 import BeautifulSoup

RELATIVE_TIME_RE = re.compile(
    r"(\d+)\s*(second|minute|hour|day|week|month|year)s?\s*ago", re.IGNORECASE
)
JUST_NOW_RE = re.compile(r"just now", re.IGNORECASE)

KNOWN_MEDIA_CLASSES = (
    "publication-image",
    "publication-video",
    "publication-audio",
    "publication-document",
)

# Approximate — accepted per plan.md, since ChirpWire never exposes an
# absolute/ISO timestamp, only rounded relative strings like "3 days ago".
UNIT_SECONDS = {
    "second": 1,
    "minute": 60,
    "hour": 3600,
    "day": 86400,
    "week": 7 * 86400,
    "month": 30 * 86400,
    "year": 365 * 86400,
}


@dataclass
class ParsedPost:
    post_id: str
    thread_url: str
    author_handle: str
    author_name: str
    text: str
    hashtags: list[str]
    media: list[dict]
    relative_time_text: str
    estimated_time_utc: str | None  # ISO 8601, approximate
    seconds_ago: int | None
    raw_html: str


def parse_relative_time(text: str, anchor: datetime) -> tuple[datetime | None, int | None]:
    text = text.strip()
    if JUST_NOW_RE.search(text):
        return anchor, 0
    match = RELATIVE_TIME_RE.search(text)
    if not match:
        return None, None
    amount = int(match.group(1))
    unit = match.group(2).lower()
    seconds = amount * UNIT_SECONDS[unit]
    return anchor - timedelta(seconds=seconds), seconds


def parse_search_html(html: str, fetched_at: datetime | None = None) -> list[ParsedPost]:
    """Parse one page's HTML fragment (the 'html' value from the explore
    search/load_more API) into a list of posts.
    """
    fetched_at = fetched_at or datetime.now(timezone.utc)
    soup = BeautifulSoup(html, "html.parser")
    posts: list[ParsedPost] = []

    for item in soup.select("div.post-list-item[data-list-item]"):
        post_id = item.get("data-list-item", "").strip()
        if not post_id:
            continue

        author_handle = ""
        author_name = ""
        username_link = item.select_one(".post-username a[href]")
        if username_link:
            href = username_link.get("href", "")
            author_handle = href.rstrip("/").rsplit("/", 1)[-1]
            name_el = username_link.select_one(".user-name-holder__name")
            author_name = name_el.get_text(strip=True) if name_el else username_link.get_text(strip=True)

        time_el = item.select_one(".post-time")
        relative_time_text = time_el.get_text(strip=True) if time_el else ""
        estimated_dt, seconds_ago = parse_relative_time(relative_time_text, fetched_at)

        text_el = item.select_one(f'div[data-post-text="{post_id}"]')
        text = text_el.get_text(separator=" ", strip=True) if text_el else ""

        hashtags: list[str] = []
        if text_el:
            for a in text_el.select("a.inline-link[href]"):
                label = a.get_text(strip=True)
                href = a.get("href", "")
                is_hashtag = label.startswith("#") or "explore/posts?q=" in href
                if not is_hashtag:
                    continue
                tag = label.lstrip("#") if label.startswith("#") else href.rsplit("q=", 1)[-1]
                if tag:
                    hashtags.append(tag)

        media: list[dict] = []
        for media_el in item.select(", ".join(f".{c}" for c in KNOWN_MEDIA_CLASSES)):
            link = media_el.select_one("a[href]")
            img = media_el.select_one("img[data-src]")
            source = media_el.select_one("source[src]")
            url = (
                (link.get("href") if link else None)
                or (img.get("data-src") if img else None)
                or (source.get("src") if source else None)
            )
            if url:
                element_classes = media_el.get("class", [])
                kind = next((c for c in KNOWN_MEDIA_CLASSES if c in element_classes), "unknown")
                media.append({"url": url, "kind": kind})

        posts.append(
            ParsedPost(
                post_id=post_id,
                thread_url=f"https://chirpwire.net/thread/{post_id}",
                author_handle=author_handle,
                author_name=author_name,
                text=text,
                hashtags=hashtags,
                media=media,
                relative_time_text=relative_time_text,
                estimated_time_utc=estimated_dt.isoformat() if estimated_dt else None,
                seconds_ago=seconds_ago,
                raw_html=str(item),
            )
        )

    return posts
