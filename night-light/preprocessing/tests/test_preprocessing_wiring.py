"""Preprocessing service wiring. The stages (process, nas_mirror, night_store, rgb, change chain, retention, verify, status texts) are the ORIGINAL cycle text, cut by
scripts/generate_cycles.py; these tests check what this service adds: which night it takes next, the hand-off marker it reads and writes, retry / recovery rules. Child processes are
replaced by a recorder."""
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "service"), str(ROOT.parent / "shared")]
from nightlight_shared import handoff as h  # noqa: E402

NIGHT = (datetime.now(h.IST).date() - timedelta(days=1)).isoformat()
COUNTS = {"dnb": 80, "geo": 80, "cloud": 80, "img": 80, "mod": 80}


def _ready(night=NIGHT, skip_heavy=False, why="no nightly raster yet"):
    return h.write_ready(night, COUNTS, True, skip_heavy=skip_heavy, had_tifs=False, why_proc=why)


@pytest.fixture()
def pre(tmp_path, monkeypatch):
    nas = tmp_path / "nas"
    monkeypatch.setenv("DATA_DIR", str(nas))
    monkeypatch.delenv("HANDOFF_DIR", raising=False)
    monkeypatch.setenv("JPSS_STORE", "fotress")                 # the production settings (deploy compose): without them the original cycle does not process
    monkeypatch.setenv("JPSS_PROCESS_AFTER_DOWNLOAD", "1")
    from jpss_live import auto_pipeline as ap
    from preprocessing_service import cycle, main as m
    for mod in (ap, cycle):
        monkeypatch.setattr(mod, "DATA_DIR", nas)
        monkeypatch.setattr(mod, "PROJECT_ROOT", tmp_path / "proj")
    monkeypatch.setattr(ap, "STAGE_RETRY_DELAYS", (0, 0, 0))                                  # the original waits 5 / 15 / 30 s between retries of a failing step
    monkeypatch.setattr(cycle, "nas_retention_manager", SimpleNamespace(scan_dates=lambda: {"pending_count": 0}))
    mgr = m.PreprocessingManager()
    calls = []

    def run(cmd, cwd, env, tag, log, active_run, on_line=None, **kw):
        calls.append(list(cmd))
        return 0
    mgr._run_subprocess = run
    return m, mgr, calls, tmp_path


def _cycle(mgr, night):
    mgr._run_and_finish(night, (h.read_ready(night) or {}).get("cycle", ""))


def test_state_lives_in_the_handoff_folder_in_the_original_format(pre):
    m, mgr, *_ = pre
    assert mgr.config_path == h.handoff_dir() / "state" / "preprocessing" / "auto_pipeline_config.json"
    assert mgr._load_config()["enabled"] is True


def test_full_cycle_runs_the_original_steps_in_order_and_publishes_processed(pre, monkeypatch):
    m, mgr, calls, _ = pre
    monkeypatch.setattr(mgr, "_verify_night", lambda night, chain: [])
    _ready()
    _cycle(mgr, NIGHT)
    names = [Path(c[1]).name if c[1].endswith(".py") else c[2] for c in calls if len(c) > 2]
    assert names[0] == "process_new_data.py" and calls[0][2:4] == [NIGHT, "--allow-no-cloud"] and "--checkpoint" in calls[0]       # original command line
    assert not any("download" in n for n in names)                                          # the crawler's job
    assert "precompute_map_cache.py" not in names                                           # the backend's job ("maps")
    cfg = mgr._load_config()
    print(*mgr.logs, sep="\n")
    assert cfg["last_status"] == "SUCCESS" and cfg["last_date_processed"] == NIGHT and "active_run" not in cfg
    p = h.read_processed(NIGHT)
    assert p["status"] == "ok" and p["processed"] is True and p["consumed_cycle"] == h.read_ready(NIGHT)["cycle"] and p["last_status"] == "SUCCESS"
    assert cfg["night_state"][NIGHT]["n_dnb"] == 0 or "processed_at" in cfg["night_state"][NIGHT]


def test_verify_problem_gives_the_original_warning_text_and_a_partial_marker(pre, monkeypatch):
    m, mgr, calls, _ = pre
    monkeypatch.setattr(mgr, "_verify_night", lambda night, chain: ["no night raster"])
    _ready()
    _cycle(mgr, NIGHT)
    assert mgr._load_config()["last_status"] == f"WARNING: night {NIGHT} processed, but: no night raster"
    assert h.read_processed(NIGHT)["status"] == "partial"


def test_skip_heavy_night_runs_no_processing_and_says_nothing_to_register(pre, monkeypatch):
    m, mgr, calls, _ = pre
    _ready(skip_heavy=True, why="up to date")
    _cycle(mgr, NIGHT)
    assert not any("process_new_data.py" in " ".join(c) for c in calls)
    p = h.read_processed(NIGHT)
    assert p["status"] == "ok" and p["processed"] is False


def test_failed_step_keeps_the_run_for_the_retry_and_consumes_nothing(pre, monkeypatch):
    m, mgr, calls, _ = pre
    monkeypatch.setattr(mgr, "_run_stage_with_retry", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")), raising=False)
    _ready()
    _cycle(mgr, NIGHT)
    cfg = mgr._load_config()
    assert cfg["last_status"].startswith("ERROR") and cfg["active_run"]["status"] == "error" and cfg["active_run"]["date"] == NIGHT
    assert h.read_processed(NIGHT) is None and mgr.current_stage == "ERROR"


def test_next_cycle_takes_the_oldest_unconsumed_night_once_per_cycle(pre):
    m, mgr, *_ = pre
    d1, d2 = [(datetime.now(h.IST).date() - timedelta(days=n)).isoformat() for n in (2, 1)]
    r2, r1 = _ready(d2), _ready(d1)
    assert mgr.next_cycle(mgr._load_config())["night"] == d1                                # oldest first, like the original
    h.write_processed(d1, "ok", r1["cycle"], "SUCCESS", COUNTS, True)
    assert mgr.next_cycle(mgr._load_config())["night"] == d2
    h.write_processed(d2, "ok", r2["cycle"], "SUCCESS", COUNTS, True)
    assert mgr.next_cycle(mgr._load_config()) is None
    _ready(d1)                                                                              # a new download cycle of d1 (e.g. late cloud masks): processed again
    assert mgr.next_cycle(mgr._load_config())["night"] == d1


def test_manual_stop_blocks_until_a_newer_download_cycle(pre):
    m, mgr, *_ = pre
    _ready()
    mgr._update_config(lambda c: c.setdefault("manual_stops", {}).__setitem__(NIGHT, "2999-01-01T00:00:00+05:30"))
    assert mgr.next_cycle(mgr._load_config()) is None
    mgr._update_config(lambda c: c["manual_stops"].__setitem__(NIGHT, "2000-01-01T00:00:00+05:30"))
    assert mgr.next_cycle(mgr._load_config())["night"] == NIGHT and NIGHT not in mgr._load_config().get("manual_stops", {})


def test_failed_run_waits_for_the_retry_rule_not_the_catch_up(pre):
    m, mgr, *_ = pre
    _ready()
    mgr._update_config(lambda c: c.update(active_run={"date": NIGHT, "status": "error", "failed_at": h.iso_now()}))
    assert mgr.next_cycle(mgr._load_config()) is None


def test_stopped_run_writes_no_marker(pre, monkeypatch):
    m, mgr, calls, _ = pre
    _ready()
    mgr.current_stage = "STOPPED"
    mgr._finish(NIGHT, h.read_ready(NIGHT)["cycle"])
    assert h.read_processed(NIGHT) is None


def test_requests_toggle_stop_and_explicit_reprocess(pre):
    m, mgr, *_ = pre
    _ready(skip_heavy=True, why="up to date")
    h.post_request("toggle", "preprocessing", enabled=False)
    h.post_request("run", "preprocessing", night=NIGHT)
    h.post_request("run", "crawler", night=NIGHT)                                           # not for us
    mgr.handle_requests()
    assert mgr._load_config()["enabled"] is False and mgr._forced == [NIGHT]
    marker = mgr._ready_marker(NIGHT)
    assert marker["skip_heavy"] is False and marker["why_proc"] == "manual re-process request" and mgr._forced == []


def test_startup_recovery_resumes_an_interrupted_run(pre, monkeypatch):
    m, mgr, calls, _ = pre
    monkeypatch.setattr(mgr, "_verify_night", lambda night, chain: [])
    _ready()
    mgr._update_config(lambda c: c.update(active_run={"date": NIGHT, "status": "running", "current_stage": "process", "completed_stages": [], "stage_retries": {}, "chain_status": {},
                                                     "cycle": h.read_ready(NIGHT)["cycle"], "skip_heavy": False, "had_tifs": False, "why_proc": "x"}))
    monkeypatch.setattr(m, "POLL_S", 0.05)
    mgr._start_scheduler()
    for _ in range(100):
        if h.read_processed(NIGHT):
            break
        threading.Event().wait(0.1)
    mgr._shutdown.set()
    assert h.read_processed(NIGHT)["status"] == "ok" and any("[RECOVERY]" in ln for ln in mgr.logs)


def test_state_heartbeat(pre):
    m, mgr, *_ = pre
    mgr.push_state()
    assert h.heartbeat_age_s(h.read_state("preprocessing")) < 5

