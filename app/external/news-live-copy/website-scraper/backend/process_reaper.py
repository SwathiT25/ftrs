# Kills orphaned/hung headless-Chrome processes that this app's own Selenium
# fallback spawns. Exists because of a hard limitation documented at several
# call sites in queue_manager.py: a watchdog can give up *waiting* on a crawl
# task (future.cancel() is a no-op on an already-running thread), but nothing
# has ever force-killed the actual OS-level chromedriver/chrome.exe process
# that thread is blocked talking to. A thread blocked inside a native
# Selenium call (a hung driver.get(), a WebDriverWait that never resolves)
# cannot observe a cooperative "please stop" flag at all -- it isn't running
# Python bytecode to check one. Over a long multi-hour/multi-site run this
# leaked one or more real chrome.exe process trees per stuck site, each
# consuming hundreds of MB, with nothing ever cleaning them up -- confirmed
# live as the root cause of a full OS hang requiring a hard reboot (session
# 2026-08-25): 24+ orphaned chrome.exe processes, spawned in bursts over 12+
# hours by a single stuck SearchQuery, with zero chromedriver.exe parents
# left alive to reap them.
#
# Two independent layers, since either one alone can miss a leak:
#   1. A registry of PIDs this process itself launched via Selenium
#      (crawler.py registers/unregisters around webdriver.Chrome()/quit()).
#      Reaped once older than KS_MAX_BROWSER_PROCESS_AGE_SECONDS -- comfortably
#      above the largest legitimate per-task budget elsewhere in the app
#      (the 90s crawl watchdog, the 300s adapter-site budget) but nowhere
#      near "hours".
#   2. A registry-independent sweep for any chrome.exe/chromedriver.exe
#      process whose command line carries this app's own automation
#      fingerprint (--disable-blink-features=AutomationControlled, always
#      passed in crawler.py's Chrome options) and is older than a longer
#      ceiling. This is the actual backstop -- it does not depend on the
#      registration path having fired correctly, and it never touches a
#      user's own manually-opened Chrome windows (those don't carry the
#      automation flag).
import os
import sys
import time
import threading
import subprocess
from typing import Dict

try:
    import psutil
    PSUTIL_AVAILABLE = True
except ImportError:
    psutil = None
    PSUTIL_AVAILABLE = False

_AUTOMATION_FINGERPRINT = "--disable-blink-features=AutomationControlled"

_registry_lock = threading.Lock()
_registered_pids: Dict[int, float] = {}  # pid -> registration time (time.time())

_stop_event = threading.Event()
_reaper_thread = None


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _max_registered_age_seconds() -> float:
    # Above the largest legitimate single-task budget (300s adapter-site
    # timeout) with real headroom for driver startup + retries.
    return _env_float("KS_MAX_BROWSER_PROCESS_AGE_SECONDS", 360.0)


def _max_orphan_sweep_age_seconds() -> float:
    # Much more generous than the registered-PID path -- this is the
    # "something has clearly gone wrong" backstop, not the normal-case
    # cleanup path. Kept well above any legitimate single-fetch duration so
    # it never races a real in-flight page load.
    return _env_float("KS_MAX_ORPHAN_BROWSER_AGE_SECONDS", 900.0)


def _startup_orphan_sweep_age_seconds() -> float:
    # Used ONCE, right at app startup only (see start_reaper_thread) -- any
    # automation-fingerprinted Chrome/chromedriver process already running
    # before this app process even started cannot possibly belong to a
    # fetch this app is still waiting on, so it's always safe to reap it
    # immediately rather than waiting out the normal 900s "is this actually
    # stuck" grace period. Directly closes the gap where a prior server
    # process dying (crash, hard kill, OOM) leaves orphans that would
    # otherwise sit around for up to 15 minutes after the NEXT restart
    # before the normal periodic sweep's ceiling reaps them.
    return _env_float("KS_STARTUP_ORPHAN_SWEEP_AGE_SECONDS", 20.0)


def _reaper_interval_seconds() -> float:
    return _env_float("KS_BROWSER_REAPER_INTERVAL_SECONDS", 60.0)


def register_browser_process(pid: int) -> None:
    if not pid:
        return
    with _registry_lock:
        _registered_pids[pid] = time.time()


def unregister_browser_process(pid: int) -> None:
    if not pid:
        return
    with _registry_lock:
        _registered_pids.pop(pid, None)


def kill_process_tree(pid: int) -> bool:
    """Best-effort hard kill of a process and all its descendants. Returns
    True if a kill was actually attempted (the process existed)."""
    if PSUTIL_AVAILABLE:
        try:
            parent = psutil.Process(pid)
        except psutil.NoSuchProcess:
            return False
        procs = [parent]
        try:
            procs.extend(parent.children(recursive=True))
        except psutil.NoSuchProcess:
            pass
        for p in procs:
            try:
                p.kill()
            except psutil.NoSuchProcess:
                pass
            except Exception:
                pass
        return True
    else:
        try:
            if sys.platform.startswith("win"):
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(pid)],
                    capture_output=True, timeout=10,
                )
            else:
                os.killpg(pid, 9)
        except Exception:
            pass
        return True


def _reap_registered(max_age: float) -> int:
    now = time.time()
    with _registry_lock:
        stale = [pid for pid, t in _registered_pids.items() if now - t > max_age]
    killed = 0
    for pid in stale:
        if kill_process_tree(pid):
            killed += 1
        unregister_browser_process(pid)
    return killed


def reap_all_registered_now(grace_seconds: float = 5.0) -> int:
    """Immediate reap of every currently-tracked browser process older than
    a short grace period, regardless of the normal age ceiling. Intended to
    be called right after a job stop/abort signal: at that point nothing
    should still legitimately need an open browser for that job, and this
    single-worker app only ever processes one SearchQuery at a time, so it's
    always safe to reclaim whatever's currently registered rather than
    waiting out the normal multi-minute reaper cadence. This is what makes
    the Stop button actually free memory promptly instead of leaving
    already-launched Chrome processes to run out their full grace window."""
    return _reap_registered(grace_seconds)


def _sweep_orphaned_processes(max_age: float) -> int:
    """Two distinct cases, found to matter live 2026-08-25:

    1. A "main" chrome.exe (or chromedriver.exe) process that still has a
       live parent -- only safe to kill if it (or being chromedriver
       itself) carries our automation fingerprint, so a user's own browser
       window is never touched.
    2. Any chrome-*family* process whose parent has already died. Chrome
       launches several real OS processes per session under the SAME
       "chrome.exe" name that never carry the parent's launch flags at all
       (crashpad-handler, gpu-process, renderer/utility processes) -- a
       cmdline-fingerprint check alone permanently misses all of these,
       which is exactly why 5+-hour-old orphans survived every previous
       sweep (confirmed live: a single Selenium session had 8 such child
       processes, most without the fingerprint in their own cmdline).
       Once its parent is gone, ANY of these is safe to reap regardless of
       its own cmdline -- a normal user-launched Chrome window is never
       actually parentless (always parented by explorer.exe or another
       live chrome.exe), so genuine orphaning is itself the safe signal.
    """
    if not PSUTIL_AVAILABLE:
        return 0
    now = time.time()
    killed = 0
    live_pids = set(psutil.pids())
    for proc in psutil.process_iter(["pid", "name", "create_time", "ppid"]):
        try:
            name = (proc.info.get("name") or "").lower()
            if "chrome" not in name and "chromedriver" not in name:
                continue
            age = now - proc.info.get("create_time", now)
            if age <= max_age:
                continue
            if proc.info.get("ppid") in live_pids:
                try:
                    cmdline = " ".join(proc.cmdline())
                except Exception:
                    cmdline = ""
                if _AUTOMATION_FINGERPRINT not in cmdline and "chromedriver" not in name:
                    continue
            proc.kill()
            killed += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied, Exception):
            continue
    return killed


def _reaper_loop():
    interval = _reaper_interval_seconds()
    while not _stop_event.wait(interval):
        try:
            n1 = _reap_registered(_max_registered_age_seconds())
            n2 = _sweep_orphaned_processes(_max_orphan_sweep_age_seconds())
            if n1 or n2:
                print(f"[ProcessReaper] Killed {n1} tracked + {n2} orphaned stale browser process(es).")
        except Exception as e:
            print(f"[ProcessReaper] Sweep error (non-fatal): {e}")


def sweep_now(max_age_seconds: float = 20.0) -> int:
    """One-shot orphan sweep for standalone scripts (tools/verify_site.py,
    tools/verify_all_sites.py, etc.) that construct a Crawler directly and
    never start the FastAPI app's own reaper thread -- their Selenium
    processes were never being reaped at all, confirmed live 2026-08-28 (28
    orphaned chrome.exe accumulated across one afternoon's worth of manual
    verify_site.py runs, contributing to a Docker Desktop crash from memory
    exhaustion). Same aggressive 20s default as the app's own startup sweep:
    anything this old already predates whatever run is calling it, so there
    is no "might still be a legitimate in-flight fetch" ambiguity to wait
    out. Safe to call with psutil not installed (no-ops via
    _sweep_orphaned_processes's own guard)."""
    try:
        n = _sweep_orphaned_processes(max_age_seconds)
        if n:
            print(f"[ProcessReaper] Standalone sweep killed {n} orphaned browser process(es).")
        return n
    except Exception as e:
        print(f"[ProcessReaper] Standalone sweep error (non-fatal): {e}")
        return 0


def start_reaper_thread() -> None:
    global _reaper_thread
    if not PSUTIL_AVAILABLE:
        print("[ProcessReaper] psutil not installed -- orphan-sweep disabled, "
              "registered-PID reaping falls back to taskkill/killpg only. "
              "Run `pip install -r requirements.txt` to enable full protection.")
    else:
        # One immediate, aggressive sweep at startup -- see
        # _startup_orphan_sweep_age_seconds(). Anything this catches
        # predates this process entirely, so there is no "might still be a
        # legitimate in-flight fetch" ambiguity to wait out.
        try:
            n = _sweep_orphaned_processes(_startup_orphan_sweep_age_seconds())
            if n:
                print(f"[ProcessReaper] Startup sweep killed {n} pre-existing orphaned browser process(es).")
        except Exception as e:
            print(f"[ProcessReaper] Startup sweep error (non-fatal): {e}")
    if _reaper_thread and _reaper_thread.is_alive():
        return
    _stop_event.clear()
    _reaper_thread = threading.Thread(target=_reaper_loop, name="BrowserProcessReaper", daemon=True)
    _reaper_thread.start()


def stop_reaper_thread() -> None:
    _stop_event.set()


def full_shutdown_sweep() -> int:
    """Called once from main.py's lifespan shutdown (a graceful stop --
    Ctrl+C/SIGTERM reaching uvicorn -- not a hard `Stop-Process -Force`,
    which never runs any Python shutdown code at all). At this point the
    queue worker/scheduler/watchdog have already been stopped, so nothing
    in this process can still legitimately need an open browser or a
    background worker -- unlike the periodic reaper's conservative age
    ceilings (built to avoid racing an in-flight fetch), a shutdown sweep
    can be maximally aggressive.

    Three layers, broadest last: every registered browser PID regardless
    of age; an orphan sweep at the same aggressive threshold the startup
    sweep uses; and a generic kill of every live child of THIS process
    (covers chrome/chromedriver plus any other stray subprocess or
    multiprocessing worker this app spawned that the fingerprint-based
    sweeps don't recognize by name -- confirmed live 2026-08-29: a
    `multiprocessing.spawn_main` child survived its parent being
    force-killed and had to be reaped by hand). Manual `taskkill`/
    `Stop-Process` after stopping the backend should never be necessary
    again for a normal (non-forced) stop."""
    killed = reap_all_registered_now(grace_seconds=0.0)
    killed += _sweep_orphaned_processes(_startup_orphan_sweep_age_seconds())
    if PSUTIL_AVAILABLE:
        try:
            for child in psutil.Process(os.getpid()).children(recursive=True):
                try:
                    child.kill()
                    killed += 1
                except (psutil.NoSuchProcess, Exception):
                    pass
        except Exception as e:
            print(f"[ProcessReaper] Shutdown child sweep error (non-fatal): {e}")
    if killed:
        print(f"[ProcessReaper] Shutdown sweep killed {killed} process(es).")
    return killed
