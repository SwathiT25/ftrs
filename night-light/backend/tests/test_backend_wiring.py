"""Backend wiring: the unchanged application + the hand-off bridge. The UI's status / run-now / toggle / stop endpoints go through the hand-off folder, and the bridge keeps the
application's own state file (night_state / download_history) and the database registration current. No NASA, no NAS: temp folders only."""
import json
import os
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "service"), str(ROOT.parent / "shared")]
from nightlight_shared import handoff as h  # noqa: E402

NIGHT = "2026-12-09"
COUNTS = {"dnb": 76, "geo": 76, "cloud": 76, "img": 76, "mod": 76, "fire": 0}


@pytest.fixture()
def be(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "nas"))
    monkeypatch.delenv("HANDOFF_DIR", raising=False)
    from backend_service import main as m
    mgr = m.auto_pipeline_manager
    monkeypatch.setattr(mgr, "config_path", tmp_path / "auto_pipeline_config.json")      # never touch the real state file
    monkeypatch.setattr(m, "BRIDGE_STATE", tmp_path / "handoff_bridge.json")
    monkeypatch.setattr(m, "PROJECT_ROOT", tmp_path / "proj")
    monkeypatch.setattr(m.auto_pipeline_manager, "get_status", m.merged_status)
    return m, mgr


def test_the_application_scheduler_is_forced_off():
    import backend_service.main  # noqa: F401
    assert os.environ["JPSS_NO_SCHEDULER"] == "1"


def test_run_now_posts_a_request_and_does_not_download(be):
    m, mgr = be
    out = m.run_daily_cycle(NIGHT)
    assert out["queued"] is True and "enabled" in out and "recent_logs" in out           # still a status payload the UI can render
    reqs = h.take_requests("crawler")
    assert [(r["action"], r["params"]) for r in reqs] == [("run", {"night": NIGHT})]
    assert h.take_requests("preprocessing") == []                                          # preprocessing follows the crawler's marker, not the button


def test_run_now_with_a_bad_date_means_yesterday(be):
    m, _ = be
    m.run_daily_cycle("not-a-date")
    assert h.take_requests("crawler")[0]["params"] == {}


def test_toggle_and_stop_reach_both_services_and_still_update_the_app_state(be):
    m, mgr = be
    m.toggle(False)
    m.stop(NIGHT)
    for svc in ("crawler", "preprocessing"):
        acts = [(r["action"], r["params"]) for r in h.take_requests(svc)]
        assert acts == [("toggle", {"enabled": False}), ("stop", {"night": NIGHT})]
    assert json.loads(mgr.config_path.read_text())["enabled"] is False
    assert NIGHT in json.loads(mgr.config_path.read_text())["manual_stops"]


def _svc_cfg(name, cfg):
    h.atomic_write_json(h.handoff_dir() / "state" / name / "auto_pipeline_config.json", cfg)


def test_status_comes_from_the_merged_config_and_the_live_services(be):
    m, mgr = be
    _svc_cfg("crawler", {"enabled": True, "schedule_hour_ist": 6, "last_run_at": "2026-12-10T06:10:00+05:30", "last_status": "WAITING: NASA has no data for night 2026-12-09 yet - retry 07:10 IST",
                         "pending_target_date": NIGHT, "retry_at_ist": "2026-12-10T07:10:00+05:30"})
    h.write_state("crawler", enabled=True, running=True, current_stage="DOWNLOADING_RAW: 2026-12-09")
    h.write_state("preprocessing", enabled=True, running=False, current_stage="IDLE")
    m._sync_config()
    s = m.merged_status()
    assert s["running"] is True and s["current_stage"].startswith("DOWNLOADING_RAW") and s["last_status"].startswith("WAITING: NASA has no data")
    assert s["services"]["crawler"]["alive"] and s["services"]["preprocessing"]["alive"]


def test_missing_or_stale_services_are_reported_not_hidden(be):
    m, _ = be
    s = m.merged_status()
    assert s["running"] is False and not s["services"]["crawler"]["alive"]
    assert any("crawler service has not started" in ln for ln in s["recent_logs"])
    h.write_state("crawler", running=True)
    st = h.read_state("crawler")
    st["heartbeat_at_ist"] = "2020-01-01T00:00:00+05:30"
    h.atomic_write_json(h.state_path("crawler"), st)
    s = m.merged_status()
    assert s["running"] is False and any("not responding" in ln for ln in s["recent_logs"])


def test_merge_takes_each_key_from_the_service_that_owns_it():
    import backend_service.main as m
    cr = {"enabled": False, "last_download_date": NIGHT, "download_history": {NIGHT: "t"}, "last_run_at": "2026-12-10T06:00:00+05:30", "last_status": "PARTIAL: x",
          "night_state": {NIGHT: {"attempts": 2, "last_attempt": "a", "processed_at": "stale"}}, "manual_stops": {"2026-12-01": "t1"}}
    pp = {"last_date_processed": NIGHT, "last_run_at": "2026-12-10T09:00:00+05:30", "last_status": "SUCCESS",
          "night_state": {NIGHT: {"n_dnb": 76, "complete": True, "processed_at": "fresh"}}, "active_run": {"date": NIGHT, "status": "running"}}
    out = m.merge_service_configs({"retention_threshold_days": 90, "pending_target_date": "old"}, cr, pp)
    assert out["enabled"] is False and out["last_download_date"] == NIGHT and out["last_date_processed"] == NIGHT and out["retention_threshold_days"] == 90
    assert out["last_status"] == "SUCCESS" and out["last_run_at"] == "2026-12-10T09:00:00+05:30"          # the newest run wins
    st = out["night_state"][NIGHT]
    assert st["attempts"] == 2 and st["n_dnb"] == 76 and st["processed_at"] == "fresh"                       # crawler attempts + preprocessing results
    assert out["active_run"]["status"] == "running" and "pending_target_date" not in out                      # the original pops it once the night is downloaded
    assert out["manual_stops"] == {"2026-12-01": "t1"}


def test_sync_writes_the_one_config_file_the_ui_reads_and_only_on_change(be):
    m, mgr = be
    _svc_cfg("crawler", {"enabled": True, "last_download_date": NIGHT, "download_history": {NIGHT: "t"}, "night_state": {NIGHT: {"attempts": 1}}})
    _svc_cfg("preprocessing", {"night_state": {NIGHT: {"n_dnb": 76, "n_cld": 70, "complete": True, "cloud_full": True, "processed_at": "p", "processed_n_cld": 70}}})
    m._sync_config()
    cfg = json.loads(mgr.config_path.read_text())
    st = cfg["night_state"][NIGHT]
    assert (st["n_dnb"], st["n_cld"], st["complete"], st["cloud_full"], st["attempts"], st["processed_n_cld"]) == (76, 70, True, True, 1, 70) and cfg["download_history"][NIGHT]
    before = mgr.config_path.read_text()
    m._sync_config()
    assert mgr.config_path.read_text() == before


def test_service_logs_are_mirrored_unchanged_and_history_is_not_imported(be):
    m, mgr = be
    monkeypatch_log = h.handoff_dir() / "state" / "crawler" / "auto_pipeline.log"
    monkeypatch_log.parent.mkdir(parents=True)
    monkeypatch_log.write_text("[old] history\n")
    m._sync_logs()                                                                           # first sight: offset only
    assert not any("history" in ln for ln in mgr.logs)
    with monkeypatch_log.open("a") as f:
        f.write("[2026-12-10 06:00:00 IST] Starting Daily Ingestion Cycle for target date: 2026-12-09\n")
    m._sync_logs()
    assert mgr.logs[-1] == "[2026-12-10 06:00:00 IST] Starting Daily Ingestion Cycle for target date: 2026-12-09"
    assert mgr.log_path.read_text().strip().endswith("2026-12-09")
    n = len(mgr.logs)
    m._sync_logs()
    assert len(mgr.logs) == n


def _stub_store(monkeypatch, index_fn, calls=None):
    monkeypatch.setenv("JPSS_STORE", "fotress")
    fs = types.ModuleType("jpss_live.fotress_store")
    fs.enabled = lambda: True
    idx = types.ModuleType("jpss_live.fotress_store.index")
    idx.index_outputs = index_fn
    fs.index = idx
    monkeypatch.setitem(sys.modules, "jpss_live.fotress_store", fs)
    monkeypatch.setitem(sys.modules, "jpss_live.fotress_store.index", idx)


def test_processed_night_is_registered_once_then_maps_then_checked(be, monkeypatch):
    m, mgr = be
    calls = {"index": 0, "maps": []}

    def index_outputs(outputs):
        calls["index"] += 1
        return {"registered": [NIGHT], "skipped": 0, "errors": []}
    _stub_store(monkeypatch, index_outputs)
    monkeypatch.setattr(m, "run_cmd", lambda cmd, cwd, env, log, **kw: (calls["maps"].append(list(cmd)), 0)[1])
    monkeypatch.setattr(m, "_api_lists", lambda night: True)
    h.write_processed(NIGHT, "ok", "c1", "SUCCESS", COUNTS, True)
    h.write_processed("2026-12-08", "error", "c1", "ERROR: x", COUNTS, False)
    h.write_processed("2026-12-07", "ok", "c1", "SUCCESS", COUNTS, False)                  # nothing was built (skip_heavy): registered, but no map pre-build
    m._register_new_nights()
    m._register_new_nights()
    assert calls["index"] == 1 and len(calls["maps"]) == 1                                  # error nights skipped; second poll finds nothing new
    assert Path(calls["maps"][0][1]).name == "precompute_map_cache.py" and len(calls["maps"][0]) == 2             # the original command: no arguments
    assert any("[VERIFY] " + NIGHT in ln and "UI can show" in ln for ln in mgr.logs) and any("Map cache pre-build finished (exit 0)" in ln for ln in mgr.logs)
    h.write_processed(NIGHT, "ok", "c2", "SUCCESS", COUNTS, True)                          # a new cycle of the same night: registered again
    m._register_new_nights()
    assert calls["index"] == 2 and h.read_state("backend")["last_registered_nights"] == [NIGHT]


def test_database_failure_does_not_mark_the_night_done(be, monkeypatch):
    m, _ = be

    def boom(outputs):
        raise RuntimeError("db locked")
    _stub_store(monkeypatch, boom)
    h.write_processed(NIGHT, "ok", "c1", "SUCCESS", COUNTS, True)
    m._register_new_nights()
    assert not m.BRIDGE_STATE.exists()                                                      # retried on the next poll


def test_routes_still_present_and_wrapped_at_startup(be):
    m, mgr = be
    from fastapi.testclient import TestClient
    m._bridge_stop.set()                                                                    # the bridge thread exits at once
    with TestClient(m.app) as client:
        assert mgr.run_daily_cycle is m.run_daily_cycle and client.get("/health").status_code == 200
        r = client.post("/api/v1/auto-pipeline/run-now", json={"date": NIGHT})
        assert r.status_code == 200 and r.json()["queued"] is True
        assert client.get("/api/v1/auto-pipeline/status").json()["services"]["crawler"]["alive"] is False
    assert [x["params"] for x in h.take_requests("crawler")] == [{"night": NIGHT}]
