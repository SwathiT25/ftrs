import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from backend.adapters.platforms.feed import FeedAdapter
from backend.adapters.registry import get_adapter_for_domain


def _page(slug):
    return (
        f"<html><head><title>Article {slug}</title>"
        f"<meta property='article:published_time' content='2026-11-27T04:00:00Z'></head>"
        f"<body><article><p>Unique press release body for {slug} with enough text to pass the "
        f"minimum extraction threshold cleanly during throttle verification.</p></article></body></html>"
    )


class FeedThrottleTests(unittest.TestCase):
    def test_request_delay_spaces_article_fetches(self):
        stamps = []

        def fake_get_html(url, *a, **k):
            stamps.append(time.monotonic())
            return _page(url.rsplit("/", 1)[-1])

        urls = [f"https://throttle.example.org/p{i}" for i in range(4)]
        ad = FeedAdapter(feed_urls=["https://throttle.example.org/feed"], fetch_workers=4, request_delay_seconds=0.3)
        with patch("backend.adapters.platforms.feed.get_html", side_effect=fake_get_html), \
             patch("backend.sitemap_discovery.discover_from_feeds", side_effect=lambda *a, **k: list(urls)):
            recs = list(ad.collect("https://throttle.example.org/", [], datetime.now(timezone.utc) - timedelta(days=3650), None, True, None))
        self.assertEqual(len(recs), 4)
        stamps.sort()
        gaps = [b - a for a, b in zip(stamps, stamps[1:])]
        self.assertTrue(all(g >= 0.25 for g in gaps), f"requests not spaced: {gaps}")

    def test_no_delay_by_default(self):
        ad = FeedAdapter(feed_urls=["https://x.example.org/feed"])
        self.assertIsNone(ad.fetch_workers)
        self.assertEqual(ad.request_delay_seconds, 0.0)

    def test_worldsikh_is_a_throttled_feed_adapter(self):
        ad = get_adapter_for_domain("worldsikh.org")
        self.assertIsInstance(ad, FeedAdapter)
        self.assertEqual(ad.fetch_workers, 1)
        self.assertGreaterEqual(ad.request_delay_seconds, 3.0)
        self.assertIn("https://www.worldsikh.org/press_releases.rss", ad.feed_urls)


if __name__ == "__main__":
    unittest.main()
