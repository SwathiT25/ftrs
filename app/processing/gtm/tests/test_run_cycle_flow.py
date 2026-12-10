"""run_cycle.py control flow with the state store, subprocesses and OpenSearch replaced by fakes: watermark, pending-run, retry and halt rules."""
import importlib.util
import json
from argparse import Namespace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("run_cycle_flow", Path(__file__).resolve().parent.parent / "scripts" / "run_cycle.py")
rc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rc)

REAL_REMAP = rc.remap_recent
NOW = datetime.now(timezone.utc)
WM0 = rc.iso(NOW - timedelta(hours=2))


class World:
    """fake state store + fake subprocess results"""
    def __init__(self, tmp_path, monkeypatch, qa="PASS", qa_rc=0, map_rc=0, classify=("run", 7, 120), wm=WM0):
        self.state = {rc.WM_KEY: wm} if wm else {}
        self.calls, self.logs, self.qa, self.qa_rc, self.map_rc, self.classify = [], [], qa, qa_rc, map_rc, classify
        self.tmp = tmp_path
        monkeypatch.setattr(rc, "REPORTS_DIR", tmp_path)
        monkeypatch.setattr(rc, "wm_get", lambda d, s, k: self.state.get(k))
        monkeypatch.setattr(rc, "wm_set", lambda d, s, k, v: self.state.__setitem__(k, str(v)))
        monkeypatch.setattr(rc, "wm_del", lambda d, s, k: self.state.pop(k, None))
        monkeypatch.setattr(rc, "log_start", lambda d, s, cfg: 1)
        monkeypatch.setattr(rc, "log_end", lambda d, s, rid, status, counts, note="": self.logs.append((status, counts, note)))
        monkeypatch.setattr(rc, "opensearch_settings", lambda: {"index": "x"})
        monkeypatch.setattr(rc, "make_client", lambda cfg: object())
        monkeypatch.setattr(rc, "maybe_metrics", lambda a, d, s: "not due")
        monkeypatch.setattr(rc, "remap_recent", lambda a, d, s, c: None)
        self.stage_calls, self.pre, self.resolve_err, self.mapping_err = [], "proceed", None, None
        monkeypatch.setattr(rc, "pre_steps", lambda a, d, s, counts, client, index: self.pre)
        monkeypatch.setattr(rc, "resolve_stage", lambda a, d, s, run_id, counts: (self.stage_calls.append(("resolve", run_id)), self.resolve_err)[1])
        monkeypatch.setattr(rc, "mapping_stage", lambda a, d, s, run_id, upper, counts: (self.stage_calls.append(("mapping", run_id)), self.mapping_err)[1])
        monkeypatch.setattr(rc.recovery, "start", lambda *a, **k: None)
        self.qa_state = None                                           # recovery state of the run (None: QA not yet recorded)
        monkeypatch.setattr(rc.recovery, "current_state", lambda conn, s, run_id: self.qa_state)
        monkeypatch.setattr(rc.db, "connect", lambda dsn, autocommit=False: __import__("contextlib").nullcontext(type("C", (), {"rollback": lambda self: None})()))
        self.rc = rc
        monkeypatch.setattr(rc, "build_population", self.build_population)
        monkeypatch.setattr(rc, "sh", self.sh)

    def build_population(self, dsn, s, client, index, after, upper, days):
        self.calls.append(("population", after, upper))
        return (None, {}) if self.classify is None else (self.tmp / "pop.csv", {"selected": 1})

    def sh(self, args, timeout=None):
        self.calls.append(tuple(args[:3]))
        if args[0] == "scripts/classify_articles.py":
            return 0, 5, f"committed run_id={self.classify[1]} inserted={self.classify[2]}"
        if args[0] == "analysis/stage2_qa.py":
            run = args[2]
            (self.tmp / f"stage2_qa_run{run}.md").write_text(f"# QA\n\n**{self.qa}** -- x\n")
            return self.qa_rc, 3, ""
        if args[0] == "scripts/map_events.py":
            return self.map_rc, 4, "boom" if self.map_rc else ""
        raise AssertionError(args)


def args(**kw):
    d = dict(published_days=3, lag_min=5.0, overlap_min=60.0, metrics_days=43, metrics_every_min=0.0, max_failures=3, schedule_minute=5, init_watermark=None, remap_hours=24.0)
    return Namespace(**{**d, **kw})


def run(world):
    return rc.cycle(args(), "dsn", "tmc")


def test_success_advances_watermark_once_clears_pending_and_marks_metrics_due(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    assert run(w) == "ok"
    assert [c[0] for c in w.calls] == ["population", "scripts/classify_articles.py", "analysis/stage2_qa.py", "scripts/map_events.py"]   # strict order
    assert rc.PENDING_KEY not in w.state and w.state[rc.DUE_KEY] == "1" and w.state[rc.FAIL_KEY] == "0"
    assert w.state[rc.WM_KEY] > WM0                                                                       # advanced to the scan's upper bound
    assert w.logs[-1][0] == "ok" and w.logs[-1][1]["new_articles"] == 120 and w.logs[-1][1]["qa"] == "PASS"


def test_scan_window_overlaps_the_previous_watermark(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    run(w)
    _, after, upper = w.calls[0]
    assert datetime.fromisoformat(after) == datetime.fromisoformat(WM0) - timedelta(minutes=60)
    assert abs(datetime.fromisoformat(upper) - (datetime.now(timezone.utc) - timedelta(minutes=5))) < timedelta(seconds=30)   # now minus the lag


def test_qa_failure_halts_immediately_without_mapping_or_advancing(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, qa="FAIL", qa_rc=1)
    assert run(w) == "halted"
    assert "scripts/map_events.py" not in [c[0] for c in w.calls]
    assert w.state[rc.WM_KEY] == WM0 and rc.HALT_KEY in w.state
    assert json.loads(w.state[rc.PENDING_KEY])["run_id"] == 7                                              # classified rows are tracked, not forgotten
    assert run(w) == "halted" and len(w.calls) == 3                                                       # a halted cycle does nothing at all


def test_stale_pass_report_with_nonzero_exit_is_not_a_pass(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, qa="PASS", qa_rc=1)
    assert run(w) == "halted"
    assert w.state[rc.WM_KEY] == WM0


def test_map_failure_is_retried_next_cycle_by_resuming_the_pending_run(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, map_rc=1)
    assert run(w) == "failed"
    assert w.state[rc.WM_KEY] == WM0 and rc.HALT_KEY not in w.state and w.state[rc.FAIL_KEY] == "1"
    assert json.loads(w.state[rc.PENDING_KEY])["run_id"] == 7
    w.map_rc, w.calls = 0, []
    assert run(w) == "ok"
    assert w.calls[0] == ("analysis/stage2_qa.py", "--run-id", "7")                                        # the pending run is finished FIRST ...
    assert w.calls[1] == ("scripts/map_events.py", "--run-id", "7")
    assert rc.PENDING_KEY not in w.state and w.state[rc.FAIL_KEY] == "0" and w.logs[-1][1]["resumed_run"] == 7


def test_consecutive_transient_failures_halt_at_the_limit(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, map_rc=1)
    assert [run(w) for _ in range(3)] == ["failed", "failed", "halted"]
    assert rc.HALT_KEY in w.state


def test_nothing_new_still_advances_the_watermark_and_records_success(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, classify=None)
    assert run(w) == "idle"
    assert w.state[rc.WM_KEY] > WM0 and rc.OK_KEY in w.state and rc.PENDING_KEY not in w.state
    assert [c[0] for c in w.calls] == ["population"]


def test_idle_when_the_scan_window_is_empty(tmp_path, monkeypatch):
    fresh = rc.iso(datetime.now(timezone.utc))
    w = World(tmp_path, monkeypatch, wm=fresh)
    assert run(w) == "idle" and w.calls == [] and w.state[rc.WM_KEY] == fresh


def test_first_run_initialises_the_watermark(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, wm=None, classify=None)
    assert rc.cycle(args(init_watermark=WM0), "dsn", "tmc") == "idle"
    assert w.calls[0][1] == rc.iso(datetime.fromisoformat(WM0) - timedelta(minutes=60))


def test_classify_failure_leaves_watermark_and_no_pending_record(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    monkeypatch.setattr(rc, "sh", lambda a, timeout=None: (1, 2, "Traceback ... error"))
    assert run(w) == "failed"
    assert w.state[rc.WM_KEY] == WM0 and rc.PENDING_KEY not in w.state


@pytest.mark.parametrize("minute,now,expect", [
    (5, datetime(2026, 10, 10, 14, 3, 30, tzinfo=timezone.utc), datetime(2026, 10, 10, 14, 5, tzinfo=timezone.utc)),
    (5, datetime(2026, 10, 10, 14, 5, 0, tzinfo=timezone.utc), datetime(2026, 10, 10, 15, 5, tzinfo=timezone.utc)),   # strictly after
    (5, datetime(2026, 10, 10, 23, 59, tzinfo=timezone.utc), datetime(2026, 10, 11, 0, 5, tzinfo=timezone.utc)),
])
def test_next_run_time(minute, now, expect):
    assert rc.next_run_time(minute, now) == expect


def test_remap_adds_late_links_and_flags_metrics_due(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    monkeypatch.setattr(rc.db, "fetch", lambda dsn, sql, p=None: [{"run_id": 5}, {"run_id": 7}])
    real_sh = w.sh
    def sh(args, timeout=None):
        if args[0] == "scripts/map_events.py" and args[1:] == ["--run-id", "5", "--run-id", "7"]:
            return 0, 2, '{"inserted": {"article_event_map": 42, "article_gkg_map": 3}}'
        return real_sh(args, timeout)
    monkeypatch.setattr(rc, "sh", sh)
    counts = {}
    REAL_REMAP(args(), "dsn", "tmc", counts)
    assert counts["remap"] == dict(runs=2, seconds=2, exit=0, new_event_links=42) and w.state[rc.DUE_KEY] == "1"


def test_remap_failure_is_not_fatal_and_zero_new_links_does_not_trigger_a_rebuild(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    monkeypatch.setattr(rc.db, "fetch", lambda dsn, sql, p=None: [{"run_id": 5}])
    monkeypatch.setattr(rc, "sh", lambda a, timeout=None: (1, 1, "boom"))
    counts = {}
    REAL_REMAP(args(), "dsn", "tmc", counts)
    assert counts["remap"]["exit"] == 1 and rc.DUE_KEY not in w.state
    monkeypatch.setattr(rc, "sh", lambda a, timeout=None: (0, 1, '"article_event_map": 0'))
    REAL_REMAP(args(), "dsn", "tmc", counts)
    assert rc.DUE_KEY not in w.state
    counts2 = {}
    REAL_REMAP(args(remap_hours=0), "dsn", "tmc", counts2)
    assert counts2 == {}


def test_a_crash_in_remap_or_metrics_after_success_does_not_fail_the_cycle(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    monkeypatch.setattr(rc, "remap_recent", lambda a, d, s, c: (_ for _ in ()).throw(RuntimeError("sql broke")))
    monkeypatch.setattr(rc, "maybe_metrics", lambda a, d, s: (_ for _ in ()).throw(RuntimeError("build broke")))
    assert run(w) == "ok"                                                                                # data is processed: not a failed cycle
    assert w.state[rc.FAIL_KEY] == "0" and rc.HALT_KEY not in w.state and w.state[rc.WM_KEY] > WM0
    counts = w.logs[-1][1]
    assert "sql broke" in counts["remap"]["error"] and "build broke" in counts["metrics"]


# ------------------------------------------------------------------------------------------------ v5 flow: deferral, plane halt, resolution, gating
def test_a_rewrite_wave_defers_the_cycle_without_failure_halt_or_watermark_change(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.pre = "deferred"
    assert run(w) == "deferred"
    assert w.calls == [] and w.state[rc.WM_KEY] == WM0 and rc.HALT_KEY not in w.state and rc.FAIL_KEY not in w.state
    assert w.logs[-1][0] == "ok" and w.logs[-1][2] == "deferred"


def test_plane_gate_failure_halts_with_kind_plane_and_scans_nothing(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.pre = ("plane parity gate failed for scraped_articles_trusted: conflict rate 2.0% > 0.10%", True)
    assert run(w) == "halted" and w.calls == []
    assert json.loads(w.state[rc.HALT_KEY])["kind"] == "plane"


def test_resolution_and_mapping_stages_run_in_order_and_the_watermark_moves_only_after_both(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    assert run(w) == "ok"
    assert [c[0] for c in w.calls] == ["population", "scripts/classify_articles.py", "analysis/stage2_qa.py", "scripts/map_events.py"]
    assert w.stage_calls == [("resolve", 7), ("mapping", 7)]


def test_an_unresolved_content_version_blocks_mapping_and_the_watermark_and_is_retried(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.resolve_err = ("recovery gate CONTENT_VERSIONS_RESOLVED failed for classify run 7: 61 unresolved", False)
    assert run(w) == "failed"
    assert [c[0] for c in w.calls] == ["population", "scripts/classify_articles.py", "analysis/stage2_qa.py"]      # map never ran
    assert w.state[rc.WM_KEY] == WM0 and rc.PENDING_KEY in w.state and rc.HALT_KEY not in w.state
    w.resolve_err = None
    assert run(w) == "ok" and rc.PENDING_KEY not in w.state                              # the pending run is finished first


def test_a_mapping_validation_failure_also_keeps_the_watermark_and_the_pending_run(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.mapping_err = ("recovery gate MAPPING_VALIDATED failed for classify run 7: parity", False)
    assert run(w) == "failed" and w.state[rc.WM_KEY] == WM0 and rc.PENDING_KEY in w.state


def test_a_qa_failure_halt_is_recorded_as_kind_qa_with_the_run_id(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, qa="FAIL", qa_rc=1)
    assert run(w) == "halted"
    h = json.loads(w.state[rc.HALT_KEY])
    assert h["kind"] == "qa" and h["run_id"] == 7 and "QA failed" in h["reason"]


def test_clear_halt_is_refused_for_a_qa_halt_until_the_recovery_gates_hold(tmp_path, monkeypatch, capsys):
    w = World(tmp_path, monkeypatch)
    w.state[rc.HALT_KEY] = json.dumps(dict(kind="qa", run_id=1499, reason="stage-2 QA failed for classify run 1499"))
    monkeypatch.setattr(rc, "resolve_dsn", lambda: "dsn")
    monkeypatch.setattr(rc, "schema_name", lambda: "tmc")
    monkeypatch.setattr(rc.db, "connect", lambda dsn: __import__("contextlib").nullcontext(object()))
    monkeypatch.setattr(rc.recovery, "can_clear_halt", lambda conn, s, halt, regression_runs=(): (False, ["run 1499 is at HALTED; needs MAPPING_VALIDATED or later"]))
    monkeypatch.setattr("sys.argv", ["run_cycle.py", "--clear-halt"])
    assert rc.main() == 3
    assert rc.HALT_KEY in w.state and "REFUSED" in capsys.readouterr().out
    monkeypatch.setattr(rc.recovery, "can_clear_halt", lambda conn, s, halt, regression_runs=(): (True, []))
    assert rc.main() == 0 and rc.HALT_KEY not in w.state


def test_metrics_build_retries_once_without_parallel_workers_when_the_database_host_runs_out_of_shared_memory(monkeypatch):
    """production: 'DiskFull: could not resize shared memory segment ... No space left on device' came from the DB host's /dev/shm used by parallel
    workers. The cycle retries ONCE with parallel workers disabled for every connection of the build (PGOPTIONS), with a fresh build id."""
    import os
    from types import SimpleNamespace
    seen = []

    def fake_sh(args, timeout=None):
        seen.append((args[args.index("--build-id") + 1], os.environ.get("PGOPTIONS")))
        if len(seen) == 1:
            return 1, 3, "psycopg.errors.DiskFull: could not resize shared memory segment \"/PostgreSQL.1\" to 16777216 bytes: No space left on device"
        return 0, 5, "ok"

    monkeypatch.delenv("PGOPTIONS", raising=False)
    monkeypatch.setattr(rc, "sh", fake_sh)
    monkeypatch.setattr(rc, "wm_get", lambda dsn, s, k: "1")
    monkeypatch.setattr(rc, "wm_del", lambda *a, **k: None)
    monkeypatch.setattr(rc, "complete_ready", lambda *a, **k: None)
    monkeypatch.setattr(rc.db, "fetch_one", lambda *a, **k: {"t": None})
    out = rc.maybe_metrics(SimpleNamespace(metrics_every_min=0.0, metrics_days=43), "dsn", "tmc")
    assert out.startswith("built in") and len(seen) == 2
    assert seen[0][1] is None and "max_parallel_workers_per_gather=0" in seen[1][1] and seen[1][0].endswith("-noparallel")
    assert "PGOPTIONS" not in os.environ                                       # restored for the rest of the process


def test_a_different_metrics_failure_is_not_retried(monkeypatch):
    from types import SimpleNamespace
    calls = []
    monkeypatch.setattr(rc, "sh", lambda args, timeout=None: (calls.append(1) or (1, 2, "some other error")))
    monkeypatch.setattr(rc, "wm_get", lambda dsn, s, k: "1")
    monkeypatch.setattr(rc.db, "fetch_one", lambda *a, **k: {"t": None})
    out = rc.maybe_metrics(SimpleNamespace(metrics_every_min=0.0, metrics_days=43), "dsn", "tmc")
    assert out.startswith("FAILED exit 1") and len(calls) == 1


def test_resume_skips_qa_when_run_already_qa_validated(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.qa_state = "QA_VALIDATED"
    (tmp_path / "stage2_qa_run7.md").write_text("# QA\n\n**PASS** -- x\n")
    counts = {}
    assert rc.finish_run(args(), "dsn", "tmc", 7, "2026-10-27T01:00:00+00:00", counts) is None
    assert counts["qa_skipped"] == "already QA_VALIDATED"
    assert not any(c[0] == "analysis/stage2_qa.py" for c in w.calls)


def test_qa_is_not_skipped_for_halted_or_unrecorded_runs(tmp_path, monkeypatch):
    for state in (None, "HALTED"):
        w = World(tmp_path, monkeypatch)
        w.qa_state = state
        (tmp_path / "stage2_qa_run7.md").write_text("# QA\n\n**PASS** -- x\n")
        assert rc.finish_run(args(), "dsn", "tmc", 7, "2026-10-27T01:00:00+00:00", {}) is None
        assert any(c[0] == "analysis/stage2_qa.py" for c in w.calls)
