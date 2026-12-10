"""Supervisor scheduling, production guard, housekeeping and the CLI surface (no database writes)."""

import gzip
import json
import os
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from gtm import cli, guard, housekeeping, supervisor


# ------------------------------------------------------------------------------------------------------------------ schedule
def test_acquire_is_due_every_15_minutes_at_3_18_33_48():
    now = datetime(2026, 11, 6, 17, 4, 10)
    seen = []
    for _ in range(5):
        now = supervisor.next_due("acquire", now)
        seen.append(now.strftime("%H:%M"))
    assert seen == ["17:18", "17:33", "17:48", "18:03", "18:18"]


def test_cycle_is_hourly_at_the_configured_minute_and_rolls_over_midnight():
    assert supervisor.next_due("cycle", datetime(2026, 11, 6, 17, 6)).strftime("%H:%M") == "18:05"
    assert supervisor.next_due("cycle", datetime(2026, 11, 6, 17, 5, 0)).strftime("%H:%M") == "18:05"        # strictly after now
    assert supervisor.next_due("cycle", datetime(2026, 11, 6, 23, 40)) == datetime(2026, 11, 7, 0, 5)


def test_weekly_policy_evaluation_is_sunday_0230_and_housekeeping_daily_0315():
    fri = datetime(2026, 11, 6, 17, 0)
    assert supervisor.next_due("policy_eval", fri) == datetime(2026, 11, 8, 2, 30) and datetime(2026, 11, 8).weekday() == 6
    assert supervisor.next_due("policy_eval", datetime(2026, 11, 8, 2, 30)) == datetime(2026, 11, 15, 2, 30)
    assert supervisor.next_due("housekeeping", fri) == datetime(2026, 11, 7, 3, 15)
    assert supervisor.next_due("housekeeping", datetime(2026, 11, 7, 1, 0)) == datetime(2026, 11, 7, 3, 15)


def test_the_cycle_command_matches_the_live_scheduler_invocation():
    cmd = supervisor.JOBS["cycle"]["cmd"]
    assert cmd[:2] == ["/usr/bin/flock", "-n"] and "/tmp/tmc_cycle.lock" in cmd and cmd[-2:] == ["scripts/run_cycle.py", "--once"]
    assert supervisor.JOBS["policy_eval"]["cmd"][-1] == "scripts/weekly_policy_evaluation.sh"


def test_run_job_records_results_and_a_failing_job_never_kills_the_scheduler(monkeypatch):
    rcs = iter([0, 7, 99, RuntimeError("cannot start")])

    def runner(name):
        v = next(rcs)
        if isinstance(v, Exception):
            raise v
        return v
    s = supervisor.Supervisor(jobs=["acquire"], runner=runner)
    results = []
    for _ in range(4):
        s.run_job("acquire")
        results.append((s.state["acquire"]["last_result"], s.state["acquire"]["failures"]))
    assert results == [("ok", 0), ("failed", 1), ("locked", 0), ("failed", 1)]
    assert s.state["acquire"]["runs"] == 4 and not s.state["acquire"]["running"]


def test_a_job_that_is_still_running_is_not_started_twice():
    s = supervisor.Supervisor(jobs=["acquire"], runner=lambda n: 0)
    s.state["acquire"]["running"] = True
    s.run_job("acquire")
    assert s.state["acquire"]["runs"] == 0


def test_heartbeat_file_is_written_atomically(tmp_path, monkeypatch):
    monkeypatch.setattr(supervisor, "STATE", tmp_path / "supervisor.json")
    s = supervisor.Supervisor(jobs=["acquire", "cycle"], runner=lambda n: 0)
    s.write_state()
    d = json.loads((tmp_path / "supervisor.json").read_text())
    assert d["pid"] == os.getpid() and set(d["jobs"]) == {"acquire", "cycle"} and abs(d["heartbeat_epoch"] - time.time()) < 5
    assert not list(tmp_path.glob("*.tmp"))


def test_pid_alive_requires_the_process_to_be_ours():
    assert not supervisor.pid_alive(os.getpid(), marker="definitely-not-in-this-cmdline")
    assert supervisor.pid_alive(os.getpid(), marker="python") or supervisor.pid_alive(os.getpid(), marker="pytest")
    assert not supervisor.pid_alive(999999999) and not supervisor.pid_alive("x")


def test_status_reports_not_running_without_a_pid_file(tmp_path, monkeypatch):
    monkeypatch.setattr(supervisor, "PID", tmp_path / "p")
    monkeypatch.setattr(supervisor, "STATE", tmp_path / "s")
    assert supervisor.status() == dict(running=False, pid=None, heartbeat_age_s=None, jobs={}, disabled=[])


# ------------------------------------------------------------------------------------------------------------------ guard
def test_the_guard_blocks_production_writes_unless_enabled(monkeypatch):
    monkeypatch.setattr(guard, "production_enabled", lambda: False)
    with pytest.raises(PermissionError, match="refusing to write to production"):
        guard.require("x", tmc_schema="tmc", raw_schema="tmc_stage_rawab")
    with pytest.raises(PermissionError):
        guard.require("x", tmc_schema="tmc_stage_a", raw_schema="raw")
    assert "tmc_stage_a" in guard.require("x", tmc_schema="tmc_stage_a", raw_schema="tmc_stage_rawa")           # staging never needs the flag
    monkeypatch.setattr(guard, "production_enabled", lambda: True)
    assert guard.require("x", tmc_schema="tmc", raw_schema="raw")


def test_cli_refuses_to_write_production_and_returns_4(monkeypatch, capsys):
    monkeypatch.setattr(guard, "production_enabled", lambda: False)
    monkeypatch.setattr(guard, "targets_production", lambda *a, **k: True)
    assert cli.main(["supervisor", "start"]) == 4
    assert "REFUSED" in capsys.readouterr().err


# ------------------------------------------------------------------------------------------------------------------ housekeeping
def _age(p, days):
    t = time.time() - days * 86400
    os.utime(p, (t, t))


def test_prune_removes_only_old_files_matching_the_generated_patterns(tmp_path):
    rep, pop, data = tmp_path / "reports", tmp_path / "populations", tmp_path / "data" / "gkg"
    for d in (rep, pop, data, rep / "evidence", rep / "build"):
        d.mkdir(parents=True, exist_ok=True)
    keep_old = [rep / "cycle_status.json", rep / "PARITY.md", rep / "evidence" / "x.json", rep / "build" / "S0.md", pop / "notes.txt"]
    gone = [rep / "map_101_106.md", rep / "map_101_106.json", rep / "stage2_qa_run7.json", rep / "stage2_run_7.json", rep / "metrics_build_9.md",
            rep / "stage2_qa_run7_content_changed.csv", pop / "CYCLE_20261001T000000.json", pop / "PUBLISHED_2026-10-01T0_2026-10-02T0.csv"]
    fresh = [rep / "map_202.md", pop / "CYCLE_20261105T000000.json"]
    for p in keep_old + gone + fresh:
        p.write_text("x")
    for p in keep_old + gone:
        _age(p, 100)
    part, newcsv = data / "20261106120000.gkg.csv.part", data / "20261106163000.gkg.csv"
    part.write_text("x")
    newcsv.write_text("x")
    _age(part, 1)
    r = housekeeping.prune(reports_dir=rep, populations_dir=pop, data_dir=tmp_path / "data")
    assert all(not p.exists() for p in gone) and all(p.exists() for p in keep_old + fresh) and not part.exists() and newcsv.exists()
    assert r["reports"] == 6 and r["populations"] == 2 and r["partial_downloads"] == 1


def test_prune_dry_run_deletes_nothing(tmp_path):
    rep = tmp_path / "reports"
    rep.mkdir()
    p = rep / "map_1.md"
    p.write_text("x")
    _age(p, 100)
    r = housekeeping.prune(reports_dir=rep, populations_dir=tmp_path / "x", data_dir=tmp_path / "y", dry_run=True)
    assert p.exists() and r["reports"] == 1


def test_rotate_logs_is_copytruncate_and_keeps_a_bounded_number_of_generations(tmp_path, monkeypatch):
    monkeypatch.setattr(housekeeping, "LOG_MAX_BYTES", 100)
    monkeypatch.setattr(housekeeping, "LOG_KEEP", 2)
    log = tmp_path / "cycle.log"
    for i in range(4):
        with open(log, "ab") as fh:                       # the writer keeps its handle between rotations in real life; reopen is fine for the test
            fh.write((f"gen{i}\n" * 40).encode())
        assert housekeeping.rotate_logs(tmp_path) == ["cycle.log"]
        assert log.stat().st_size == 0
    assert sorted(x.name for x in tmp_path.glob("*.gz")) == ["cycle.log.1.gz", "cycle.log.2.gz"]
    assert gzip.open(tmp_path / "cycle.log.1.gz").read().startswith(b"gen3")
    small = tmp_path / "small.log"
    small.write_text("tiny")
    assert housekeeping.rotate_logs(tmp_path) == []


def test_rotation_keeps_an_open_writer_working(tmp_path, monkeypatch):
    monkeypatch.setattr(housekeeping, "LOG_MAX_BYTES", 10)
    log = tmp_path / "a.log"
    fh = open(log, "ab")                                  # like `nohup cmd >> a.log`
    fh.write(b"x" * 50)
    fh.flush()
    housekeeping.rotate_logs(tmp_path)
    fh.write(b"after\n")
    fh.flush()
    fh.close()
    assert log.read_bytes().endswith(b"after\n") and (tmp_path / "a.log.1.gz").exists()


# ------------------------------------------------------------------------------------------------------------------ locks and staging isolation
def test_advisory_lock_keys_are_unchanged_for_production_and_distinct_for_staging():
    from config.settings import advisory_lock
    assert [advisory_lock(n, "tmc") for n in (1, 2, 3)] == [(7411, 1), (7411, 2), (7411, 3)]            # the historical keys, byte for byte
    a, b = advisory_lock(2, "tmc_stage_a"), advisory_lock(2, "tmc_stage_b")
    assert a != b and a != (7411, 2) and a == advisory_lock(2, "tmc_stage_a") and a[1] == 2
    assert 7411 not in (a[0], b[0])


def test_the_pipelines_lock_numbers_do_not_collide():
    from gtm.acquire import config as acq
    numbers = {"metrics_build": 1, "cycle": 2, "publication": 3, "ingest": acq.LOCK_INGEST_N, "masterlist": acq.LOCK_MASTERLIST_N}
    assert len(set(numbers.values())) == len(numbers), numbers


def test_no_module_takes_an_advisory_lock_with_a_literal_key():
    """every pg_try_advisory_lock call must go through config.settings.advisory_lock, or a staging run would collide with production"""
    import re
    root = Path(__file__).resolve().parent.parent
    bad = []
    for p in list(root.glob("scripts/*.py")) + list(root.glob("tmc/**/*.py")) + list(root.glob("gtm/**/*.py")) + list(root.glob("analysis/*.py")):
        for i, line in enumerate(p.read_text().splitlines(), 1):
            if "pg_try_advisory_lock" in line and "advisory_lock(" not in line.replace("pg_try_advisory_lock", "") and "%s" in line and "LOCK" in line:
                bad.append(f"{p.relative_to(root)}:{i}")
            if re.search(r"pg_(try_)?advisory_lock\(\s*\d+\s*,\s*\d+\s*\)", line):
                bad.append(f"{p.relative_to(root)}:{i}")
    assert not bad, bad


def test_staging_cycle_lock_file_is_separate_and_policy_eval_is_never_scheduled_in_staging(monkeypatch):
    assert guard.cycle_lock_file("tmc") == "/tmp/tmc_cycle.lock"
    assert guard.cycle_lock_file("tmc_stage_x") == "/tmp/tmc_cycle_tmc_stage_x.lock"
    monkeypatch.setattr(supervisor, "schema_name", lambda: "tmc_stage_x")
    assert "policy_eval" not in supervisor.Supervisor().jobs
    monkeypatch.setattr(supervisor, "schema_name", lambda: "tmc")
    assert "policy_eval" in supervisor.Supervisor().jobs


def test_clean_artifacts_removes_staging_leftovers_and_nothing_else(tmp_path, monkeypatch):
    from gtm import rehearsal
    monkeypatch.setattr(guard, "production_enabled", lambda: False)
    rep, pop = tmp_path / "reports", tmp_path / "populations"
    for d in (rep, pop, rep / "build"):
        d.mkdir(parents=True, exist_ok=True)
    gone = [rep / "cycle_status.json", rep / "stage2_run_2.json", rep / "stage2_qa_run2.md", rep / "map_3.json", rep / "metrics_build_2.md", pop / "CYCLE_20261106T000000.json"]
    kept = [rep / "build" / "S0_report.md", rep / "evidence_note.md", pop / "notes.txt"]
    for p in gone + kept:
        p.write_text("x")
    assert rehearsal.clean_artifacts(rep, pop) == len(gone)
    assert not any(p.exists() for p in gone) and all(p.exists() for p in kept)
    monkeypatch.setattr(guard, "production_enabled", lambda: True)
    with pytest.raises(PermissionError):
        rehearsal.clean_artifacts(rep, pop)


def test_rehearsal_refuses_anything_that_is_not_a_staging_schema():
    from gtm import rehearsal
    with pytest.raises(ValueError):
        rehearsal._guard("tmc")
    with pytest.raises(ValueError):
        rehearsal._guard("raw")
    with pytest.raises(ValueError):
        rehearsal._guard("public")
    assert rehearsal.names("x1") == ("tmc_stage_x1", "tmc_stage_rawx1")


# ------------------------------------------------------------------------------------------------------------------ switching jobs off
def test_disabled_jobs_are_not_scheduled_and_a_typo_is_an_error(monkeypatch):
    monkeypatch.setattr(supervisor, "schema_name", lambda: "tmc")
    monkeypatch.setattr(supervisor, "get", lambda name, default=None: os.environ.get(name, default))      # ignore the real .env (GTM_DISABLE_JOBS is set there)
    monkeypatch.setenv("GTM_DISABLE_JOBS", "acquire")
    assert supervisor.Supervisor().jobs == ["cycle", "policy_eval", "housekeeping"]
    monkeypatch.setenv("GTM_DISABLE_JOBS", "acquire, housekeeping")
    assert supervisor.Supervisor().jobs == ["cycle", "policy_eval"]
    monkeypatch.setenv("GTM_DISABLE_JOBS", "aquire")
    with pytest.raises(ValueError, match="unknown job"):
        supervisor.Supervisor()
    monkeypatch.delenv("GTM_DISABLE_JOBS")
    assert "acquire" in supervisor.Supervisor().jobs


def test_a_manual_production_acquire_is_refused_while_acquire_is_disabled(monkeypatch, capsys):
    monkeypatch.setattr(guard, "production_enabled", lambda: True)
    monkeypatch.setattr(supervisor, "get", lambda name, default=None: os.environ.get(name, default))
    monkeypatch.setenv("GTM_DISABLE_JOBS", "acquire")
    assert cli.main(["acquire"]) == 4
    assert "GTM_DISABLE_JOBS" in capsys.readouterr().err


def test_health_does_not_flag_a_deliberately_disabled_acquire(monkeypatch):
    from gtm import health
    monkeypatch.setenv("GTM_DISABLE_JOBS", "acquire")
    monkeypatch.setattr(health, "active", lambda: True)
    monkeypatch.setattr(supervisor, "status", lambda: dict(running=True, pid="1", heartbeat_age_s=5.0, jobs={}, disabled=["acquire"]))
    rows = lambda sql, p=None: [dict(ftype=f, ts="20261106120000") for f in ("export", "mentions", "gkg")] if "gdelt_processed_files" in sql else []
    out = {c["name"]: c for c in health.checks(rows, "tmc", now=datetime(2026, 11, 6, 12, 30, tzinfo=__import__("datetime").timezone.utc))}
    assert out["acquire"]["level"] == "OK" and "switched off" in out["acquire"]["text"] and "masterlist" not in out
    assert out["raw_feed"]["level"] == "OK"                                           # the data itself is still watched
