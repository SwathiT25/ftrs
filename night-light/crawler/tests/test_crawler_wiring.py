"""Crawler service wiring. The scheduler and the download cycle are the ORIGINAL code (AutoPipelineManager text, cut by scripts/generate_cycles.py); these tests check the parts this
service adds around it: the hand-off marker, the status texts reaching the config file, requests from the UI, and the processed_* overlay. NASA is replaced by a fake (no network)."""
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "service"), str(ROOT.parent / "shared")]
from nightlight_shared import handoff as h  # noqa: E402

NIGHT = (datetime.now(h.IST).date() - timedelta(days=1)).isoformat()


def _fill(nas, night, n=80, n_cloud=80, nrt=0):
    for kind, cnt in (("dnb", n), ("geo", n), ("cloud", n_cloud), ("img", n), ("mod", n)):
        d = nas / "raw" / kind / "NOAA20" / night
        d.mkdir(parents=True, exist_ok=True)
        for i in range(cnt):
            (d / (f"f{i}.nrt.nc" if kind == "cloud" and i < nrt else f"f{i}.nc")).write_bytes(b"x")


@pytest.fixture()
def crawler(tmp_path, monkeypatch):
    nas = tmp_path / "nas"
    monkeypatch.setenv("DATA_DIR", str(nas))
    monkeypatch.delenv("HANDOFF_DIR", raising=False)
    monkeypatch.delenv("JPSS_STORE", raising=False)
    from jpss_live import auto_pipeline as ap
    from crawler_service import cycle, main as m
    for mod in (ap, cycle):                                       # the cycle module imported these names: patch both
        monkeypatch.setattr(mod, "DATA_DIR", nas)
        monkeypatch.setattr(mod, "PROJECT_ROOT", tmp_path / "proj")
    mgr = m.CrawlerManager()
    return m, mgr, nas, tmp_path


def _fake_download(mgr, nas, night, matched, fill=None):
    calls = []

    def run(cmd, cwd, env, tag, log, active_run, on_line=None, **kw):
        calls.append(list(cmd))
        if fill:
            fill(nas, night)
        if on_line:
            on_line(f"Total Granules Matched: {matched}")
        return 0
    mgr._run_subprocess = run
    return calls


def _run(mgr, night):
    mgr.run_daily_cycle(night, manual=True)
    mgr._worker_thread.join(30)
    assert not mgr.running


def test_state_lives_in_the_handoff_folder_in_the_original_format(crawler):
    m, mgr, nas, _ = crawler
    assert mgr.config_path == h.handoff_dir() / "state" / "crawler" / "auto_pipeline_config.json"
    cfg = mgr._load_config()
    assert cfg["enabled"] is True and cfg["schedule_hour_ist"] == 6                       # CRAWLER_ENABLED default, original schedule hour


def test_download_cycle_ends_with_a_ready_marker_and_the_original_bookkeeping(crawler):
    m, mgr, nas, _ = crawler
    calls = _fake_download(mgr, nas, NIGHT, 160, fill=_fill)
    _run(mgr, NIGHT)
    assert calls and "download.py" in " ".join(calls[0]) and "dnb,cld,img,mod" in calls[0]       # the original command line
    r = h.read_ready(NIGHT)
    assert r["skip_heavy"] is False and r["why_proc"] == "no nightly raster yet" and r["complete"] is True and r["counts"]["dnb"] == 80
    cfg = mgr._load_config()
    assert cfg["last_download_date"] == NIGHT and NIGHT in cfg["download_history"] and "active_run" not in cfg
    assert cfg["night_state"][NIGHT]["attempts"] == 1          # n_* / complete / processed_* are written by the original's _mark_done after processing (preprocessing side)
    assert mgr.current_stage == "IDLE"


def test_nothing_published_on_nasa_is_waiting_with_the_original_text_and_no_marker(crawler):
    m, mgr, nas, _ = crawler
    _fake_download(mgr, nas, NIGHT, 0)
    _run(mgr, NIGHT)
    cfg = mgr._load_config()
    assert cfg["last_status"].startswith(f"WAITING: NASA has no data for night {NIGHT} yet - retry ")
    assert cfg["pending_target_date"] == NIGHT and cfg["retry_at_ist"] and "active_run" not in cfg
    assert h.read_ready(NIGHT) is None and mgr.current_stage == "WAITING_FOR_DATA"


def test_short_young_night_is_partial_and_waits_old_night_goes_on_with_what_exists(crawler):
    m, mgr, nas, _ = crawler
    _fake_download(mgr, nas, NIGHT, 100, fill=lambda n, d: _fill(n, d, n=30, n_cloud=30))     # 30 < MIN_DNB_GRANULES, age 1 day < PARTIAL_GIVE_UP_DAYS
    _run(mgr, NIGHT)
    assert mgr._load_config()["last_status"].startswith(f"PARTIAL: night {NIGHT} has 30 DNB / 30 geolocation / 30 cloud granules - waiting for NASA, retry ")
    assert h.read_ready(NIGHT) is None
    old = (datetime.now(h.IST).date() - timedelta(days=4)).isoformat()                      # >= PARTIAL_GIVE_UP_DAYS: processed with what exists
    _fake_download(mgr, nas, old, 100, fill=lambda n, d: _fill(n, d, n=30, n_cloud=30))
    _run(mgr, old)
    r = h.read_ready(old)
    assert r and r["skip_heavy"] is False and r["complete"] is False


def test_cloud_only_cycle_for_a_processed_night_asks_nasa_for_clouds_only(crawler, tmp_path):
    m, mgr, nas, tp = crawler
    _fill(nas, NIGHT, n=80, n_cloud=10)                                                      # DNB / geo / img / mod in, cloud masks short
    y, mo, _ = NIGHT.split("-")
    tif = tp / "proj" / "outputs" / "nightly" / y / mo / f"vnl_noaa21_{NIGHT.replace('-', '')}_radiance.tif"
    tif.parent.mkdir(parents=True)
    tif.write_bytes(b"tif")
    os.utime(tif, (tif.stat().st_atime, tif.stat().st_mtime + 3600))                         # raster newer than every raw file
    calls = _fake_download(mgr, nas, NIGHT, 0)
    _run(mgr, NIGHT)
    assert "cld" in calls[0] and "dnb,cld,img,mod" not in calls[0]
    assert mgr._load_config()["night_state"][NIGHT]["attempts"] >= 1 and h.read_ready(NIGHT) is None   # matched 0 for clouds: the original ends quietly, next check in an hour


def test_processed_fields_are_overlaid_from_the_preprocessing_state(crawler):
    m, mgr, nas, _ = crawler
    h.atomic_write_json(h.handoff_dir() / "state" / "preprocessing" / "auto_pipeline_config.json",
                        {"night_state": {NIGHT: {"processed_at": "2026-12-10T08:00:00+05:30", "processed_n_cld": 70, "n_dnb": 1}}})
    st = mgr._load_config()["night_state"][NIGHT]
    assert st["processed_at"] == "2026-12-10T08:00:00+05:30" and st["processed_n_cld"] == 70 and "n_dnb" not in st      # only the two fields the original reads


def test_ui_requests_reach_the_original_methods(crawler):
    m, mgr, nas, _ = crawler
    h.post_request("toggle", "crawler", enabled=False)
    h.post_request("stop", "crawler", night=NIGHT)
    h.post_request("toggle", "preprocessing", enabled=True)                                  # not for us
    mgr.handle_requests()
    cfg = mgr._load_config()
    assert cfg["enabled"] is False and NIGHT in cfg["manual_stops"]
    assert h.take_requests("preprocessing")[0]["action"] == "toggle"


def test_run_request_starts_a_manual_cycle_and_failures_are_logged_not_fatal(crawler):
    m, mgr, nas, _ = crawler
    _fake_download(mgr, nas, NIGHT, 160, fill=_fill)
    h.post_request("run", "crawler", night=NIGHT)
    mgr.handle_requests()
    mgr._worker_thread.join(30)
    assert h.read_ready(NIGHT)
    mgr.running = True
    h.post_request("run", "crawler", night=NIGHT)
    mgr.handle_requests()                                                                    # "already running": logged
    assert any("not executed" in ln for ln in mgr.logs)


def test_state_heartbeat_has_logs_for_the_ui(crawler):
    m, mgr, nas, _ = crawler
    mgr.log("hello")
    mgr.push_state()
    st = h.read_state("crawler")
    assert st["enabled"] is True and any("hello" in ln for ln in st["recent_logs"]) and h.heartbeat_age_s(st) < 5
