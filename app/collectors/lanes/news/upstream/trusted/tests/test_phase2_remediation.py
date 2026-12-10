import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend.article_upsert import (
    compute_article_content_hash,
    compute_url_hash,
    should_recheck_discovered_url,
    upsert_crawled_article,
)
from backend.database import Base
from backend.failure_classifier import (
    BATCH_EXECUTION_TIERS,
    TIER_BY_CATEGORY,
    classify_failure_code,
    is_code_retryable,
    resolve_site_tier,
)
from backend.models import CrawledURL, PipelineRunSite, SearchQuery
from backend.pipeline_logger import PipelineRunLogger
from backend.queue_manager import is_recoverable_failure, process_search_query


class Phase2RemediationTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "phase2_test.db")
        self.lock_path = os.path.join(self.tmpdir.name, "phase2.lock")
        self.prev_env = {
            "KS_PROCESS_LOCK_PATH": os.environ.get("KS_PROCESS_LOCK_PATH"),
            "KS_SKIP_AUTO_REPORTS": os.environ.get("KS_SKIP_AUTO_REPORTS"),
        }
        os.environ["KS_PROCESS_LOCK_PATH"] = self.lock_path
        os.environ["KS_SKIP_AUTO_REPORTS"] = "1"

        self.engine = create_engine(
            f"sqlite:///{self.db_path}",
            connect_args={"check_same_thread": False},
        )
        Base.metadata.create_all(bind=self.engine)
        self.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)

    def tearDown(self):
        self.engine.dispose()
        for k, v in self.prev_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmpdir.cleanup()

    def test_hash_upsert_revision_and_24h_discovery_refresh(self):
        db = self.SessionLocal()
        try:
            q = SearchQuery(keyword="", source_type="direct", status="pending")
            db.add(q)
            db.commit()
            db.refresh(q)

            url = "https://news.example.org/2026/11/27/story-alpha?utm_source=x"
            now_utc = datetime.now(timezone.utc)

            # 1. Insert new article with missing publish date -> published_at defaults to discovered_at
            act1, row1 = upsert_crawled_article(
                db,
                search_id=q.id,
                url=url,
                domain="news.example.org",
                title="Initial Headline",
                full_content="Initial article body content for testing.",
                published_date=None,
                discovered_at=now_utc,
                commit=True,
            )
            self.assertEqual(act1, "inserted")
            self.assertEqual(len(row1.url_hash), 64)
            self.assertEqual(len(row1.content_hash), 64)
            self.assertEqual(row1.revision_count, 1)
            self.assertIsNotNone(row1.published_at)

            # 2. Same URL & identical title/body -> skip DB write cleanly
            act2, row2 = upsert_crawled_article(
                db,
                search_id=q.id,
                url="https://news.example.org/2026/11/27/story-alpha",
                domain="news.example.org",
                title="Initial Headline",
                full_content="Initial   article body content for testing.",
                discovered_at=now_utc,
                commit=True,
            )
            self.assertEqual(act2, "skipped_unchanged")
            self.assertEqual(row2.revision_count, 1)

            # 3. Same URL & changed body -> UPDATE + increment revision_count
            act3, row3 = upsert_crawled_article(
                db,
                search_id=q.id,
                url=url,
                domain="news.example.org",
                title="Updated Evening Headline",
                full_content="Updated body content with breaking evening details.",
                discovered_at=now_utc,
                commit=True,
            )
            self.assertEqual(act3, "updated")
            self.assertEqual(row3.revision_count, 2)
            self.assertEqual(row3.title, "Updated Evening Headline")
            self.assertEqual(row3.content_hash, compute_article_content_hash("Updated Evening Headline", "Updated body content with breaking evening details."))

            # 4. Discovery 24h refresh gate
            recheck_24h, reason_24h, _ = should_recheck_discovered_url(db, url, rolling_hours=24)
            self.assertTrue(recheck_24h)
            self.assertEqual(reason_24h, "WITHIN_24H_WINDOW")

            # Simulate old >48h article unchanged -> skip immediately
            row3.updated_at = now_utc - timedelta(hours=72)
            row3.discovered_at = now_utc - timedelta(hours=72)
            row3.published_at = now_utc - timedelta(hours=72)
            db.commit()

            recheck_old, reason_old, _ = should_recheck_discovered_url(db, url, rolling_hours=24)
            self.assertFalse(recheck_old)
            self.assertEqual(reason_old, "SKIP_UNCHANGED_OLD")

            # Headline changed or newer <lastmod> -> re-check even if >24h old
            recheck_hd, reason_hd, _ = should_recheck_discovered_url(
                db, url, feed_lastmod=now_utc, rolling_hours=24
            )
            self.assertTrue(recheck_hd)
            self.assertEqual(reason_hd, "FEED_DATE_UPDATED")
        finally:
            db.close()

    def test_error_classification_and_retry_gates_and_logger_info(self):
        cases = [
            ("Cloudflare Turnstile cf-ray challenge", 403, "CF_BLOCK", False),
            ("HTTP 403 Client Error: Forbidden", 403, "HTTP_403", False),
            ("HTTP 404 Not Found", 404, "HTTP_404", False),
            ("Crawling forbidden by robots.txt Disallow: /", None, "ROBOTS_DISALLOWED", False),
            ("GEO_BLOCKED_NO_VPN: egress blocked", None, "GEO_BLOCKED_NO_VPN", False),
            ("NameResolutionError: NXDOMAIN", None, "DNS_NXDOMAIN", False),
            ("SSLCertVerificationError: certificate verify failed", None, "SSL_ERROR", False),
            ("429 Too Many Requests", 429, "HTTP_429", True),
            ("503 Service Unavailable", 503, "HTTP_5XX", True),
            ("ReadTimeoutError: read timed out", None, "HARD_TIMEOUT", True),
        ]
        for msg, sc, expected_code, expected_retry in cases:
            code = classify_failure_code(msg, status_code=sc)
            self.assertEqual(code, expected_code)
            self.assertEqual(is_code_retryable(code, msg), expected_retry)
            self.assertEqual(is_recoverable_failure("FAILED", msg), expected_retry)

        # Verify PipelineRunLogger.info() never raises AttributeError (AutoRecovery fix)
        run_logger = PipelineRunLogger(pipeline_name="test_run")
        run_logger.info("[AutoRecovery] Starting recovery pass test")

    def test_6_batch_definitions_complete(self):
        # 6-Batch model: Cat C+D merged into Batch 3 (Slow & Heavy Tail)
        self.assertEqual(len(BATCH_EXECUTION_TIERS), 6)
        # Canonical batch list keyed by primary category
        cats = {t["category"]: t for t in BATCH_EXECUTION_TIERS}
        self.assertEqual((cats["A"]["timeout_s"], cats["A"]["concurrency"], cats["A"]["max_retries"]), (120, 8, 2))
        self.assertEqual((cats["B"]["timeout_s"], cats["B"]["concurrency"], cats["B"]["max_retries"]), (240, 6, 2))
        # Batch 3 primary category is C (C+D merged); Batch 3 entry uses Cat C key
        self.assertEqual((cats["C"]["timeout_s"], cats["C"]["concurrency"], cats["C"]["max_retries"]), (600, 4, 1))
        # Cat D is now a sub-spec within Batch 3; look it up via TIER_BY_CATEGORY
        self.assertEqual((TIER_BY_CATEGORY["D"]["timeout_s"], TIER_BY_CATEGORY["D"]["concurrency"], TIER_BY_CATEGORY["D"]["max_retries"]), (600, 3, 1))
        self.assertEqual((cats["G"]["timeout_s"], cats["G"]["concurrency"], cats["G"]["max_retries"]), (90, 6, 0))
        self.assertEqual((cats["F"]["timeout_s"], cats["F"]["concurrency"], cats["F"]["max_retries"]), (60, 4, 0))
        self.assertEqual((cats["E"]["timeout_s"], cats["E"]["concurrency"], cats["E"]["max_retries"]), (300, 5, 2))

        tier_geo = resolve_site_tier({"network_flag": "GEO_BLOCKED_NO_VPN"})
        self.assertEqual(tier_geo["category"], "F")
        self.assertEqual(tier_geo["batch_num"], 5)

        # Playwright render_mode → Cat D → Batch 3 (Cat D is sub-spec of Batch 3)
        tier_pw = resolve_site_tier({"render_mode": "playwright"})
        self.assertEqual(tier_pw["category"], "D")
        self.assertEqual(tier_pw["batch_num"], 3)

    def test_isolated_queue_cap_20_depth1_seed_error_propagation_and_partial_yield(self):
        # Verify:
        # 1. Blocked seed returns FAILED with explicit [HTTP_403] (never masked as EMPTY)
        # 2. Adapter 0-match fallback caps to <=20 candidate article links at depth 1 (ignores pagination ?page=2)
        db = self.SessionLocal()
        try:
            q = SearchQuery(
                keyword="",
                source_type="direct",
                direct_urls="https://blocked.example.org/\nhttps://captest.example.net/",
                status="pending",
            )
            db.add(q)
            db.commit()
            db.refresh(q)
            qid = q.id
        finally:
            db.close()

        links_html = "".join(
            f'<a href="https://captest.example.net/2026/11/27/post-{i}">Post {i}</a>'
            for i in range(1, 36)
        ) + '<a href="https://captest.example.net/news?page=2">Next Page</a>'
        seed_html = f"<html><body>{links_html}</body></html>"
        article_html_tpl = (
            "<html><head><title>Article Title</title>"
            "<meta property='article:published_time' content='2026-11-27T04:00:00Z'></head>"
            "<body><article><p>Live news body content published today for cap and micro-batch verification. "
            "Extended paragraph ensuring extraction passes threshold cleanly.</p></article></body></html>"
        )

        fetched_urls = []

        def fake_fetch(self, url, engine="fast", ignore_robots=False, allow_selenium_fallback=True, discovery=False):
            fetched_urls.append(url)
            if "blocked.example.org" in url:
                raise RuntimeError("HTTP 403 Client Error: Forbidden")
            if url.rstrip("/") == "https://captest.example.net":
                return seed_html
            if "page=2" in url:
                raise AssertionError("Depth-1 cap violated: paginated URL fetched during fallback!")
            slug = url.rsplit("/", 1)[-1]
            return (
                f"<html><head><title>Article {slug}</title>"
                f"<meta property='article:published_time' content='2026-11-27T04:00:00Z'></head>"
                f"<body><article><p>Unique news body content for {slug} published today during verification. "
                f"Extended paragraph {slug} ensuring extraction passes threshold cleanly.</p></article></body></html>"
            )

        from backend.adapters.base import SiteAdapter

        class _ZeroAdapter(SiteAdapter):
            name = "declarative"

            def collect(self, seed_url, keywords, since, until, full_dump, cursor):
                return iter(())

        def fake_adapter(domain):
            if "captest.example.net" in domain:
                return _ZeroAdapter()
            return None

        with patch("backend.database.SessionLocal", self.SessionLocal), \
             patch("backend.queue_manager.SessionLocal", self.SessionLocal), \
             patch("backend.crawler.Crawler.fetch_page", new=fake_fetch), \
             patch("backend.adapters.registry.get_adapter_for_domain", side_effect=fake_adapter), \
             patch("backend.adapters.dispatch.get_adapter_for_domain", side_effect=fake_adapter), \
             patch("backend.sitemap_discovery.discover_from_sitemap", return_value=[]), \
             patch("backend.sitemap_discovery.discover_from_feeds", return_value=[]), \
             patch("backend.postgres_integration.export_search_to_postgres", return_value=(0, 0, 0)), \
             patch.dict(os.environ, {"KS_MAX_SITE_RETRIES": "0"}):
            process_search_query(qid)

        db = self.SessionLocal()
        try:
            sites = {
                r.domain: r
                for r in db.scalars(select(PipelineRunSite)).all()
            }
            self.assertIn("blocked.example.org", sites)
            self.assertEqual(sites["blocked.example.org"].status, "FAILED")
            self.assertIn("HTTP_403", sites["blocked.example.org"].error_message or "")

            self.assertIn("captest.example.net", sites)
            self.assertEqual(sites["captest.example.net"].status, "SUCCESS")
            cap_rows = db.scalars(select(CrawledURL).where(CrawledURL.search_id == qid, CrawledURL.domain == "captest.example.net")).all()
            # Strictly capped at <=20 candidate article links at depth 1
            self.assertLessEqual(len(cap_rows), 20)
            self.assertEqual(len(cap_rows), 20)
            self.assertFalse(any("page=2" in u for u in fetched_urls))
        finally:
            db.close()

    def test_soft_stop_marks_partial_success_and_flushes_articles(self):
        from backend.adapters.base import ArticleRecord, SiteAdapter

        db = self.SessionLocal()
        try:
            q = SearchQuery(
                keyword="",
                source_type="direct",
                direct_urls="https://highyield.example.com/",
                status="pending",
            )
            db.add(q)
            db.commit()
            db.refresh(q)
            qid = q.id
        finally:
            db.close()

        class _SlowHighYieldAdapter(SiteAdapter):
            name = "declarative"

            def collect(self, seed_url, keywords, since, until, full_dump, cursor):
                import time as _t
                for i in range(1, 20):
                    yield ArticleRecord(
                        url=f"https://highyield.example.com/news/{i}",
                        title=f"Story {i}",
                        full_content=f"Valid news body content for story {i} published today.",
                        published_date=datetime.now(timezone.utc),
                    )
                    if i >= 3:
                        _t.sleep(0.7)

        fake_tiers = [
            {
                "batch_num": 1,
                "batch_name": "Batch 1 (Cat A – Fast Core)",
                "category": "A",
                "timeout_s": 8,
                "soft_stop_s": 1,
                "concurrency": 2,
                "batch_cap_minutes": 1,
                "max_retries": 0,
                "backoff_seconds": [],
                "retry_policy": "0",
            }
        ]

        with patch("backend.database.SessionLocal", self.SessionLocal), \
             patch("backend.queue_manager.SessionLocal", self.SessionLocal), \
             patch("backend.adapters.registry.get_adapter_for_domain", return_value=_SlowHighYieldAdapter()), \
             patch("backend.adapters.dispatch.get_adapter_for_domain", return_value=_SlowHighYieldAdapter()), \
             patch("backend.failure_classifier.BATCH_EXECUTION_TIERS", fake_tiers), \
             patch("backend.failure_classifier.resolve_site_tier", return_value=fake_tiers[0]), \
             patch("backend.failure_classifier.TIER_BY_CATEGORY", {"A": fake_tiers[0], "B": fake_tiers[0]}), \
             patch("backend.postgres_integration.export_search_to_postgres", return_value=(0, 0, 0)), \
             patch.dict(os.environ, {"KS_MAX_SITE_RETRIES": "0"}):
            process_search_query(qid)

        db = self.SessionLocal()
        try:
            row = db.scalars(select(PipelineRunSite).where(PipelineRunSite.domain == "highyield.example.com")).first()
            self.assertIsNotNone(row)
            self.assertEqual(row.status, "PARTIAL_SUCCESS")
            self.assertGreaterEqual(row.articles_stored, 3)
            persisted = db.scalars(select(CrawledURL).where(CrawledURL.search_id == qid)).all()
            self.assertGreaterEqual(len(persisted), 3)
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
