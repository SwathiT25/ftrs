import os
import tempfile
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend.database import Base
from backend.models import PipelineRunSite, SearchQuery
from backend import queue_manager
from backend.queue_manager import process_search_query


class SecondChancePassTests(unittest.TestCase):
    """A site that 403s on the first pass (a transient WAF blip) is retried once after
    all batches finish; with KS_SECOND_CHANCE_PASS=false it stays FAILED."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.prev_env = {k: os.environ.get(k) for k in ("KS_PROCESS_LOCK_PATH", "KS_SKIP_AUTO_REPORTS")}
        os.environ["KS_PROCESS_LOCK_PATH"] = os.path.join(self.tmpdir.name, "sc.lock")
        os.environ["KS_SKIP_AUTO_REPORTS"] = "1"
        self.engine = create_engine(
            f"sqlite:///{os.path.join(self.tmpdir.name, 'sc.db')}",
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

    def _run(self, extra_env):
        db = self.SessionLocal()
        try:
            q = SearchQuery(keyword="", source_type="direct",
                            direct_urls="https://flaky.example.org/", status="pending")
            db.add(q)
            db.commit()
            db.refresh(q)
            qid = q.id
        finally:
            db.close()

        state = {"cooldown_reached": False, "calls_before": 0, "calls_after": 0}
        real_env_int = queue_manager._env_int

        def spy_env_int(name, default=None):
            # Looked up exactly once, right before the second-chance retry starts, i.e. after
            # every first-pass attempt is done. Flip the site from "blocked" to "healthy".
            if name == "KS_SECOND_CHANCE_COOLDOWN_SECONDS":
                state["cooldown_reached"] = True
                return 0
            return real_env_int(name, default)

        links = "".join(f'<a href="https://flaky.example.org/2026/11/27/post-{i}">Post {i}</a>' for i in range(1, 6))
        seed_html = f"<html><body>{links}</body></html>"

        def fake_fetch(self_, url, engine="fast", ignore_robots=False, allow_selenium_fallback=True, discovery=False):
            if not state["cooldown_reached"]:
                state["calls_before"] += 1
                raise RuntimeError("HTTP 403 Client Error: Forbidden")
            state["calls_after"] += 1
            if url.rstrip("/") == "https://flaky.example.org":
                return seed_html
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

        env = {"KS_MAX_SITE_RETRIES": "0"}
        env.update(extra_env)
        with patch("backend.database.SessionLocal", self.SessionLocal), \
             patch("backend.queue_manager.SessionLocal", self.SessionLocal), \
             patch("backend.queue_manager._env_int", side_effect=spy_env_int), \
             patch("backend.crawler.Crawler.fetch_page", new=fake_fetch), \
             patch("backend.adapters.registry.get_adapter_for_domain", side_effect=lambda d: _ZeroAdapter()), \
             patch("backend.adapters.dispatch.get_adapter_for_domain", side_effect=lambda d: _ZeroAdapter()), \
             patch("backend.sitemap_discovery.discover_from_sitemap", return_value=[]), \
             patch("backend.sitemap_discovery.discover_from_feeds", return_value=[]), \
             patch("backend.postgres_integration.export_search_to_postgres", return_value=(0, 0, 0)), \
             patch.dict(os.environ, env):
            process_search_query(qid)

        db = self.SessionLocal()
        try:
            site = db.scalars(select(PipelineRunSite).where(PipelineRunSite.domain == "flaky.example.org")).one()
            return site.status, state
        finally:
            db.close()

    def test_transient_403_recovers_in_second_chance_pass(self):
        status, state = self._run({})
        self.assertTrue(state["cooldown_reached"], "second-chance pass never started")
        self.assertGreater(state["calls_before"], 0)
        self.assertGreater(state["calls_after"], 0, "site was not retried after the cool-down")
        self.assertNotEqual(status, "FAILED")

    def test_disabled_pass_leaves_failure_in_place(self):
        status, state = self._run({"KS_SECOND_CHANCE_PASS": "false"})
        self.assertFalse(state["cooldown_reached"])
        self.assertEqual(state["calls_after"], 0)
        self.assertEqual(status, "FAILED")


if __name__ == "__main__":
    unittest.main()
