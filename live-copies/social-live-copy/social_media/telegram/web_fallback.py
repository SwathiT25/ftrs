"""Standalone session-free Telegram public channel web scraper (`https://t.me/s/<channel>`).

Can be run completely independently of Telethon / `session.session` for testing or as
a fallback when a Telegram MTProto session expires. Reads public channel web previews
and produces records matching the `telegram_posts` / `telegram_posts.json` schema.

Usage:
    python web_fallback.py --channel AltNewsIn,bnonews --hours 24 --limit 10
    python web_fallback.py --from-db --max-channels 3 --limit 5
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import requests
from bs4 import BeautifulSoup

log = logging.getLogger("telegram_web_fallback")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def normalize_channel_handle(raw: str) -> str:
    """Convert `@handle` or `https://t.me/s/handle` into bare channel username."""
    s = (raw or "").strip()
    s = re.sub(r"^https?://(?:t\.me|telegram\.me)/(?:s/)?", "", s, flags=re.I)
    s = s.lstrip("@").split("/")[0].split("?")[0].strip()
    return s


def parse_compact_count(raw: str) -> Optional[int]:
    """Parse view/forward counters like '412', '1.8K', '2.5M' -> int."""
    s = (raw or "").strip().upper().replace(",", "")
    if not s:
        return None
    mult = 1
    if s.endswith("K"):
        mult = 1_000
        s = s[:-1]
    elif s.endswith("M"):
        mult = 1_000_000
        s = s[:-1]
    elif s.endswith("B"):
        mult = 1_000_000_000
        s = s[:-1]
    try:
        return int(float(s) * mult)
    except ValueError:
        return None


def _extract_bg_url(style: str) -> Optional[str]:
    m = re.search(r"url\(['\"]?(https?://[^'\")]+)['\"]?\)", style or "")
    return m.group(1) if m else None


def _parse_datetime(raw: str) -> Optional[datetime]:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _extract_text(msg_el) -> str:
    text_el = msg_el.select_one(".tgme_widget_message_text")
    if not text_el:
        return ""
    for br in text_el.find_all("br"):
        br.replace_with("\n")
    return text_el.get_text("", strip=False).strip()


def _extract_media_and_urls(msg_el, post_url: str) -> tuple[dict[str, Any], Optional[str], list[str]]:
    media: dict[str, Any] = {}
    media_link: Optional[str] = None

    photo = msg_el.select_one("a.tgme_widget_message_photo_wrap")
    video = msg_el.select_one("video.tgme_widget_message_video, video")
    if video and video.get("src"):
        media = {"type": "video", "url": video["src"]}
        media_link = video["src"]
    elif photo:
        bg = _extract_bg_url(photo.get("style", ""))
        media = {"type": "photo", "url": bg or post_url}
        media_link = bg or post_url

    urls: list[str] = []
    seen: set[str] = set()
    for a in msg_el.select(".tgme_widget_message_text a[href], a.tgme_widget_message_link_preview[href]"):
        href = (a.get("href") or "").strip()
        if not href or href in seen:
            continue
        if href.startswith("http"):
            seen.add(href)
            urls.append(href)
    return media, media_link, urls


def parse_channel_page(html: str, channel: str) -> list[dict[str, Any]]:
    """Parse one `https://t.me/s/<channel>` HTML page into normalized message dicts."""
    soup = BeautifulSoup(html, "html.parser")
    now_iso = datetime.now(timezone.utc).isoformat()
    posts: list[dict[str, Any]] = []

    for wrap in soup.select(".tgme_widget_message_wrap .tgme_widget_message"):
        data_post = (wrap.get("data-post") or "").strip()
        if "/" not in data_post:
            continue
        post_chan, msg_id_str = data_post.rsplit("/", 1)
        if not msg_id_str.isdigit():
            continue
        msg_id = int(msg_id_str)
        handle = post_chan or channel
        post_url = f"https://t.me/{handle}/{msg_id}"

        time_el = wrap.select_one("a.tgme_widget_message_date time[datetime]")
        dt = _parse_datetime(time_el.get("datetime", "") if time_el else "")
        dt_iso = dt.isoformat() if dt else None
        display_time = dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC") if dt else None

        text = _extract_text(wrap)
        views_el = wrap.select_one("span.tgme_widget_message_views")
        views = parse_compact_count(views_el.get_text(strip=True)) if views_el else None
        media, media_link, urls = _extract_media_and_urls(wrap, post_url)
        ext_urls = [u for u in urls if not re.match(r"^https?://(?:t\.me|telegram\.me)/", u, re.I)]

        posts.append({
            "platform": "telegram",
            "channel": handle,
            "channel_id": handle,
            "channel_name": handle,
            "message_id": msg_id,
            "created_at_utc": dt_iso,
            "display_time": display_time,
            "posted_at": dt_iso,
            "scraped_at": now_iso,
            "telegram_post_url": post_url,
            "post_url": post_url,
            "text": text,
            "views": views,
            "forwards": None,
            "media": media,
            "media_link": media_link,
            "urls": urls,
            "external_link": ext_urls[0] if ext_urls else None,
            "source": "telegram_web_fallback",
        })
    return posts


def fetch_channel_posts(
    channel: str,
    *,
    limit: int = 20,
    hours: Optional[float] = None,
    max_pages: int = 3,
    timeout: int = 20,
) -> dict[str, Any]:
    """Fetch recent posts from `https://t.me/s/<channel>` without any Telegram session."""
    handle = normalize_channel_handle(channel)
    if not handle:
        return {"channel": channel, "status": "INVALID", "posts": [], "error": "empty handle"}

    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours) if hours else None
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"})

    collected: dict[int, dict[str, Any]] = {}
    before: Optional[int] = None
    try:
        for _ in range(max_pages):
            url = f"https://t.me/s/{handle}"
            params = {"before": str(before)} if before else None
            resp = session.get(url, params=params, timeout=timeout)
            if resp.status_code != 200:
                return {
                    "channel": handle,
                    "status": f"HTTP_{resp.status_code}",
                    "posts": [],
                    "error": f"HTTP {resp.status_code} fetching {url}",
                }
            if "tgme_page_title" in resp.text and "tgme_widget_message" not in resp.text:
                return {
                    "channel": handle,
                    "status": "NO_PREVIEW",
                    "posts": [],
                    "error": "Channel has web preview disabled or is private/missing",
                }
            page_posts = parse_channel_page(resp.text, handle)
            if not page_posts:
                break

            min_id = min(p["message_id"] for p in page_posts)
            hit_cutoff = False
            for p in page_posts:
                dt = _parse_datetime(p.get("posted_at") or "")
                if cutoff and dt and dt < cutoff:
                    hit_cutoff = True
                    continue
                collected[p["message_id"]] = p

            if len(collected) >= limit or hit_cutoff or (before is not None and min_id >= before):
                break
            before = min_id

        ordered = sorted(collected.values(), key=lambda x: x["message_id"], reverse=True)[:limit]
        return {"channel": handle, "status": "OK", "posts": ordered, "error": None}
    except Exception as exc:
        return {"channel": handle, "status": "ERROR", "posts": [], "error": f"{type(exc).__name__}: {exc}"}
    finally:
        session.close()


def _load_channels_from_db(max_channels: int = 5) -> list[str]:
    social_root = Path(__file__).resolve().parent.parent
    if str(social_root) not in sys.path:
        sys.path.insert(0, str(social_root))
    import db_env
    import psycopg2

    db_env.ensure_db_env()
    conn = psycopg2.connect(
        host=os.environ["DB_HOST"],
        port=os.environ["DB_PORT"],
        dbname=os.environ["DB_NAME"],
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
    )
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT value FROM monitor_targets
                WHERE platform = 'telegram' AND target_type = 'channel' AND enabled = TRUE
                ORDER BY id ASC LIMIT %s
                """,
                (max_channels,),
            )
            return [r[0] for r in cur.fetchall()]
    finally:
        conn.close()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
    ap = argparse.ArgumentParser(description="Standalone session-free Telegram t.me/s/ fallback tester")
    ap.add_argument("--channel", default="", help="Comma-separated channel handles (e.g. AltNewsIn,bnonews)")
    ap.add_argument("--from-db", action="store_true", help="Read sample enabled channels from monitor_targets")
    ap.add_argument("--max-channels", type=int, default=3, help="Max channels when --from-db is used")
    ap.add_argument("--limit", type=int, default=5, help="Max posts per channel")
    ap.add_argument("--hours", type=float, default=None, help="Optional lookback hours")
    ap.add_argument("--json-out", default="", help="Optional path to write standalone test JSON")
    args = ap.parse_args()

    channels = [c.strip() for c in args.channel.split(",") if c.strip()]
    if args.from_db and not channels:
        channels = _load_channels_from_db(args.max_channels)
    if not channels:
        channels = ["bnonews", "AltNewsIn"]

    all_posts: list[dict[str, Any]] = []
    ok_count = 0
    for ch in channels:
        res = fetch_channel_posts(ch, limit=args.limit, hours=args.hours)
        log.info("Channel %-20s -> status=%-10s posts=%d error=%s",
                 res["channel"], res["status"], len(res["posts"]), res["error"])
        if res["status"] == "OK":
            ok_count += 1
        all_posts.extend(res["posts"])

    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(all_posts, indent=2, ensure_ascii=False), encoding="utf-8")
        log.info("Wrote %d posts to %s", len(all_posts), out)
    elif all_posts:
        print(json.dumps(all_posts[0], indent=2, ensure_ascii=False)[:700])

    return 0 if ok_count > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
