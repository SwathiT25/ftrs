import sys
import time
from datetime import timezone

import httpx
import pytest

from ingestion_service.api.app import create_app
from ingestion_service.platform.config import load_settings
from ingestion_service.platform.errors import NotConfigured
from ingestion_service.runner.feed import run_feed
from ingestion_service.runner.ledger import Ledger
from ingestion_service.runner.supervisor import Supervisor
from ingestion_service.workers import nightlight, osm_sync

class Sink:
    def __init__(self): self.units = []
    def send(self, units): self.units += units


class Areas:
    def areas(self): return [{"area_id": "a1", "name": "A", "relation_id": None, "geometry": None, "bbox": [0, 0, 1, 1]}]


class Src:
    def __init__(self, area_fails=False): self.area_fails, self.calls = area_fails, []
    def fetch_changes(self, areas, since, cutoff=None):
        self.calls.append(since)
        e = {"type": "node", "osm_id": 1, "version": 2, "ts": "2026-11-21T00:00:00Z", "editor": "u", "area_ids": ["a1"], "changes": [], "tag_changes": "x"}
        return [e], [{"area_id": "a1", "ok": not self.area_fails, "found": 1, "error": "boom" if self.area_fails else ""}]


def feed(src, ev, st, areas=None):
    return osm_sync.OsmSyncFeed(areas or Areas(), src, events_sink=ev, status_sink=st, attempts=1, base=0, cap=0)


def test_osm_run_delivers_edits_then_closes_the_run_and_is_idempotent():
    led, ev, st = Ledger(":memory:"), Sink(), Sink()
    r = run_feed(feed(Src(), ev, st), led)
    assert r.status == "ok" and r.rows_in == 1 and r.rows_out == 1
    assert [x["stage"] for x in r.stages] == ["fetch_areas", "fetch_changes", "deliver_events", "deliver_status", "health"]
    assert ev.units[0]["key"] == "osm:node:1:v2:a1" and ev.units[0]["payload"]["run_id"] == r.run_id and ev.units[0]["payload"]["quiet"] is False
    assert st.units[0]["key"] == f"osm-status:{r.run_id}" and st.units[0]["payload"]["changes"] == 1
    r2 = run_feed(feed(Src(), ev, st), led)
    assert r2.rows_out == 0 and len(ev.units) == 1                                  # same edit again: no duplicate


def test_a_failing_area_ends_partial_but_the_run_is_still_closed_so_the_other_areas_alert():
    led, ev, st = Ledger(":memory:"), Sink(), Sink()
    r = run_feed(feed(Src(area_fails=True), ev, st), led)
    assert r.status == "partial" and st.units and st.units[0]["payload"]["failures"]


def test_a_backfill_is_quiet_and_reads_from_its_own_window():
    from datetime import datetime
    led, ev, st = Ledger(":memory:"), Sink(), Sink(); src = Src()
    t0 = datetime(2026, 10, 1, tzinfo=timezone.utc)
    r = run_feed(feed(src, ev, st), led, (t0, t0), {"quiet": True})
    assert src.calls == [t0] and ev.units[0]["payload"]["quiet"] is True and st.units[0]["payload"]["quiet"] is True and r.status == "ok"


def test_no_areas_means_nothing_to_do_not_a_failure():
    led, ev, st = Ledger(":memory:"), Sink(), Sink()
    class None_:
        def areas(self): return []
    r = run_feed(feed(Src(), ev, st, None_()), led)
    assert r.status == "idle" and not ev.units                                    # ended, not failed, and NOT a success: see the next test
    assert led.last_success("osm_sync") is None


def test_a_run_with_nothing_to_watch_does_not_shorten_the_next_real_runs_window():
    """A run that watched nothing once counted as a success, so the first run over real areas started from there and skipped everything in between."""
    from datetime import datetime, timezone
    led = Ledger(":memory:")
    class None_:
        def areas(self): return []
    run_feed(feed(Src(), Sink(), Sink(), None_()), led)                            # idle
    ctx = type("C", (), {"window": (None, None)})()
    now = datetime(2026, 11, 23, 6, 0, tzinfo=timezone.utc)
    assert (now - osm_sync.window_start(ctx, led.last_success("osm_sync"), 26, 2, now)).total_seconds() == 26 * 3600     # the full look-back
    ok = led.start_run("osm_sync"); led.finish_run(ok, "ok")                      # once something real was read, the window follows it again
    assert led.last_success("osm_sync") is not None


def test_window_start_prefers_the_explicit_window_then_last_success_minus_overlap_then_lookback():
    from datetime import datetime, timedelta
    now = datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc)
    ctx = lambda w=(None, None): type("C", (), {"window": w})()
    assert osm_sync.window_start(ctx(), None, 26, 2, now) == now - timedelta(hours=26)
    assert osm_sync.window_start(ctx(), "2026-11-22T06:00:00+00:00", 26, 2, now) == datetime(2026, 11, 22, 4, 0, tzinfo=timezone.utc)
    w = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert osm_sync.window_start(ctx((w, now)), "2026-11-22T06:00:00+00:00", 26, 2, now) == w


def test_area_window_start_recovers_failed_area_from_its_own_last_read_and_gives_new_areas_full_lookback():
    from datetime import datetime, timedelta
    now = datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc)
    ctx = type("C", (), {"window": (None, None)})()
    assert osm_sync.area_window_start(ctx, {"area_id": "a", "last_read": "2026-11-24T04:00:00Z"}, "2026-11-25T04:00:00+00:00", 26, 2, now) == datetime(2026, 11, 24, 2, 0, tzinfo=timezone.utc)
    assert osm_sync.area_window_start(ctx, {"area_id": "new", "last_read": None}, "2026-11-25T04:00:00+00:00", 26, 2, now) == now - timedelta(hours=26)


def test_unconfigured_sources_stop_honestly_instead_of_faking_success():
    led = Ledger(":memory:")
    r = run_feed(osm_sync.OsmSyncFeed(osm_sync.NoAreas(), osm_sync.NoSource(), Sink(), Sink()), led)
    assert r.status == "failed" and "NotConfigured" in r.stages[0]["error"]
    class Known:
        def get(self): return {"nights": {}}
    n = run_feed(nightlight.NightLightFeed(nightlight.NightScanner(""), Known(), Sink()), led)
    assert n.status == "failed" and any("NotConfigured" in (st.get("error") or "") for st in n.stages)


def test_supervisor_restarts_a_crashing_feed_and_leaves_the_others_alone():
    clock = [0.0]
    sup = Supervisor(["bad", "good"], backoff_base=1.0, stable_after=100, clock=lambda: clock[0],
                     argv_for=lambda f: [sys.executable, "-c", "import sys; sys.exit(3)" if f == "bad" else "import time; time.sleep(30)"])
    try:
        sup.poll()
        deadline = time.time() + 5
        while sup.children["bad"].proc.poll() is None and time.time() < deadline: time.sleep(0.05)
        clock[0] = 0.5; sup.poll()                                    # crashed: restart is scheduled, not immediate
        assert sup.children["bad"].proc is None and sup.children["bad"].restarts == 1
        clock[0] = 5.0; sup.poll()                                    # backoff elapsed: started again
        assert sup.children["bad"].proc is not None
        assert sup.status()["good"] == {"running": True, "restarts": 0}
    finally:
        sup.stop()


def test_control_api_needs_the_token_and_does_health_pause_run_now_backfill_and_unknown_feed():
    from fastapi.testclient import TestClient
    s = load_settings({"INGEST_LEDGER_PATH": ":memory:", "INGEST_CONTROL_TOKEN": "tok"})
    led = Ledger(":memory:")
    c = TestClient(create_app(s, led))
    H = {"authorization": "Bearer tok"}
    assert c.get("/health/live").json() == {"status": "ok"}
    assert c.get("/health/ready").status_code == 401 and c.post("/feeds/osm_sync/pause").status_code == 401
    assert c.get("/runs", headers={"authorization": "Bearer nope"}).status_code == 401
    h = c.get("/health/ready", headers=H).json()["feeds"]
    assert set(h) == {"osm_sync", "nightlight", "imagery_catalog", "annotations", "sentinel"} and all(not v["configured"] for k, v in h.items() if k != "nightlight")   # no delivery URL: says so (night-light needs none: it has its own database)
    assert c.post("/feeds/osm_sync/pause", headers=H).json() == {"paused": True} and led.is_paused("osm_sync")
    assert c.post("/feeds/osm_sync/resume", headers=H).json() == {"paused": False} and not led.is_paused("osm_sync")
    # an unconfigured feed refuses a trigger with the plain reason (no silent no-op)
    r = c.post("/feeds/imagery_catalog/run-now", headers=H)
    assert r.status_code == 409 and "not configured" in r.json()["detail"] and led.take_run_now("imagery_catalog") is False
    assert c.post("/feeds/osm_sync/backfill?days=3", headers=H).status_code == 409
    assert c.post("/feeds/nope/pause", headers=H).status_code == 404 and c.get("/runs?feed=nope", headers=H).status_code == 404


def test_a_control_api_without_a_configured_token_refuses_everything():
    from fastapi.testclient import TestClient
    c = TestClient(create_app(load_settings({"INGEST_LEDGER_PATH": ":memory:"}), Ledger(":memory:")))
    assert c.post("/feeds/osm_sync/run-now", headers={"authorization": "Bearer "}).status_code == 401
    assert c.post("/feeds/osm_sync/run-now").status_code == 401
