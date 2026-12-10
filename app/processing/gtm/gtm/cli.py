"""gtm: the one entry point.

  gtm acquire [--refresh] [--dry-run]     find + download + load the GDELT files the database does not have yet
  gtm cycle                               one classify -> QA -> map -> metrics cycle (scripts/run_cycle.py --once, under the cycle lock)
  gtm once                                acquire, then cycle
  gtm supervisor run|start|stop|status    the scheduler (acquire 15 min, cycle hourly, weekly policy evaluation, daily housekeeping)
  gtm watchdog [--dry-run|--print-cron]   keep the supervisor + monitor alive (cron every 5 min after cutover)
  gtm status                              everything in one view (supervisor, GDELT freshness, cycle, watermarks)
  gtm clear-halt                          after fixing the cause of a halt (gated by the recovery checks)
  gtm housekeeping [--dry-run]            log rotation + report/population retention
  gtm masterlist                          refresh the GDELT master file list
  gtm doctor                              preflight checks      gtm smoke   end-to-end smoke tests (staging only)
"""

import argparse
import json
import subprocess
import sys

from config.settings import ROOT, get_logger, resolve_dsn, schema_name
from gtm import guard, housekeeping, supervisor
from gtm.acquire import config as acq
from gtm.acquire import ingest, loop, masterlist

log = get_logger("gtm")
PY = str(ROOT / ".venv" / "bin" / "python")


def _dsn():
    return resolve_dsn()


def cmd_masterlist(a):
    r = masterlist.refresh()
    print(json.dumps(r, default=str))
    return 0 if r["status"] != "failed" else 1


def cmd_acquire(a):
    raw = acq.raw_schema(a.raw_schema)
    tmc = schema_name()
    if not a.dry_run:
        guard.require("acquire", tmc_schema=tmc, raw_schema=raw)
        if "acquire" in supervisor.disabled_jobs() and guard.targets_production(tmc, raw):
            raise PermissionError("acquire is switched off by GTM_DISABLE_JOBS (another writer owns raw.gdelt_* for now); --dry-run still works")
    res = loop.acquire_once(_dsn(), raw_schema=raw, tmc_schema=None if (a.no_track or a.dry_run) else tmc, lookback_hours=a.lookback,
                            refresh=a.refresh, limit=a.limit, workers=a.workers, dry_run=a.dry_run, keep_csv=True if a.keep_csv else None)
    print("ACQUIRE_RESULT=" + json.dumps({k: v for k, v in res.items() if k not in ("day_log",)}, default=str))
    return 1 if res["result"] == "failed" else 0


def run_cycle_once(extra=()):
    """the same invocation the live scheduler uses: under the shared cycle lock, so it can never overlap another cycle"""
    guard.require("cycle")
    env = dict(**__import__("os").environ, HF_HUB_OFFLINE="1", OMP_NUM_THREADS="4", MKL_NUM_THREADS="4")
    return subprocess.call(["/usr/bin/flock", "-n", "--conflict-exit-code", "99", guard.cycle_lock_file(), PY, "scripts/run_cycle.py", "--once", *extra],
                           cwd=ROOT, env=env)


def cmd_cycle(a):
    rc = run_cycle_once(a.rest)
    if rc == 99:
        print("another cycle holds /tmp/tmc_cycle.lock; nothing done")
        return 0
    return rc


def cmd_once(a):
    a.refresh, a.dry_run, a.no_track, a.keep_csv, a.limit, a.lookback, a.workers, a.raw_schema = True, False, False, False, None, None, 8, None
    a.rest = []
    rc = cmd_acquire(a)
    rc2 = cmd_cycle(a)
    return rc or rc2


def cmd_supervisor(a):
    if a.action == "run":
        supervisor.Supervisor().run()
        return 0
    print({"start": supervisor.start, "stop": supervisor.stop}[a.action]() if a.action in ("start", "stop") else json.dumps(supervisor.status(), indent=1))
    return 0


def cmd_housekeeping(a):
    print(json.dumps(housekeeping.run(dry_run=a.dry_run), default=str))
    return 0


def cmd_clear_halt(a):
    return subprocess.call([PY, "scripts/run_cycle.py", "--clear-halt"], cwd=ROOT)


def cmd_watchdog(a):
    from gtm import watchdog
    return watchdog.main(dry_run=a.dry_run, print_cron=a.print_cron)


def cmd_status(a):
    from gtm import status
    return status.main(as_json=a.json)


def cmd_doctor(a):
    from gtm import doctor
    return doctor.main(as_json=a.json)


def cmd_smoke(a):
    from gtm import smoke
    return smoke.main(only=a.only, as_json=a.json)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="gtm", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("acquire")
    p.add_argument("--refresh", action="store_true", help="refresh the master list first (append-only fetch)")
    p.add_argument("--dry-run", action="store_true", help="report what would be loaded; write nothing")
    p.add_argument("--lookback", type=int, default=None, help=f"hours to look back (default {acq.LOOKBACK_HOURS})")
    p.add_argument("--limit", type=int, default=None, help="cap the number of files (debug)")
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--raw-schema", default=None, help="target schema (default GTM_RAW_SCHEMA or raw)")
    p.add_argument("--no-track", action="store_true", help="do not write a tmc.run_log row")
    p.add_argument("--keep-csv", action="store_true")
    p.set_defaults(fn=cmd_acquire)
    p = sub.add_parser("cycle")
    p.add_argument("rest", nargs="*", help="extra arguments for run_cycle.py")
    p.set_defaults(fn=cmd_cycle)
    sub.add_parser("once").set_defaults(fn=cmd_once)
    p = sub.add_parser("supervisor")
    p.add_argument("action", choices=["run", "start", "stop", "status"])
    p.set_defaults(fn=cmd_supervisor)
    p = sub.add_parser("housekeeping")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(fn=cmd_housekeeping)
    sub.add_parser("masterlist").set_defaults(fn=cmd_masterlist)
    p = sub.add_parser("watchdog")
    p.add_argument("--dry-run", action="store_true", help="say what would be restarted; do nothing")
    p.add_argument("--print-cron", action="store_true", help="print the crontab lines (not installed)")
    p.set_defaults(fn=cmd_watchdog)
    sub.add_parser("clear-halt").set_defaults(fn=cmd_clear_halt)
    for name, fn in (("status", cmd_status), ("doctor", cmd_doctor)):
        p = sub.add_parser(name)
        p.add_argument("--json", action="store_true")
        p.set_defaults(fn=fn)
    p = sub.add_parser("smoke")
    p.add_argument("--only", nargs="*", help="run only these smoke checks")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_smoke)
    a = ap.parse_args(argv)
    try:
        return a.fn(a)
    except PermissionError as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 4


if __name__ == "__main__":
    sys.exit(main())
