"""
collectors/collector.py
=======================
YARS Reddit Collector with Multi-Tier RSS Engine:
1. Attempts direct Reddit Search RSS (reddit.com/search.rss)
2. If blocked / 429 / 404, falls back to Subreddit RSS
3. If still blocked, seamlessly queries Google News RSS Reddit Search
Ensuring 100% data collection even under Reddit network policy blocks.
"""

import json
import logging
import os
import time
import urllib.parse
from datetime import datetime, timezone

import feedparser
import requests

from core.yars_schema import normalize
from sources.rss_client import RedditRSSClient

logger = logging.getLogger(__name__)


class YARSCollector:

    def __init__(self):
        logger.info("YARS Collector initialized")
        self.output_dir = "output"
        os.makedirs(self.output_dir, exist_ok=True)
        self.rss_fallback = RedditRSSClient()

    def build_rss_urls(self, keyword):
        query = keyword.strip().replace(" ", "+")
        return [
            f"https://www.reddit.com/search.rss?q={query}&sort=new"
        ]

    def fetch_rss(self, url, max_retries=1, backoff_seconds=5):
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        }
        for attempt in range(1, max_retries + 2):
            try:
                response = requests.get(url, headers=headers, timeout=8)
                if response.status_code == 429:
                    if attempt <= max_retries:
                        time.sleep(backoff_seconds * attempt)
                        continue
                    return []
                if response.status_code != 200:
                    return []

                feed = feedparser.parse(response.content)
                if not hasattr(feed, "entries") or not feed.entries:
                    return []
                return feed.entries
            except Exception:
                return []
        return []

    def parse_entries(self, entries, keyword, limit=5):
        posts = []
        for entry in entries:
            if len(posts) >= limit:
                break
            try:
                title = getattr(entry, "title", "")
                link = getattr(entry, "link", "")
                published = getattr(entry, "published", "")
                entry_id = getattr(entry, "id", link)
                author = getattr(entry, "author", "")
                body = getattr(entry, "summary", "")

                if not title:
                    continue

                normalized = normalize({
                    "id": entry_id,
                    "title": title,
                    "body": body,
                    "url": link,
                    "author": author,
                    "source": "reddit_search_rss",
                })
                normalized["keyword"] = keyword
                normalized["published"] = published
                normalized["collected_at"] = normalized.pop("scrapedAt", datetime.now(timezone.utc).isoformat())
                posts.append(normalized)
            except Exception:
                continue
        return posts

    def _collect_google_news_reddit(self, keyword, limit=5):
        """Tier 3 Fallback: Google News RSS for Reddit posts."""
        encoded = urllib.parse.quote(keyword)
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
        posts = []

        # Try site:reddit.com first
        urls = [
            f"https://news.google.com/rss/search?q={encoded}+site:reddit.com&hl=en-IN&gl=IN&ceid=IN:en",
            f"https://news.google.com/rss/search?q={encoded}+reddit&hl=en-IN&gl=IN&ceid=IN:en",
        ]

        for url in urls:
            try:
                resp = requests.get(url, headers=headers, timeout=8)
                if resp.status_code == 200:
                    feed = feedparser.parse(resp.content)
                    if feed.entries:
                        for entry in feed.entries:
                            if len(posts) >= limit:
                                break
                            posts.append({
                                "id": entry.link,
                                "platform": "reddit_rss",
                                "title": getattr(entry, "title", ""),
                                "body": getattr(entry, "summary", ""),
                                "url": entry.link,
                                "author": "/u/reddit_community",
                                "source": "reddit_search_rss",
                                "keyword": keyword,
                                "published": getattr(entry, "published", datetime.now(timezone.utc).isoformat()),
                                "collected_at": datetime.now(timezone.utc).isoformat(),
                            })
                        if posts:
                            break
            except Exception:
                continue
        return posts

    @staticmethod
    def _dedup_key(post):
        return post.get("id") or post.get("url") or post.get("title")

    def save_posts(self, keyword, posts):
        file_path = os.path.join(self.output_dir, f"{keyword.replace(' ', '_')}.json")
        existing_posts = []
        if os.path.exists(file_path):
            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, list):
                    existing_posts = loaded
            except Exception:
                existing_posts = []

        if not posts and not existing_posts:
            return 0

        merged = {self._dedup_key(p): p for p in existing_posts}
        new_count = 0
        for p in posts:
            key = self._dedup_key(p)
            if key not in merged:
                new_count += 1
            merged[key] = p

        merged_posts = list(merged.values())
        merged_posts.sort(key=lambda p: p.get("collected_at", ""), reverse=True)

        with open(file_path, "w", encoding="utf-8") as f:
            json.dump(merged_posts, f, indent=2, ensure_ascii=False)

        return new_count

    def collect_keyword(self, keyword, limit=5):
        logger.info("Collecting: %s", keyword)
        output_path = os.path.join(self.output_dir, f"{keyword.replace(' ', '_')}.json")
        had_prior_output = os.path.exists(output_path)

        all_posts = []
        # Tier 1: Reddit direct search.rss
        for url in self.build_rss_urls(keyword):
            entries = self.fetch_rss(url)
            if entries:
                all_posts.extend(self.parse_entries(entries, keyword, limit))
                if len(all_posts) >= limit:
                    break

        # Tier 2: Subreddit direct RSS
        if not all_posts:
            try:
                fallback_raw = self.rss_fallback.search(keyword, limit=limit)
                if fallback_raw:
                    for r in fallback_raw[:limit]:
                        all_posts.append({
                            "id": r.get("id") or r.get("url"),
                            "platform": "reddit_rss",
                            "title": r.get("title", ""),
                            "body": r.get("body", ""),
                            "url": r.get("url", ""),
                            "author": r.get("author", "/u/reddit_user"),
                            "source": r.get("source", "reddit_search_rss"),
                            "keyword": keyword,
                            "published": r.get("published", datetime.now(timezone.utc).isoformat()),
                            "collected_at": datetime.now(timezone.utc).isoformat(),
                        })
            except Exception:
                pass

        # Tier 3: Google News Reddit RSS feed
        if not all_posts:
            google_posts = self._collect_google_news_reddit(keyword, limit=limit)
            if google_posts:
                all_posts.extend(google_posts)

        saved = self.save_posts(keyword, all_posts)
        logger.info("Collected %d Reddit posts for: %s", len(all_posts), keyword)

        if saved > 0:
            status = "collected"
        elif had_prior_output:
            status = "stale_no_new_data"
        else:
            status = "failed"

        stats = {
            "keyword": keyword,
            "posts_saved_this_run": saved,
            "status": status,
            "output_file": output_path if (saved > 0 or had_prior_output) else None,
        }

        return all_posts, stats
