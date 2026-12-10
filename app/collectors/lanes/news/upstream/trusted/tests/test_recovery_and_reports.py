import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.adapters.registry import get_adapter_info_for_domain
from backend.database import Base, get_db
from backend.services import failure_recovery_service as frs
from backend.services import recovery_reports as rr
from backend.services.execution_config import compute_exponential_backoff, get_execution_config
from backend.url_classifier import (
    get_vpn_requirement_info,
    is_chinese_url,
    is_non_news_url,
    is_vpn_isolated_without_proxy,
)


class RecoveryAndReportsTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_recovery.db")
        self.lock_path = os.path.join(self.tmpdir.name, "test_recovery.lock")
        self.prev_lock = os.environ.get("KS_PROCESS_LOCK_PATH")
        self.prev_skip = os.environ.get("KS_SKIP_AUTO_REPORTS")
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
        if self.prev_lock is None:
            os.environ.pop("KS_PROCESS_LOCK_PATH", None)
        else:
            os.environ["KS_PROCESS_LOCK_PATH"] = self.prev_lock
        if self.prev_skip is None:
            os.environ.pop("KS_SKIP_AUTO_REPORTS", None)
        else:
            os.environ["KS_SKIP_AUTO_REPORTS"] = self.prev_skip
        self.tmpdir.cleanup()

    def test_stage1_execution_config_and_exponential_backoff(self):
        cfg = get_execution_config()
        self.assertEqual(cfg["schedule_interval_hours"], 8)
        self.assertEqual(cfg["overall_window_seconds"], 27900.0)
        self.assertLessEqual(cfg["overall_window_seconds"], 28800)
        self.assertLessEqual(cfg["per_site_timeout_seconds"], 600)
        self.assertGreaterEqual(cfg["connect_timeout_seconds"], 2.0)
        self.assertGreaterEqual(cfg["read_timeout_seconds"], 5.0)
        self.assertLessEqual(cfg["max_site_retries"], 3)
        self.assertEqual(cfg["backoff_strategy"], "exponential")
        self.assertEqual(cfg["checkpoint_interval_seconds"], 600)
        self.assertTrue(cfg["separate_vpn_queue"])

        self.assertEqual(compute_exponential_backoff(1, 5.0), 5.0)
        self.assertEqual(compute_exponential_backoff(2, 5.0), 10.0)
        self.assertEqual(compute_exponential_backoff(3, 5.0), 20.0)
        self.assertEqual(compute_exponential_backoff(5, 5.0, max_seconds=60.0), 60.0)

    def test_stage3_url_classifier_and_adapter_specs_valid(self):
        for junk in (
            "https://risingkashmir.com/reader/logon",
            "https://www.punjabkesari.in/common404.aspx",
            "https://www.qaumiawaz.com/careers",
            "https://www.biiss.org/page/terms-conditions",
            "https://www.unodc.org/unodc/search/{{query}}",
            "https://www.mac.gov.tw/https://www.hr.gov.tw/",
            "https://ndri.org.np/facebook.com",
        ):
            self.assertTrue(is_non_news_url(junk), f"Expected non-news junk filtered: {junk}")

        for real_article in (
            "https://www.wionews.com/india-news/sample-story-12345",
            "https://www.airuniversity.af.edu/CASI/Articles/Article-Display/Article/4630204/test/",
            "https://assamtribune.com/national/sc-order-1623263",
        ):
            self.assertFalse(is_non_news_url(real_article), f"False positive on article URL: {real_article}")

        for non_prc in (
            "https://www.chinafile.com/",
            "https://chinadata.live/",
            "https://orbitalradar.com/",
            "https://spacelaunchschedule.com/",
        ):
            self.assertFalse(is_chinese_url(non_prc), f"False positive PRC routing on {non_prc}")

        repaired_domains = [
            "thedailystar.net",
            "thedailystar.com",
            "myanmar-now.org",
            "assamtribune.com",
            "prothomalo.com",
            "wionews.com",
            "en.thepress.mv",
            "bubushahi.com",
            "orfonline.org",
            "tci-thaijo.org",
            "worldsikhsparliament.com",
            "armyrecognition.com",
            "airuniversity.af.edu",
            "samaa.tv",
            "jiia.or.jp",
            "fisheries.gov.lk",
        ]
        for dom in repaired_domains:
            info = get_adapter_info_for_domain(dom)
            self.assertTrue(info["has_adapter"], f"Missing adapter for {dom}")
            self.assertTrue(info["is_valid"], f"Invalid adapter for {dom}: {info.get('error')}")

    def test_stage4_vpn_isolation_without_proxy(self):
        with patch.dict(os.environ, {"KS_DISABLE_VPN": "true"}):
            for dom in (
                "cmemo.org.cn",
                "chinamil.com.cn",
                "energymin.gov.lk",
                "news.navy.lk",
                "afd.gov.bd",
                "mrtv.gov.mm",
                "thebalochistanpost.net",
            ):
                self.assertTrue(is_vpn_isolated_without_proxy(f"https://{dom}/"), dom)
                self.assertIsNotNone(get_vpn_requirement_info(f"https://{dom}/"))

            # WARP-capable Pakistan dailies use local WARP SOCKS5, not ExpressVPN suppression
            self.assertFalse(is_vpn_isolated_without_proxy("https://www.dawn.com/"))

    def test_generate_all_5_excel_workbooks_isolated_temp_dir(self):
        temp_reports = Path(self.tmpdir.name) / "reports"
        temp_history = temp_reports / "history"
        sample_baseline = [
            {
                "portfolio_name": "Healthy Site One",
                "url": "https://healthyone.example.org/",
                "domain": "healthyone.example.org",
                "in_urls_json": True,
                "config": {"url": "https://healthyone.example.org/", "group": "news", "type": "news"},
                "tracker_latest": {"status": "Success", "http": 200, "err": "OK"},
            },
            {
                "portfolio_name": "Recovered Site Two",
                "url": "https://recoveredtwo.example.org/",
                "domain": "recoveredtwo.example.org",
                "in_urls_json": True,
                "config": {"url": "https://recoveredtwo.example.org/", "group": "news", "type": "news"},
                "tracker_latest": {"status": "Failed", "http": 404, "reason": "404 Not Found", "err": "HTTP 404"},
            },
            {
                "portfolio_name": "CMEMO China VPN",
                "url": "https://www.cmemo.org.cn/CN/1004-132X/home.shtml",
                "domain": "cmemo.org.cn",
                "in_urls_json": True,
                "config": {"url": "https://www.cmemo.org.cn/CN/1004-132X/home.shtml", "group": "journal", "type": "academic_journal"},
                "tracker_latest": {"status": "Failed", "http": "N/A", "reason": "Connection Timeout", "err": "curl 28 timeout"},
            },
        ]
        sample_s3 = [
            {
                "domain": "recoveredtwo.example.org",
                "verified_recoverable": True,
                "substantive_count": 2,
                "discovery_method": "adapter:FeedAdapter",
                "samples": [{"url": "https://recoveredtwo.example.org/news/1", "title": "Verified Story", "content_len": 1450, "substantive": True}],
            }
        ]
        baseline_file = Path(self.tmpdir.name) / "baseline.json"
        probe_file = Path(self.tmpdir.name) / "probe.json"
        s3_file = Path(self.tmpdir.name) / "s3.json"
        baseline_file.write_text(json.dumps(sample_baseline))
        probe_file.write_text("[]")
        s3_file.write_text(json.dumps(sample_s3))

        db = self.SessionLocal()
        try:
            with patch.object(frs, "REPORTS_DIR", temp_reports), \
                 patch.object(frs, "HISTORY_DIR", temp_history), \
                 patch.object(frs, "BASELINE_SNAPSHOT_PATH", baseline_file), \
                 patch.object(frs, "PROBE_SNAPSHOT_PATH", probe_file), \
                 patch.object(frs, "STAGE3_VERIFIED_PATH", s3_file), \
                 patch.object(frs, "STATE_SNAPSHOT_PATH", temp_reports / "recovery_state.json"), \
                 patch.object(rr, "REPORTS_DIR", temp_reports), \
                 patch.object(rr, "HISTORY_DIR", temp_history):
                state = frs.build_recovery_state(db=db, save_snapshot=True)
                self.assertEqual(state["kpis"]["total_monitored"], 3)
                self.assertEqual(state["kpis"]["recovered_count"], 1)
                self.assertEqual(state["kpis"]["vpn_restricted_count"], 1)
                self.assertEqual(state["kpis"]["classification_total"], 2)

                res = rr.generate_all_recovery_reports(state=state, archive_cycle=True)
                self.assertEqual(len(res["reports"]), 5)
                for rep in res["reports"]:
                    p = Path(rep["path"])
                    self.assertTrue(p.exists(), f"Missing generated workbook: {p}")
                    wb = load_workbook(p, data_only=False)
                    self.assertGreaterEqual(len(wb.sheetnames), 1)
                self.assertTrue(Path(res["history_dir"]).exists())
        finally:
            db.close()

    def test_asgi_recovery_summary_and_download_routes(self):
        from backend.main import app, get_current_user

        temp_reports = Path(self.tmpdir.name) / "api_reports"
        temp_history = temp_reports / "history"
        sample_baseline = [
            {
                "portfolio_name": "Test Site",
                "url": "https://testsite.example.org/",
                "domain": "testsite.example.org",
                "in_urls_json": True,
                "config": {"url": "https://testsite.example.org/", "group": "news", "type": "news"},
                "tracker_latest": {"status": "Success", "http": 200, "err": "OK"},
            }
        ]
        bfile = Path(self.tmpdir.name) / "b.json"
        bfile.write_text(json.dumps(sample_baseline))
        pfile = Path(self.tmpdir.name) / "p.json"
        pfile.write_text("[]")
        sfile = Path(self.tmpdir.name) / "s.json"
        sfile.write_text("[]")

        def override_get_db():
            db = self.SessionLocal()
            try:
                yield db
            finally:
                db.close()

        async def _asgi(method: str, path: str):
            scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": method,
                "scheme": "http",
                "path": path,
                "raw_path": path.encode(),
                "query_string": b"",
                "headers": [(b"host", b"testserver")],
                "client": ("127.0.0.1", 50000),
                "server": ("testserver", 80),
            }
            sent = False
            done_evt = asyncio.Event()
            status = 500
            chunks = []

            async def receive():
                nonlocal sent
                if not sent:
                    sent = True
                    return {"type": "http.request", "body": b"", "more_body": False}
                await done_evt.wait()
                return {"type": "http.disconnect"}

            async def send(msg):
                nonlocal status
                if msg["type"] == "http.response.start":
                    status = msg["status"]
                elif msg["type"] == "http.response.body":
                    chunks.append(msg.get("body", b""))
                    if not msg.get("more_body", False):
                        done_evt.set()

            await app(scope, receive, send)
            return status, b"".join(chunks)

        app.dependency_overrides[get_db] = override_get_db
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=1, username="tester")
        try:
            with patch.object(frs, "REPORTS_DIR", temp_reports), \
                 patch.object(frs, "HISTORY_DIR", temp_history), \
                 patch.object(frs, "BASELINE_SNAPSHOT_PATH", bfile), \
                 patch.object(frs, "PROBE_SNAPSHOT_PATH", pfile), \
                 patch.object(frs, "STAGE3_VERIFIED_PATH", sfile), \
                 patch.object(frs, "STATE_SNAPSHOT_PATH", temp_reports / "recovery_state.json"), \
                 patch.object(rr, "REPORTS_DIR", temp_reports), \
                 patch.object(rr, "HISTORY_DIR", temp_history):
                st1, body1 = asyncio.run(_asgi("POST", "/api/ts/recovery/reports/generate"))
                self.assertEqual(st1, 200)
                gen_payload = json.loads(body1.decode("utf-8"))
                self.assertEqual(len(gen_payload["reports"]), 5)

                st2, body2 = asyncio.run(_asgi("GET", "/api/ts/recovery/summary"))
                self.assertEqual(st2, 200)
                sum_payload = json.loads(body2.decode("utf-8"))
                self.assertEqual(sum_payload["kpis"]["total_monitored"], 1)
                self.assertEqual(len(sum_payload["reports"]), 5)

                st3, body3 = asyncio.run(_asgi("GET", "/api/ts/recovery/reports/stage5"))
                self.assertEqual(st3, 200)
                self.assertTrue(body3.startswith(b"PK"))  # Valid XLSX zip magic header
        finally:
            app.dependency_overrides.clear()


if __name__ == "__main__":
    unittest.main()
