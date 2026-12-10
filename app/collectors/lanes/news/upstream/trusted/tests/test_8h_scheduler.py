import asyncio
import json
import os
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from zoneinfo import ZoneInfo

from backend.database import Base, get_db
from backend.date_filter import (
    DEFAULT_INTERVAL_HOURS,
    calculate_next_interval_run,
    generate_interval_slots_for_date,
)
from backend.models import (
    PipelineRun,
    PipelineRunSite,
    SearchQuery,
    SearchSchedule,
    ScheduledExecutionClaim,
)
from backend.queue_manager import (
    _is_vpn_required_seed,
    _max_site_retries,
    _seed_interrupted_cursors_from_prior_run,
    acquire_scraper_process_lock,
    get_job_stop_reason,
    is_job_stopped,
    is_recoverable_failure,
    is_scraper_process_locked,
    release_scraper_process_lock,
)
from backend.scheduler import (
    calculate_next_run,
    ensure_automatic_trusted_sources_schedule,
    process_due_schedule,
)

IST = ZoneInfo("Asia/Kolkata")


class EightHourSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_scheduler.db")
        self.lock_path = os.path.join(self.tmpdir.name, "test_scraper.lock")
        self.prev_lock_env = os.environ.get("KS_PROCESS_LOCK_PATH")
        os.environ["KS_PROCESS_LOCK_PATH"] = self.lock_path

        self.engine = create_engine(
            f"sqlite:///{self.db_path}",
            connect_args={"check_same_thread": False},
        )
        Base.metadata.create_all(bind=self.engine)
        self.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)

    def tearDown(self):
        release_scraper_process_lock()
        self.engine.dispose()
        if self.prev_lock_env is None:
            os.environ.pop("KS_PROCESS_LOCK_PATH", None)
        else:
            os.environ["KS_PROCESS_LOCK_PATH"] = self.prev_lock_env
        self.tmpdir.cleanup()

    def test_dynamic_8h_cycle_asia_kolkata_without_hardcoded_slots(self):
        # 2 PM IST anchor -> 10 PM -> 6 AM next day -> 2 PM next day -> 10 PM next day
        start_ist = datetime(2026, 11, 26, 14, 0, 0, tzinfo=IST)
        cfg = {"interval_hours": 8, "timezone": "Asia/Kolkata"}

        t1 = calculate_next_run("every_8_hours", cfg, start_ist).astimezone(IST)
        t2 = calculate_next_run("every_8_hours", cfg, t1).astimezone(IST)
        t3 = calculate_next_run("every_8_hours", cfg, t2).astimezone(IST)
        t4 = calculate_next_run("every_8_hours", cfg, t3).astimezone(IST)

        self.assertEqual(t1, datetime(2026, 11, 26, 22, 0, 0, tzinfo=IST))
        self.assertEqual(t2, datetime(2026, 11, 27, 6, 0, 0, tzinfo=IST))
        self.assertEqual(t3, datetime(2026, 11, 27, 14, 0, 0, tzinfo=IST))
        self.assertEqual(t4, datetime(2026, 11, 27, 22, 0, 0, tzinfo=IST))

        # Month & year rollover check
        dec31 = datetime(2026, 12, 31, 22, 0, 0, tzinfo=IST)
        jan1 = calculate_next_run("every_8_hours", cfg, dec31).astimezone(IST)
        self.assertEqual(jan1, datetime(2027, 1, 1, 6, 0, 0, tzinfo=IST))

        # Arbitrary non-2PM anchor proves no hardcoded clock times exist
        arbitrary_ist = datetime(2026, 11, 26, 15, 27, 0, tzinfo=IST)
        a1 = calculate_next_run("every_8_hours", cfg, arbitrary_ist).astimezone(IST)
        a2 = calculate_next_run("every_8_hours", cfg, a1).astimezone(IST)
        a3 = calculate_next_run("every_8_hours", cfg, a2).astimezone(IST)
        self.assertEqual(a1, datetime(2026, 11, 26, 23, 27, 0, tzinfo=IST))
        self.assertEqual(a2, datetime(2026, 11, 27, 7, 27, 0, tzinfo=IST))
        self.assertEqual(a3, datetime(2026, 11, 27, 15, 27, 0, tzinfo=IST))

        # Helper consistency & dynamic date slot derivation
        self.assertEqual(DEFAULT_INTERVAL_HOURS, 8)
        self.assertEqual(calculate_next_interval_run(start_ist, 8).astimezone(IST), t1)

        slots_2pm = generate_interval_slots_for_date(start_ist.date(), start_ist.astimezone(timezone.utc), 8)
        self.assertEqual([s["scheduled_ist"].hour for s in slots_2pm], [6, 14, 22])

        slots_arb = generate_interval_slots_for_date(arbitrary_ist.date(), arbitrary_ist.astimezone(timezone.utc), 8)
        self.assertEqual(
            [(s["scheduled_ist"].hour, s["scheduled_ist"].minute) for s in slots_arb],
            [(7, 27), (15, 27), (23, 27)],
        )

    def test_restart_recovery_migrates_legacy_and_preserves_phase(self):
        with self.SessionLocal() as db:
            legacy_primary = SearchSchedule(
                id=155,
                keyword="trusted_sources:automatic",
                frequency="three_daily",
                active=True,
                engine="fast",
                config_json=json.dumps({"source_type": "trusted_sources", "mode": "full_dump"}),
                next_run=datetime(2026, 11, 26, 7, 0, 0, tzinfo=timezone.utc),
            )
            duplicate_auto = SearchSchedule(
                id=156,
                keyword="trusted_sources:automatic",
                frequency="twice_daily",
                active=True,
                engine="fast",
                config_json=json.dumps({"source_type": "trusted_sources", "mode": "full_dump", "source_ids": []}),
                next_run=datetime(2026, 11, 26, 12, 30, 0, tzinfo=timezone.utc),
            )
            db.add(legacy_primary)
            db.add(duplicate_auto)
            db.commit()

            primary = ensure_automatic_trusted_sources_schedule(db)
            db.refresh(duplicate_auto)

            self.assertEqual(primary.id, 155)
            self.assertEqual(primary.frequency, "every_8_hours")
            self.assertTrue(primary.active)
            self.assertFalse(duplicate_auto.active)

            cfg = json.loads(primary.config_json)
            self.assertTrue(cfg["migrated_to_8h"])
            self.assertEqual(cfg["interval_hours"], 8)
            self.assertEqual(cfg["timezone"], "Asia/Kolkata")

            # Now set an explicit future anchor at 2:00 PM IST (08:30 UTC), then simulate
            # server downtime past 2:00 PM and 10:00 PM until 07:10 AM IST next day.
            anchor_2pm_utc = datetime(2026, 11, 26, 14, 0, 0, tzinfo=IST).astimezone(timezone.utc)
            primary.next_run = anchor_2pm_utc
            cfg["anchor_time_utc"] = anchor_2pm_utc.isoformat()
            primary.config_json = json.dumps(cfg)
            db.commit()

            # Simulate process_due_schedule waking up at 07:10 IST next day (>1 full 8h cycle later)
            wake_now_utc = datetime(2026, 11, 27, 7, 10, 0, tzinfo=IST).astimezone(timezone.utc)
            status = process_due_schedule(db, primary, wake_now_utc)
            self.assertEqual(status, "MISSED_OFFLINE_OVERDUE")

            db.refresh(primary)
            next_ist = primary.next_run.replace(tzinfo=timezone.utc).astimezone(IST)
            # Phase must land back on 2:00 PM IST on Nov 27 (NOT 7:10 AM + 8h!)
            self.assertEqual(next_ist, datetime(2026, 11, 27, 14, 0, 0, tzinfo=IST))

            claims = db.scalars(
                select(ScheduledExecutionClaim).where(ScheduledExecutionClaim.schedule_id == 155)
            ).all()
            self.assertGreaterEqual(len(claims), 2)
            self.assertTrue(all(c.status == "MISSED" for c in claims))

            # Another restart must preserve next_run without resetting it
            with patch("backend.scheduler.ensure_automatic_trusted_sources_schedule", wraps=ensure_automatic_trusted_sources_schedule):
                restarted = ensure_automatic_trusted_sources_schedule(db)
                self.assertEqual(
                    restarted.next_run.replace(tzinfo=timezone.utc).astimezone(IST),
                    datetime(2026, 11, 27, 14, 0, 0, tzinfo=IST),
                )

    def test_graceful_boundary_preemption_lock_and_checkpoints(self):
        due_2pm_ist = datetime(2026, 11, 26, 14, 0, 0, tzinfo=IST)
        due_2pm_utc = due_2pm_ist.astimezone(timezone.utc)

        with self.SessionLocal() as db:
            sched = SearchSchedule(
                id=155,
                keyword="trusted_sources:automatic",
                frequency="every_8_hours",
                active=True,
                engine="fast",
                config_json=json.dumps({
                    "source_type": "trusted_sources",
                    "frequency": "every_8_hours",
                    "interval_hours": 8,
                    "timezone": "Asia/Kolkata",
                    "migrated_to_8h": True,
                    "mode": "full_dump",
                    "_preempt_wait_seconds": 5.0,
                }),
                next_run=due_2pm_utc,
            )
            running_q = SearchQuery(
                id=501,
                keyword="test",
                status="processing",
                source_type="direct",
                direct_urls="https://completed.example\nhttps://inprogress.example",
                schedule_id=155,
                adapter_cursor=json.dumps({
                    "completed.example": {"page": 2, "done": True},
                    "inprogress.example": {"page": 4},
                }),
            )
            running_pipeline = PipelineRun(
                run_id="run-12pm-active",
                search_id=501,
                pipeline_name="trusted_sources_12pm",
                trigger="schedule",
                schedule_id=155,
                status="RUNNING",
                started_at=due_2pm_utc - timedelta(hours=2),
            )
            completed_site = PipelineRunSite(
                run_id="run-12pm-active",
                domain="completed.example",
                seed_url="https://completed.example",
                status="SUCCESS",
                urls_matched=12,
            )
            db.add_all([sched, running_q, running_pipeline, completed_site])
            db.commit()

        # Simulate active scraper holding OS lock and watching is_job_aborted(501)
        self.assertTrue(acquire_scraper_process_lock())
        self.assertTrue(is_scraper_process_locked())
        worker_done = threading.Event()

        def simulated_12pm_worker():
            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline:
                if is_job_stopped(501):
                    with self.SessionLocal() as wdb:
                        q_row = wdb.get(SearchQuery, 501)
                        p_row = wdb.scalars(select(PipelineRun).where(PipelineRun.run_id == "run-12pm-active")).first()
                        cur = json.loads(q_row.adapter_cursor)
                        cur["inprogress.example"]["page"] = 5
                        q_row.adapter_cursor = json.dumps(cur)
                        q_row.status = "aborted"
                        p_row.status = "ABORTED"
                        p_row.finished_at = due_2pm_utc + timedelta(seconds=1)
                        p_row.status_message = get_job_stop_reason(501)
                        wdb.commit()
                    release_scraper_process_lock()
                    worker_done.set()
                    return
                time.sleep(0.05)

        t = threading.Thread(target=simulated_12pm_worker, daemon=True)
        t.start()

        with self.SessionLocal() as db:
            sched = db.get(SearchSchedule, 155)
            with patch(
                "backend.services.trusted_sources_config.build_search_query_kwargs_for_schedule",
                return_value=[{
                    "keyword": "",
                    "source_type": "direct",
                    "direct_urls": "https://completed.example\nhttps://inprogress.example",
                    "status": "pending",
                    "schedule_id": 155,
                }],
            ):
                outcome = process_due_schedule(db, sched, due_2pm_utc + timedelta(seconds=2))

        t.join(timeout=5.0)
        self.assertTrue(worker_done.is_set())
        self.assertEqual(outcome, "DISPATCHED")
        self.assertFalse(is_scraper_process_locked())

        with self.SessionLocal() as db:
            sched = db.get(SearchSchedule, 155)
            # Next run must advance to 10:00 PM IST (22:00)
            self.assertEqual(
                sched.next_run.replace(tzinfo=timezone.utc).astimezone(IST),
                datetime(2026, 11, 26, 22, 0, 0, tzinfo=IST),
            )
            cfg = json.loads(sched.config_json)
            self.assertEqual(
                datetime.fromisoformat(cfg["last_scheduled_start_ist"]),
                due_2pm_ist,
            )

            # Old run & its completed site results remain preserved
            old_p = db.scalars(select(PipelineRun).where(PipelineRun.run_id == "run-12pm-active")).first()
            self.assertEqual(old_p.status, "ABORTED")
            self.assertIn("8h boundary", old_p.status_message or "")

            new_q = db.scalars(
                select(SearchQuery).where(SearchQuery.id != 501).order_by(SearchQuery.id.desc())
            ).first()
            self.assertIsNotNone(new_q)
            self.assertEqual(new_q.status, "pending")

            # Check interrupted checkpoint carry-forward drops completed site & retains incomplete cursor
            _seed_interrupted_cursors_from_prior_run(db, new_q)
            db.refresh(new_q)
            carried = json.loads(new_q.adapter_cursor)
            self.assertNotIn("completed.example", carried)
            self.assertEqual(carried["inprogress.example"]["page"], 5)

    def test_retry_logic_and_vpn_separate_queue(self):
        # Transient failures -> retry eligible
        for msg in (
            "HTTP 429 Too Many Requests",
            "HTTP 500 Internal Server Error",
            "503 Service Unavailable",
            "ReadTimeout: timed out",
            "IncompleteRead(0 bytes read)",
            "Unexpected EOF while reading",
            "Exceeded per-site budget",
        ):
            self.assertTrue(is_recoverable_failure("FAILED", msg), f"Expected retryable: {msg}")

        # Permanent failures -> do not retry
        for msg in (
            "HTTP 403 Forbidden",
            "HTTP 404 Not Found",
            "Blocked by Cloudflare challenge",
            "CAPTCHA verification required",
            "Name or service not known",
        ):
            self.assertFalse(is_recoverable_failure("FAILED", msg), f"Expected non-retryable: {msg}")

        self.assertGreaterEqual(_max_site_retries(), 0)

        # Even if KS_DISABLE_VPN=true, WARP & Chinese sources remain separated into VPN queue
        prev_disable = os.environ.get("KS_DISABLE_VPN")
        try:
            os.environ["KS_DISABLE_VPN"] = "true"
            self.assertTrue(_is_vpn_required_seed("https://www.globaltimes.cn/"))
            self.assertTrue(_is_vpn_required_seed("https://www.dawn.com/"))
            self.assertTrue(_is_vpn_required_seed("https://www.brecorder.com/"))
            self.assertFalse(_is_vpn_required_seed("https://www.reuters.com/"))
        finally:
            if prev_disable is None:
                os.environ.pop("KS_DISABLE_VPN", None)
            else:
                os.environ["KS_DISABLE_VPN"] = prev_disable

    def test_dashboard_api_schedule_api_and_static_bundle(self):
        from backend.main import app, get_current_user

        now_ist = datetime(2026, 11, 26, 13, 15, 0, tzinfo=IST)
        next_2pm_utc = datetime(2026, 11, 26, 14, 0, 0, tzinfo=IST).astimezone(timezone.utc)
        run_1204_utc = datetime(2026, 11, 26, 12, 4, 27, tzinfo=IST).astimezone(timezone.utc)

        with self.SessionLocal() as db:
            sched = SearchSchedule(
                id=155,
                keyword="trusted_sources:automatic",
                frequency="every_8_hours",
                active=True,
                engine="fast",
                config_json=json.dumps({
                    "source_type": "trusted_sources",
                    "frequency": "every_8_hours",
                    "interval_hours": 8,
                    "timezone": "Asia/Kolkata",
                    "migrated_to_8h": True,
                    "anchor_time_utc": next_2pm_utc.isoformat(),
                    "mode": "full_dump",
                }),
                next_run=next_2pm_utc,
            )
            q_live = SearchQuery(id=1558, keyword="", status="processing", schedule_id=155)
            r_live = PipelineRun(
                run_id="run-780-live",
                search_id=1558,
                pipeline_name="trusted_sources_auto",
                trigger="schedule",
                schedule_id=155,
                status="RUNNING",
                started_at=run_1204_utc,
                sites_total=252,
                sites_succeeded=18,
            )
            db.add_all([sched, q_live, r_live])
            db.commit()

        def override_get_db():
            db = self.SessionLocal()
            try:
                yield db
            finally:
                db.close()

        async def _asgi_request(method: str, path: str, query_string: str = "", body_obj=None):
            raw_body = json.dumps(body_obj).encode("utf-8") if body_obj is not None else b""
            headers = [(b"host", b"testserver")]
            if body_obj is not None:
                headers.append((b"content-type", b"application/json"))
                headers.append((b"content-length", str(len(raw_body)).encode("ascii")))
            scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": method,
                "scheme": "http",
                "path": path,
                "raw_path": path.encode("utf-8"),
                "query_string": query_string.encode("utf-8"),
                "headers": headers,
                "client": ("127.0.0.1", 50000),
                "server": ("testserver", 80),
            }
            sent_request = False
            disconnect_evt = asyncio.Event()
            resp_status = 500
            resp_chunks = []

            async def receive():
                nonlocal sent_request
                if not sent_request:
                    sent_request = True
                    return {"type": "http.request", "body": raw_body, "more_body": False}
                await disconnect_evt.wait()
                return {"type": "http.disconnect"}

            async def send(message):
                nonlocal resp_status
                if message["type"] == "http.response.start":
                    resp_status = message["status"]
                elif message["type"] == "http.response.body":
                    resp_chunks.append(message.get("body", b""))
                    if not message.get("more_body", False):
                        disconnect_evt.set()

            await app(scope, receive, send)
            return resp_status, b"".join(resp_chunks)

        app.dependency_overrides[get_db] = override_get_db
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=1, username="testadmin")
        try:
            # Verify Daily Monitor returns 8h dynamic metadata & current run fields
            with patch("backend.queue_manager._active_search_ids", {1558}):
                status_code, body_bytes = asyncio.run(
                    _asgi_request("GET", "/api/ts/pipelines/daily-monitor", "target_date=2026-11-26")
                )
            self.assertEqual(status_code, 200)
            data = json.loads(body_bytes.decode("utf-8"))

            s_info = data["schedule_info"]
            self.assertEqual(s_info["frequency"], "every_8_hours")
            self.assertEqual(s_info["interval_hours"], 8)
            self.assertEqual(s_info["timezone"], "Asia/Kolkata")
            self.assertEqual(
                datetime.fromisoformat(s_info["next_run"]).astimezone(IST),
                datetime(2026, 11, 26, 14, 0, 0, tzinfo=IST),
            )

            cur_sum = data["current_run_summary"]
            self.assertEqual(cur_sum["run_status"], "RUNNING")
            self.assertEqual(cur_sum["interval_hours"], 8)
            self.assertIn("PM IST", cur_sum["current_run_start_formatted"])
            self.assertEqual(cur_sum["current_run_end_formatted"], "In Progress")
            self.assertIsNotNone(cur_sum["next_scheduled_run"])

            # Verify dynamic slots are 06:00 AM, 02:00 PM, 10:00 PM IST PLUS preserved 12:04 PM active run
            sched_slots = [r for r in data["interval_runs"] if r["is_scheduled_slot"]]
            self.assertEqual([r["hour"] for r in sched_slots], [6, 14, 22])
            self.assertTrue(any(r["run_id"] == "run-780-live" and r["status"] == "RUNNING" for r in data["interval_runs"]))

            # Verify creating a new dynamic 8-hour schedule via TS API
            c_status, c_bytes = asyncio.run(
                _asgi_request(
                    "POST",
                    "/api/ts/schedules",
                    body_obj={
                        "frequency": "every_8_hours",
                        "interval_hours": 8,
                        "mode": "full_dump",
                        "active": True,
                    },
                )
            )
            self.assertEqual(c_status, 200)
            created = json.loads(c_bytes.decode("utf-8"))
            self.assertEqual(created["frequency"], "every_8_hours")
            self.assertEqual(created["config"]["timezone"], "Asia/Kolkata")

            # Verify compiled React static bundle serves cleanly via ASGI StaticFiles
            r_status, r_bytes = asyncio.run(_asgi_request("GET", "/"))
            self.assertEqual(r_status, 200)
            served_html = r_bytes.decode("utf-8")
            self.assertIn("assets/index-", served_html)
            static_assets = list(Path("/home/pazil/website-scraper/static/assets").iterdir())
            js_assets = [p.name for p in static_assets if p.name.startswith("index-") and p.name.endswith(".js")]
            css_assets = [p.name for p in static_assets if p.name.startswith("index-") and p.name.endswith(".css")]
            self.assertTrue(js_assets and css_assets)
            self.assertTrue(any(name in served_html for name in js_assets))
            self.assertTrue(any(name in served_html for name in css_assets))
        finally:
            app.dependency_overrides.clear()


if __name__ == "__main__":
    unittest.main()
