"""Watchdog: keeps the supervisor and the monitor alive. Run from cron every 5 minutes (scripts/watchdog.sh) and at reboot.

Per run it:
  * starts the supervisor if it is not running, and restarts it if its heartbeat is stale (a hung process is not a running process);
  * starts the monitor if it is not running;
  * reports a cycle that has run longer than GTM_STUCK_CYCLE_MIN (default 180) minutes. It never kills a cycle on its own: a cycle is
    resumable (cycle_pending) but killing one mid-write is the operator's call; set GTM_KILL_STUCK_CYCLE=1 to allow it;
  * limits itself to MAX_RESTARTS restarts per hour per process: a process that cannot stay up is reported, not restarted in a loop.

Processes are matched by THIS folder's absolute path, so it never touches (or mistakes) the previous pipeline's loops, which run from other folders.
Nothing is started unless the guard allows it (GTM_PRODUCTION=1, or a staging schema).
"""

import json
import os
import signal
import subprocess
import time
from datetime import datetime, timezone

from config.settings import ROOT, get, get_bool, get_logger

from . import guard, supervisor

log = get_logger("watchdog")
PY = str(ROOT / ".venv" / "bin" / "python")
STATE = ROOT / "state" / "watchdog.json"
MAX_RESTARTS = 5
HB_STALE_S = 300
STUCK_CYCLE_MIN = int(get("GTM_STUCK_CYCLE_MIN", "180"))

PATTERNS = {
    "supervisor": f"{PY} -m gtm supervisor run",
    "monitor": f"{PY} scripts/monitor_pipeline.py --watch",
    "cycle": f"{PY} scripts/run_cycle.py --once",
}


def list_procs():
    """-> [(pid, elapsed_seconds, args)] from ps"""
    out = subprocess.run(["ps", "-eo", "pid=,etimes=,args="], capture_output=True, text=True, timeout=20).stdout
    procs = []
    for line in out.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            procs.append((int(parts[0]), int(parts[1]), parts[2]))
    return procs


def find(procs, name):
    return [p for p in procs if PATTERNS[name] in p[2] and "flock" not in p[2].split()[0]]


def _load():
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {"restarts": {}}


def _save(st):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1))
    os.replace(tmp, STATE)


def start_monitor():
    (ROOT / "logs").mkdir(exist_ok=True)
    with open(ROOT / "logs" / "pipeline_monitor.log", "ab") as fh:
        p = subprocess.Popen([PY, "scripts/monitor_pipeline.py", "--watch", "300", "--alert-log", "logs/pipeline_alerts.log"], cwd=ROOT,
                             stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)
    return p.pid


def run(dry_run=False, now=None, procs=None, starters=None, heartbeat_age=None):
    """-> list of (event, detail). starters / procs / heartbeat_age are injectable for tests."""
    now = now or time.time()
    events = []
    try:
        guard.require("watchdog")
    except PermissionError as exc:
        return [("disabled", str(exc)[:160])]
    procs = list_procs() if procs is None else procs
    starters = starters or {"supervisor": lambda: supervisor.start(), "monitor": start_monitor}
    st = _load()
    recent = {k: [t for t in v if now - t < 3600] for k, v in st.get("restarts", {}).items()}

    def restart(name, why, kill_pids=()):
        if len(recent.get(name, [])) >= MAX_RESTARTS:
            events.append(("gave_up", f"{name}: {MAX_RESTARTS} restarts in the last hour; not restarting again ({why})"))
            return
        if dry_run:
            events.append(("would_restart", f"{name}: {why}"))
            return
        for pid in kill_pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        if kill_pids:
            time.sleep(2)
        starters[name]()
        recent.setdefault(name, []).append(now)
        events.append(("restarted", f"{name}: {why}"))

    sup = find(procs, "supervisor")
    hb = heartbeat_age if heartbeat_age is not None else supervisor.status()["heartbeat_age_s"]
    if not sup:
        restart("supervisor", "not running")
    elif hb is None or hb > HB_STALE_S:
        restart("supervisor", f"heartbeat stale ({'none' if hb is None else f'{hb:.0f} s'})", kill_pids=[p[0] for p in sup])
    if not find(procs, "monitor"):
        restart("monitor", "not running")
    for pid, el, args in find(procs, "cycle"):
        if el > STUCK_CYCLE_MIN * 60:
            if get_bool("GTM_KILL_STUCK_CYCLE", False) and not dry_run:
                os.kill(pid, signal.SIGTERM)
                events.append(("killed_cycle", f"pid {pid} ran {el / 60:.0f} min (> {STUCK_CYCLE_MIN})"))
            else:
                events.append(("cycle_long_running", f"pid {pid} has run {el / 60:.0f} min (> {STUCK_CYCLE_MIN}); not killed"))
    if not dry_run:
        st["restarts"] = recent
        st["last_run"] = datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds")
        _save(st)
    if not events:
        events.append(("ok", "supervisor and monitor running"))
    return events


def cron_lines():
    return [f"*/5 * * * * {ROOT}/scripts/watchdog.sh >/dev/null 2>&1", f"@reboot {ROOT}/scripts/watchdog.sh >/dev/null 2>&1"]


def main(dry_run=False, print_cron=False):
    if print_cron:
        print("\n".join(cron_lines()))
        return 0
    for ev, detail in run(dry_run=dry_run):
        line = f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} UTC [WATCHDOG] {ev}: {detail}"
        print(line, flush=True)
    return 0
