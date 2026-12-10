"""Watchdog decisions with injected process lists: nothing real is started or killed."""

import time

import pytest

from gtm import guard, supervisor, watchdog

PY = watchdog.PY
SUP = f"{PY} -m gtm supervisor run"
MON = f"{PY} scripts/monitor_pipeline.py --watch 300 --alert-log logs/pipeline_alerts.log"
CYC = f"/usr/bin/flock -n --conflict-exit-code 99 /tmp/tmc_cycle.lock {PY} scripts/run_cycle.py --once"
OLD_SUP = "bash -c loop ()  { while true; do /usr/bin/flock -n /tmp/tmc_cycle.lock /home/x/Topic_mod_clasf_metics_Pipeline/.venv/bin/python /home/x/Topic_mod_clasf_metics_Pipeline/scripts/run_cycle.py --once"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(watchdog, "STATE", tmp_path / "wd.json")
    monkeypatch.setattr(guard, "production_enabled", lambda: True)
    calls = []
    starters = {"supervisor": lambda: calls.append("supervisor"), "monitor": lambda: calls.append("monitor")}
    return calls, starters


def run(env, procs, **kw):
    calls, starters = env
    ev = watchdog.run(procs=procs, starters=starters, **kw)
    return ev, calls


def test_everything_running_does_nothing(env):
    ev, calls = run(env, [(10, 900, SUP), (11, 900, MON)], heartbeat_age=20)
    assert ev == [("ok", "supervisor and monitor running")] and calls == []


def test_a_missing_supervisor_and_monitor_are_started(env):
    ev, calls = run(env, [], heartbeat_age=None)
    assert calls == ["supervisor", "monitor"] and [e[0] for e in ev] == ["restarted", "restarted"]


def test_a_hung_supervisor_with_a_stale_heartbeat_is_killed_and_restarted(env, monkeypatch):
    killed = []
    monkeypatch.setattr(watchdog.os, "kill", lambda pid, sig: killed.append(pid))
    monkeypatch.setattr(watchdog.time, "sleep", lambda s: None)
    ev, calls = run(env, [(10, 9000, SUP), (11, 900, MON)], heartbeat_age=900)
    assert killed == [10] and calls == ["supervisor"] and "heartbeat stale" in ev[0][1]


def test_restart_rate_is_limited_per_hour(env):
    for _ in range(watchdog.MAX_RESTARTS):
        run(env, [(11, 900, MON)], heartbeat_age=None)
    calls_before = list(env[0])
    ev, calls = run(env, [(11, 900, MON)], heartbeat_age=None)
    assert ev[0][0] == "gave_up" and calls == calls_before


def test_old_restarts_age_out_of_the_limit(env):
    t0 = time.time() - 7200
    for _ in range(watchdog.MAX_RESTARTS):
        run(env, [(11, 900, MON)], heartbeat_age=None, now=t0)
    ev, calls = run(env, [(11, 900, MON)], heartbeat_age=None)
    assert ev[0][0] == "restarted"


def test_it_never_mistakes_the_previous_pipelines_processes_for_its_own(env):
    ev, calls = run(env, [(5, 9999, OLD_SUP), (6, 9999, "/x/Topic_mod_clasf_metics_Pipeline/.venv/bin/python scripts/monitor_pipeline.py --watch 300")], heartbeat_age=None)
    assert calls == ["supervisor", "monitor"]                                        # neither old process counts as ours


def test_a_long_running_cycle_is_reported_not_killed_by_default(env, monkeypatch):
    killed = []
    monkeypatch.setattr(watchdog.os, "kill", lambda pid, sig: killed.append(pid))
    ev, _ = run(env, [(10, 900, SUP), (11, 900, MON), (12, 3 * 3600 + 60, f"{PY} scripts/run_cycle.py --once")], heartbeat_age=10)
    assert ("cycle_long_running" in [e[0] for e in ev]) and killed == []


def test_the_flock_wrapper_is_not_counted_as_a_second_cycle(env):
    procs = [(12, 60, CYC), (13, 60, f"{PY} scripts/run_cycle.py --once")]
    assert [p[0] for p in watchdog.find(procs, "cycle")] == [13]


def test_dry_run_changes_nothing(env):
    ev, calls = run(env, [], heartbeat_age=None, dry_run=True)
    assert calls == [] and [e[0] for e in ev] == ["would_restart", "would_restart"] and not watchdog.STATE.exists()


def test_it_does_nothing_while_production_writes_are_not_enabled(tmp_path, monkeypatch):
    monkeypatch.setattr(watchdog, "STATE", tmp_path / "wd.json")
    monkeypatch.setattr(guard, "production_enabled", lambda: False)
    monkeypatch.setattr(guard, "targets_production", lambda *a, **k: True)
    ev = watchdog.run(procs=[], starters={"supervisor": lambda: pytest.fail("started"), "monitor": lambda: pytest.fail("started")})
    assert ev[0][0] == "disabled"


def test_cron_lines_point_at_this_folder_only():
    lines = watchdog.cron_lines()
    assert lines[0].startswith("*/5 * * * *") and lines[1].startswith("@reboot")
    assert all("GDELT_Topic_Metrics_Pipeline/scripts/watchdog.sh" in l and "EC_Production_Pipeline" not in l for l in lines)
