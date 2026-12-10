"""
reddit/reddit_data.py
======================
Reddit scraper via Apify dataset URL + RSS feeds.
Output  →  output/reddit/reddit_posts.json

JSON schema per record:
{
  "id":        "...",
  "platform":  "reddit",
  "source":    "apify" | "rss",
  "author":    { "username": "...", "is_verified": false },
  "content": {
    "title":    "...",
    "text":     "...",
    "post_url": "https://...",
    "language": "en",
    "hashtags": []
  },
  "engagement": {
    "upvotes":  0,
    "comments": 0
  },
  "platform_metadata": {
    "subreddit":     "worldnews",
    "upvote_ratio":  0.95,
    "is_video":      false
  },
  "collected_at": "2025-01-01T12:00:00"
}
"""

import json
import hashlib
import logging
import requests
import feedparser
from datetime import datetime
from pathlib import Path

try:
    from langdetect import detect as _langdetect
    def detect_language(text: str) -> str:
        try:
            return _langdetect(text)
        except Exception:
            return "unknown"
except ImportError:
    def detect_language(text: str) -> str:
        return "unknown"

_HERE = Path(__file__).resolve().parent


# ── HELPERS ───────────────────────────────────────────────────
def _load_config() -> dict:
    with open(_HERE / "config.json", "r", encoding="utf-8") as f:
        return json.load(f)


def _content_hash(text: str) -> str:
    return hashlib.md5((text or "").encode("utf-8")).hexdigest()


# ── FETCH APIFY ───────────────────────────────────────────────
def _fetch_apify(dataset_url: str, logger: logging.Logger) -> list:
    try:
        resp = requests.get(dataset_url, timeout=60)
        resp.raise_for_status()
        data = resp.json()
        logger.info("Apify returned %d records.", len(data))
        return data
    except Exception as exc:
        logger.warning("Apify fetch failed: %s", exc)
        return []


# ── FETCH RSS ─────────────────────────────────────────────────
def _fetch_rss(feeds: list, logger: logging.Logger) -> list:
    records = []
    for url in feeds:
        try:
            feed = feedparser.parse(url)
            for entry in feed.entries:
                records.append({
                    "title":     entry.get("title", ""),
                    "url":       entry.get("link", ""),
                    "summary":   entry.get("summary", ""),
                    "published": entry.get("published", ""),
                })
            logger.info("RSS %s → %d entries.", url, len(feed.entries))
        except Exception as exc:
            logger.warning("RSS error (%s): %s", url, exc)
    return records


# ── CONVERTERS ────────────────────────────────────────────────
def _convert_apify(raw: dict) -> dict:
    text = raw.get("body", "")
    return {
        "id":       raw.get("id") or _content_hash(raw.get("url", "")),
        "platform": "reddit",
        "source":   "apify",
        "author": {
            "username":   raw.get("username", ""),
            "is_verified": False,
        },
        "content": {
            "title":    raw.get("title", ""),
            "text":     text,
            "post_url": raw.get("url", ""),
            "language": detect_language(text),
            "hashtags": [],
        },
        "engagement": {
            "upvotes":  int(raw.get("upVotes", 0) or 0),
            "comments": int(raw.get("numberOfComments", 0) or 0),
        },
        "platform_metadata": {
            "subreddit":    raw.get("parsedCommunityName", ""),
            "upvote_ratio": raw.get("upVoteRatio"),
            "flair":        raw.get("flair", ""),
            "is_video":     raw.get("isVideo", False),
            "over18":       raw.get("over18", False),
        },
        "collected_at": datetime.utcnow().isoformat(),
        "_hash":        _content_hash(text),
    }


def _convert_rss(raw: dict) -> dict:
    text = raw.get("summary", "")
    return {
        "id":       _content_hash(raw.get("url", "")),
        "platform": "reddit",
        "source":   "rss",
        "author": {
            "username":   "",
            "is_verified": False,
        },
        "content": {
            "title":    raw.get("title", ""),
            "text":     text,
            "post_url": raw.get("url", ""),
            "language": detect_language(text),
            "hashtags": [],
        },
        "engagement": {
            "upvotes":  0,
            "comments": 0,
        },
        "platform_metadata": {
            "published": raw.get("published", ""),
        },
        "collected_at": datetime.utcnow().isoformat(),
        "_hash":        _content_hash(text),
    }


# ── PUBLIC ENTRY POINT ────────────────────────────────────────
def run(output_folder: str, logger: logging.Logger = None) -> None:
    """
    Called by main.py.
    Saves:  output/reddit/reddit_posts.json
    """
    if logger is None:
        logger = logging.getLogger(__name__)

    output_path = Path(output_folder)
    output_path.mkdir(parents=True, exist_ok=True)

    try:
        config = _load_config()
    except Exception as exc:
        logger.error("Cannot load config.json: %s", exc)
        raise

    # ── Fetch data ────────────────────────────────────────────
    apify_cfg  = config.get("sources", {}).get("apify", {})
    rss_cfg    = config.get("sources", {}).get("rss", {})

    apify_raw: list = []
    if apify_cfg.get("enabled") and apify_cfg.get("dataset_url") not in ("", "YOUR_APIFY_DATASET_URL"):
        apify_raw = _fetch_apify(apify_cfg["dataset_url"], logger)
    else:
        logger.info("Apify source disabled or URL not set — skipping.")

    rss_raw: list = []
    if rss_cfg.get("enabled"):
        rss_raw = _fetch_rss(rss_cfg.get("feeds", []), logger)

    # ── Convert & dedup ───────────────────────────────────────
    seen_hashes: set  = set()
    new_records: list = []

    for raw in apify_raw:
        rec = _convert_apify(raw)
        h   = rec.pop("_hash")
        if h not in seen_hashes:
            seen_hashes.add(h)
            new_records.append(rec)

    for raw in rss_raw:
        rec = _convert_rss(raw)
        h   = rec.pop("_hash")
        if h not in seen_hashes:
            seen_hashes.add(h)
            new_records.append(rec)

    logger.info("New unique records this run: %d", len(new_records))

    # ── Merge with existing ───────────────────────────────────
    output_file = output_path / "reddit_posts.json"
    existing: list = []
    if output_file.exists():
        try:
            with open(output_file, "r", encoding="utf-8") as f:
                existing = json.load(f)
                if not isinstance(existing, list):
                    existing = []
        except (json.JSONDecodeError, IOError):
            existing = []

    existing_ids = {r.get("id") for r in existing if isinstance(r, dict)}
    unique_new   = [r for r in new_records if r["id"] not in existing_ids]
    final        = existing + unique_new

    try:
        with open(output_file, "w", encoding="utf-8") as f:
            json.dump(final, f, indent=2, ensure_ascii=False)
        logger.info(
            "Saved %d new records (total %d) → %s",
            len(unique_new), len(final), output_file,
        )
    except IOError as exc:
        logger.error("Failed to write %s: %s", output_file, exc)
        raise


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run(str(Path(__file__).resolve().parents[1] / "output" / "reddit"))
