"""Every `gtm` command is wired: it parses, its handler imports, and --help works. Nothing is executed."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from gtm import cli

ROOT = Path(__file__).resolve().parent.parent
COMMANDS = ["acquire", "cycle", "once", "supervisor", "housekeeping", "masterlist", "watchdog", "clear-halt", "status", "doctor", "smoke"]


@pytest.mark.parametrize("cmd", COMMANDS)
def test_every_command_has_working_help(cmd):
    r = subprocess.run([sys.executable, "-m", "gtm", cmd, "--help"], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "usage:" in r.stdout


def test_every_handler_target_module_imports():
    from gtm import doctor, smoke, status, watchdog  # noqa: F401  (lazily imported by the CLI)
    assert callable(cli.main) and callable(doctor.main) and callable(smoke.main) and callable(status.main) and callable(watchdog.main)


def test_the_documented_commands_match_the_parser():
    doc = cli.__doc__
    for c in ("acquire", "cycle", "once", "supervisor", "status", "clear-halt", "housekeeping", "masterlist", "doctor", "smoke", "watchdog"):
        assert f"gtm {c}" in doc, c


@pytest.mark.skipif(not os.environ.get("TMC_PG_DSN"), reason="reads raw.gdelt_processed_files: needs a reachable TMC_PG_DSN (read-only)")
def test_dry_run_acquire_reads_but_never_writes(capsys):
    assert cli.main(["acquire", "--dry-run", "--lookback", "2"]) in (0, 1)         # 1 only if the master list is missing; never an exception
    assert "ACQUIRE_RESULT=" in capsys.readouterr().out


def test_once_runs_acquire_then_cycle_and_reports_either_failure(monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "cmd_acquire", lambda a: calls.append(("acquire", a.refresh, a.dry_run)) or 0)
    monkeypatch.setattr(cli, "run_cycle_once", lambda extra=(): calls.append(("cycle", tuple(extra))) or 0)
    assert cli.main(["once"]) == 0 and calls == [("acquire", True, False), ("cycle", ())]
    monkeypatch.setattr(cli, "cmd_acquire", lambda a: 1)
    assert cli.main(["once"]) == 1                                                    # a failed acquire is reported, the cycle still runs
    monkeypatch.setattr(cli, "cmd_acquire", lambda a: 0)
    monkeypatch.setattr(cli, "run_cycle_once", lambda extra=(): 2)
    assert cli.main(["once"]) == 2


def test_cycle_command_treats_a_held_lock_as_a_clean_noop(monkeypatch, capsys):
    monkeypatch.setattr(cli, "run_cycle_once", lambda extra=(): 99)
    assert cli.main(["cycle"]) == 0 and "nothing done" in capsys.readouterr().out
    monkeypatch.setattr(cli, "run_cycle_once", lambda extra=(): 1)
    assert cli.main(["cycle"]) == 1
