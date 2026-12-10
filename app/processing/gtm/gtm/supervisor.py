"""Scheduler for the whole pipeline: one process, four jobs, each run as a SUBPROCESS.

  acquire       every 15 min at :03 :18 :33 :48 (host clock)   python -m gtm acquire --refresh        -> logs/acquire.log
  cycle         hourly at local minute 5 (TMC_CYCLE_MINUTE)    flock + scripts/run_cycle.py --once    -> logs/cycle.log   (same as the live loop)
  policy_eval   Sundays 02:30 local                            scripts/weekly_policy_evaluation.sh    -> logs/policy_eval.log
  housekeeping  daily 03:15 local                              python -m gtm housekeeping             -> logs/housekeeping.log

Jobs are children in their own session: stopping or restarting the supervisor never kills a running cycle (it finishes, as with the live
nohup loop). Each job has its own lock, so a slow cycle never blocks acquisition and a slow acquisition never blocks the cycle.
state/supervisor.json is rewritten atomically every HEARTBEAT_S seconds; the watchdog treats a stale heartbeat as a hung supervisor.
"""

import json
import os
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from config.settings import ROOT, get, get_logger, schema_name

from . import guard

log = get_logger("supervisor")
PY = str(ROOT / ".venv" / "bin" / "python")
STATE = ROOT / "state" / "supervisor.json"
PID = ROOT / "state" / "supervisor.pid"
HEARTBEAT_S = 15
CYCLE_MINUTE = int(get("TMC_CYCLE_MINUTE", "5"))
ENV = dict(os.environ, HF_HUB_OFFLINE="1", OMP_NUM_THREADS="4", MKL_NUM_THREADS="4", PYTHONUNBUFFERED="1")
LOCKED = 99                                                      # flock --conflict-exit-code

JOBS = {
    "acquire": dict(cmd=[PY, "-m", "gtm", "acquire", "--refresh"], log="acquire.log", minutes=(3, 18, 33, 48)),
    "cycle": dict(cmd=["/usr/bin/flock", "-n", "--conflict-exit-code", str(LOCKED), guard.cycle_lock_file(), PY, "scripts/run_cycle.py", "--once"],
                  log="cycle.log", minutes=(CYCLE_MINUTE,)),
    "policy_eval": dict(cmd=["/usr/bin/flock", "-n", "--conflict-exit-code", str(LOCKED), "/tmp/tmc_policy_eval.lock", "bash",
                             "scripts/weekly_policy_evaluation.sh"], log="policy_eval.log", weekly=(6, 2, 30)),     # Sunday = weekday 6
    "housekeeping": dict(cmd=[PY, "-m", "gtm", "housekeeping"], log="housekeeping.log", daily=(3, 15)),
}


def disabled_jobs():
    """jobs switched off by GTM_DISABLE_JOBS (comma-separated). Unknown names are an error: a typo must not silently leave a job running."""
    names = {x.strip() for x in (get("GTM_DISABLE_JOBS") or "").split(",") if x.strip()}
    unknown = names - set(JOBS)
    if unknown:
        raise ValueError(f"GTM_DISABLE_JOBS names unknown job(s) {sorted(unknown)}; valid: {sorted(JOBS)}")
    return names


def default_jobs():
    """the jobs a supervisor schedules: all, minus GTM_DISABLE_JOBS, minus the production-only policy job outside production"""
    off = disabled_jobs()
    return [j for j in JOBS if j not in off and (j != "policy_eval" or schema_name() == guard.PRODUCTION_TMC)]


def next_due(job, now):
    """next scheduled datetime strictly after `now` (naive host-local time)"""
    spec = JOBS[job]
    if "minutes" in spec:
        c = [now.replace(minute=m, second=0, microsecond=0) + timedelta(hours=h) for h in (0, 1) for m in spec["minutes"]]
        return min(t for t in c if t > now)
    if "daily" in spec:
        h, m = spec["daily"]
        t = now.replace(hour=h, minute=m, second=0, microsecond=0)
        return t if t > now else t + timedelta(days=1)
    wd, h, m = spec["weekly"]
    t = (now + timedelta(days=(wd - now.weekday()) % 7)).replace(hour=h, minute=m, second=0, microsecond=0)
    return t if t > now else t + timedelta(days=7)


class Supervisor:
    def __init__(self, jobs=None, runner=None):
        # the weekly policy script always targets PRODUCTION (it unsets TMC_SCHEMA), so a staging supervisor never schedules it
        self.jobs = list(jobs or default_jobs())
        self.stop = threading.Event()
        self.state = {j: dict(running=False, last_start=None, last_end=None, last_rc=None, last_result=None, runs=0, failures=0,
                              next_due=next_due(j, datetime.now()).isoformat(timespec="seconds")) for j in self.jobs}
        self.lock = threading.Lock()
        self.runner = runner or self._run_subprocess
        self.started = datetime.now().isoformat(timespec="seconds")

    # ---------------------------------------------------------------------------------------------------- one job run
    def _run_subprocess(self, name):
        spec = JOBS[name]
        logf = ROOT / "logs" / spec["log"]
        logf.parent.mkdir(exist_ok=True)
        with open(logf, "ab") as fh:
            fh.write(f"=== {datetime.now().isoformat(timespec='seconds')} {name}\n".encode())
            fh.flush()
            p = subprocess.Popen(spec["cmd"], cwd=ROOT, env=ENV, stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)
            return p.wait()

    def run_job(self, name):
        with self.lock:
            st = self.state[name]
            if st["running"]:
                return
            st.update(running=True, last_start=datetime.now().isoformat(timespec="seconds"))
        try:
            rc = self.runner(name)
        except Exception as exc:                                    # noqa: BLE001 (a job must never kill the scheduler)
            log.error("job %s could not start: %s", name, exc)
            rc = -1
        with self.lock:
            st["running"] = False
            st["runs"] += 1
            st["last_end"] = datetime.now().isoformat(timespec="seconds")
            st["last_rc"] = rc
            st["last_result"] = "locked" if rc == LOCKED else ("ok" if rc == 0 else "failed")
            st["failures"] = 0 if rc in (0, LOCKED) else st["failures"] + 1
        log.info("job %s finished rc=%s", name, rc)

    def _job_loop(self, name):
        while not self.stop.is_set():
            due = next_due(name, datetime.now())
            with self.lock:
                self.state[name]["next_due"] = due.isoformat(timespec="seconds")
            while not self.stop.is_set() and datetime.now() < due:
                self.stop.wait(min(5.0, max(0.1, (due - datetime.now()).total_seconds())))
            if self.stop.is_set():
                return
            self.run_job(name)

    # ---------------------------------------------------------------------------------------------------- heartbeat
    def write_state(self):
        with self.lock:
            doc = dict(pid=os.getpid(), started=self.started, heartbeat=datetime.now().isoformat(timespec="seconds"),
                       heartbeat_epoch=time.time(), disabled=sorted(disabled_jobs()), jobs=json.loads(json.dumps(self.state)))
        STATE.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, indent=1))
        os.replace(tmp, STATE)

    def run(self):
        guard.require("supervisor")
        PID.parent.mkdir(parents=True, exist_ok=True)
        PID.write_text(str(os.getpid()))
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: self.stop.set())
        threads = [threading.Thread(target=self._job_loop, args=(j,), name=f"job-{j}", daemon=True) for j in self.jobs]
        for t in threads:
            t.start()
        log.info("supervisor started (pid %s): %s", os.getpid(), ", ".join(self.jobs))
        while not self.stop.is_set():
            self.write_state()
            self.stop.wait(HEARTBEAT_S)
        self.write_state()
        PID.unlink(missing_ok=True)
        log.info("supervisor stopped; running jobs finish on their own")


def pid_alive(pid, marker="gtm"):
    """alive AND really ours: a recycled pid must not look like a running supervisor"""
    try:
        os.kill(int(pid), 0)
        return marker in Path(f"/proc/{int(pid)}/cmdline").read_text().replace("\0", " ")
    except (OSError, ValueError, TypeError):
        return False


def read_state():
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return None


def status():
    """-> dict(running, pid, heartbeat_age_s, jobs)"""
    pid = PID.read_text().strip() if PID.exists() else None
    st = read_state()
    age = round(time.time() - st["heartbeat_epoch"], 1) if st else None
    return dict(running=bool(pid and pid_alive(pid)), pid=pid, heartbeat_age_s=age, jobs=(st or {}).get("jobs", {}), disabled=(st or {}).get("disabled", []))


def start():
    guard.require("supervisor start")
    s = status()
    if s["running"]:
        return f"already running (pid {s['pid']})"
    (ROOT / "logs").mkdir(exist_ok=True)
    with open(ROOT / "logs" / "supervisor.log", "ab") as fh:
        p = subprocess.Popen([PY, "-m", "gtm", "supervisor", "run"], cwd=ROOT, env=ENV, stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)
    time.sleep(1.0)
    off = sorted(disabled_jobs())
    return f"started (pid {p.pid}); jobs: {', '.join(default_jobs())}" + (f"; DISABLED: {', '.join(off)}" if off else "") + "; log: logs/supervisor.log"


def stop():
    s = status()
    if not s["running"]:
        PID.unlink(missing_ok=True)
        return "not running"
    os.kill(int(s["pid"]), signal.SIGTERM)
    return f"stopping pid {s['pid']} (a running cycle finishes on its own)"
