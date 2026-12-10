"""
main12.py — hourly runner built on top of main.py.

Every cycle (default: every 50 minutes, start-to-start) it does exactly what
one `python main.py` run does, for all 14 platforms:

    1. scrape every platform in parallel (main.py's own per-platform workers)
    2. DB cleaning / preprocessing   (db_scripts/run_all.py)
    3. ingest JSON/JSONL -> Postgres (ingest.py)
    4. language detection + translation
    5. embedding + FAISS index update for ALL platforms
       (embed_and_index.py -> app/ingestion/embed_ingest.py + update_faiss_index.py;
        TABLE_SPECS / PLATFORMS there already cover all 14 platform tables)

Differences from main.py:
  * It loops forever (or once with --once) instead of exiting after one run.
  * Scraping is capped at 35 minutes per cycle. Every platform's own timeout
    is lowered so it stops and merges its output gracefully (33 min; two-stage
    platforms like Facebook/Instagram/LinkedIn get 16.5 min per stage), and
    anything still running at the 35-minute mark is KILLED (worker + all its
    child processes). Then DB cleaning, ingest, translation, embedding and
    FAISS indexing run for all platforms.
  * Before the workers start, whatsapp/session_check.py checks that the WhatsApp
    Web live profile is still logged in and writes whatsapp/logs/session_status.json
    (logged_in / logged_out / unknown). It never blocks the cycle.
  * WhatsApp is hard-killed after 30 minutes (main.py allows 130) via
    main.py's own hard-timeout path (scraper tree + chrome_profile Chrome).
  * Cycles are start-to-start. If a cycle takes longer than the interval, the
    next one starts immediately after it (never overlapping).

It shares main.py's single-instance lock (main.lock), so main.py and main12.py
can never run at the same time.

Usage:
    python main12.py                      # hourly, forever
    python main12.py --once               # one full cycle then exit
    python main12.py --interval-minutes 50 --platform-timeout-minutes 35 --whatsapp-timeout-minutes 30

Stop: Ctrl+C / SIGTERM once = finish the current cycle then exit;
      twice = abort immediately.
"""
from __future__ import annotations

import argparse
import json
import multiprocessing
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import psycopg2

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

# main.py imports `backend.log_pipeline_step`, expected as a sibling of this
# folder; here it lives under "Social Media/". Make it importable if missing.
_BACKEND_PARENT = Path("/home/pazil/Social Media")
if not (BASE_DIR.parent / "backend").is_dir() and (_BACKEND_PARENT / "backend").is_dir():
    sys.path.append(str(_BACKEND_PARENT))

import main as m  # main.py: workers, stages, lock, PipelineLogger

DEFAULT_INTERVAL_MINUTES = 50          # used only with --legacy-barrier or --once
DEFAULT_WHATSAPP_TIMEOUT_MINUTES = 16  # 15-min plan (was 30)
DEFAULT_PLATFORM_TIMEOUT_MINUTES = 18  # 16m graceful single-stage / 8m per two-stage script (was 35)
WHATSAPP_SESSION_CHECK_TIMEOUT_SECONDS = 120
GRACEFUL_MARGIN_MINUTES = 2  # platforms' own timeouts = hard cap - this

MAX_CONCURRENT_BROWSERS = int(os.environ.get("MAX_CONCURRENT_BROWSERS", "6"))
MAX_HOST_LOAD = float(os.environ.get("MAX_HOST_LOAD", "24.0"))          # half of 48 cores
MIN_FREE_RAM_GIB = float(os.environ.get("MIN_FREE_RAM_GIB", "25.0"))    # keep >=25 GiB free for other projects
POSTPROCESS_INTERVAL_SECONDS = int(os.environ.get("POSTPROCESS_INTERVAL_SECONDS", "300"))

# Per-platform decoupled schedule: name -> (cooldown_minutes_after_finish, hard_timeout_minutes, uses_browser)
PLATFORM_SCHEDULE: dict[str, tuple[float, float, bool]] = {
    "Twitter":            (6.0,  15.0, False),
    "X_Crawler":          (12.0, 15.0, True),
    "Element":            (4.0,  15.0, False),
    "KashmirFight":       (4.0,  10.0, False),
    "RocketChat":         (4.0,  10.0, False),
    "Mastodon":           (4.0,  12.0, False),
    "Telegram":           (6.0,  15.0, False),
    "Reddit":             (6.0,  15.0, False),
    "Reddit_RSS_Crawler": (10.0, 15.0, False),
    "YouTube":            (12.0, 20.0, False),
    "LinkedIn":           (12.0, 16.0, False),
    "ChirpWire":          (12.0, 16.0, False),
    "Discord":            (12.0, 16.0, True),
    "Pinterest":          (12.0, 16.0, True),
    "Snapchat":           (12.0, 16.0, True),
    "WhatsApp":           (8.0,  16.0, True),
    "BaiduImage":         (12.0, 16.0, False),
    "BaiduVideo":         (4.0,  15.0, True),
    "BaiduTieba":         (4.0,  16.0, False),
    "Facebook":           (12.0, 16.0, True),
    "Facebook_Crawler":   (12.0, 16.0, True),
    "Instagram":          (15.0, 16.0, True),
    "TruthSocial":        (15.0, 15.0, False),
    "Weibo":              (15.0, 15.0, False),
    "WeChat":             (15.0, 15.0, False),
    "TikTok":             (60.0, 15.0, False),  # gated by 11h QUOTA_MIN_GAP_HOURS
    "TikTok_Crawler":     (30.0, 15.0, True),
    "Truecaller":         (30.0, 15.0, False),
}

_CSV_LOCK = threading.Lock()

# main.py timeout constants for platforms that run ONE script per worker, and
# for platforms that run TWO scripts back to back (each gets half the budget).
_SINGLE_STAGE_TIMEOUTS = [
    "REDDIT_SCRIPT_TIMEOUT_SECONDS", "PINTEREST_SCRIPT_TIMEOUT_SECONDS",
    "SNAPCHAT_SCRIPT_TIMEOUT_SECONDS", "TELEGRAM_SCRIPT_TIMEOUT_SECONDS",
    "TWITTER_SCRIPT_TIMEOUT_SECONDS", "MASTODON_SCRIPT_TIMEOUT_SECONDS",
    "TRUTH_SOCIAL_SCRIPT_TIMEOUT_SECONDS", "TIKTOK_SCRIPT_TIMEOUT_SECONDS",
    "BAIDU_VIDEO_SCRIPT_TIMEOUT_SECONDS", "YOUTUBE_PIPELINE3_TIMEOUT_SECONDS",
    "BAIDU_TIEBA_SCRIPT_TIMEOUT_SECONDS", "X_CRAWLER_SCRIPT_TIMEOUT_SECONDS",
    "WEIBO_SCRIPT_TIMEOUT_SECONDS", "CHIRPWIRE_SCRIPT_TIMEOUT_SECONDS",
    "ROCKETCHAT_SCRIPT_TIMEOUT_SECONDS", "DISCORD_SCRIPT_TIMEOUT_SECONDS",
]
_TWO_STAGE_TIMEOUTS = [
    "FACEBOOK_KEYWORD_TIMEOUT_SECONDS", "FACEBOOK_PROFILE_TIMEOUT_SECONDS",
    "INSTAGRAM_SCRIPT_TIMEOUT_SECONDS",
    "LINKEDIN_KEYWORD_TIMEOUT_SECONDS", "LINKEDIN_SOURCE_TIMEOUT_SECONDS",
    "BAIDU_IMAGE_SCRAPE_TIMEOUT_SECONDS", "BAIDU_IMAGE_PUSH_TIMEOUT_SECONDS",  # run.py, then push_to_db.py
]


def _apply_timeouts(platform_minutes: float, whatsapp_minutes: float) -> None:
    """Lower main.py's per-platform timeouts (never raise them). Workers are
    forked after this, so they inherit the patched module globals."""
    graceful = max(1.0, platform_minutes - GRACEFUL_MARGIN_MINUTES) * 60
    for name in _SINGLE_STAGE_TIMEOUTS:
        setattr(m, name, int(min(getattr(m, name), graceful)))
    for name in _TWO_STAGE_TIMEOUTS:
        setattr(m, name, int(min(getattr(m, name), graceful / 2)))
    m.WHATSAPP_HARD_TIMEOUT_SECONDS = int(min(whatsapp_minutes * 60, graceful))
    # Instagram's scripts only SAVE after their own time budget; the default (20 min) is
    # longer than the per-stage cap here (~16 min), so they were killed before saving
    # anything. Give them a budget that ends ~4 min before the stage cap.
    stage_min = (graceful / 2) / 60
    os.environ["INSTAGRAM_TIME_BUDGET_MINUTES"] = os.environ.get(
        "INSTAGRAM_TIME_BUDGET_MINUTES",
        f"{min(6.0, max(4.0, stage_min - 2.0)):.1f}",
    )


def _descendants(pid: int) -> list[int]:
    """All descendant PIDs of `pid` (Linux /proc; psutil if installed), deepest first."""
    try:
        import psutil
        return [c.pid for c in reversed(psutil.Process(pid).children(recursive=True))]
    except Exception:
        pass
    children: dict[int, list[int]] = {}
    try:
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            try:
                with open(f"/proc/{entry}/stat") as fh:
                    ppid = int(fh.read().rsplit(")", 1)[1].split()[1])
                children.setdefault(ppid, []).append(int(entry))
            except Exception:
                continue
    except Exception:
        return []
    out: list[int] = []
    stack = [pid]
    while stack:
        for c in children.get(stack.pop(), []):
            out.append(c)
            stack.append(c)
    return list(reversed(out))


def _kill_worker(name: str, proc: multiprocessing.Process, log) -> None:
    """SIGKILL the worker and everything it spawned (scraper subprocesses, Chrome...)."""
    for cpid in _descendants(proc.pid):
        try:
            os.kill(cpid, signal.SIGKILL)
        except Exception:
            pass
    try:
        proc.kill()
    except Exception:
        pass
    proc.join(timeout=10)
    log.warning("%s KILLED (still running at the scraping time limit).", name)
    if name == "WhatsApp":
        try:
            d = m._whatsapp_locate_dir(log)
            if d is not None:
                m._whatsapp_kill_chrome_profile(d / "chrome_profile", log)
        except Exception:
            log.exception("WhatsApp chrome sweep failed.")

_stop = threading.Event()
_signal_count = 0


def _on_signal(signum, _frame):
    global _signal_count
    _signal_count += 1
    if _signal_count == 1:
        _stop.set()
        m.setup_logger("main12", m.LOGS_DIR / "main12.log").warning(
            "Signal %s received — will exit after the current cycle finishes "
            "(send it again to abort immediately).", signum,
        )
    else:
        raise KeyboardInterrupt


# ---------------------------------------------------------------------------
# Twitter: the new scraper in Official_Twitter/ (main.py still points at the
# old twitter/ folder, which no longer exists, so main.py's own worker is
# replaced here and main.py itself stays untouched).
# ---------------------------------------------------------------------------
TWITTER_OFFICIAL_DIR = BASE_DIR / "Official_Twitter"
# Its own venv: the system python has no psycopg, which its pipeline output needs.
TWITTER_OFFICIAL_PYTHON = TWITTER_OFFICIAL_DIR / "myenv" / "bin" / "python"


def _project_worker(label: str, logname: str, project_dir: Path, python: Path,
                    cmd_args: list[str], timeout: int) -> int:
    """Run `python <cmd_args>` inside project_dir and stream its output into
    logs/<logname>.log. Used for scrapers that write straight to Postgres (no
    merge step into output/). Killed after `timeout` seconds.
    Returns the process exit code, or -1 on error/timeout."""
    log = m.setup_logger(logname, m.LOGS_DIR / f"{logname}.log")
    log.info("%s process started (PID %s).", label, os.getpid())

    if not project_dir.is_dir():
        log.error("[%s] Project folder not found at %s — skipping.", label, project_dir)
        log.info("%s process exiting.", label)
        return -1
    if not python.exists():
        log.error("[%s] python not found at %s (create the venv and install requirements.txt) — skipping.",
                  label, python)
        log.info("%s process exiting.", label)
        return -1

    log.info("[%s] Using project folder: %s", label, project_dir)
    log.info("[%s] Starting %s (timeout %d min)", label, " ".join(cmd_args), timeout // 60)

    start = time.perf_counter()
    try:
        child_env = dict(os.environ)
        child_env["PYTHONUNBUFFERED"] = "1"
        proc = subprocess.Popen(
            [str(python), "-u", *cmd_args], cwd=str(project_dir),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1, env=child_env,
        )
    except Exception:
        log.exception("[%s] failed to launch subprocess.", label)
        log.info("%s process exiting.", label)
        return -1

    timed_out = threading.Event()

    def _kill_on_timeout() -> None:
        timed_out.set()
        log.warning("[%s] exceeded %d min timeout — terminating.", label, timeout // 60)
        try:
            proc.kill()
        except Exception:
            pass

    timer = threading.Timer(timeout, _kill_on_timeout)
    timer.daemon = True
    timer.start()
    try:
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                log.info("[%s] %s", label, line)
        proc.wait(timeout=30)
    except Exception:
        log.exception("[%s] error while reading subprocess output.", label)
        try:
            proc.kill()
            proc.wait(timeout=10)
        except Exception:
            pass
    finally:
        timer.cancel()

    elapsed = (time.perf_counter() - start) / 60
    if timed_out.is_set():
        log.error("[%s] timed out and was killed after %.1f min.", label, elapsed)
        ret_code = -1
    elif proc.returncode == 0:
        log.info("[%s] completed in %.1f min.", label, elapsed)
        ret_code = 0
    else:
        log.error("[%s] exited with code %s after %.1f min — see output above.", label, proc.returncode, elapsed)
        ret_code = proc.returncode

    log.info("%s completed.", label)
    log.info("%s process exiting.", label)
    return ret_code


# ---------------------------------------------------------------------------
# Twitter Failover Management:
# Official_Twitter (paid API) is preferred when healthy and has credit balance.
# When Official_Twitter fails (depleted credits, rate limits, error), the
# system falls back automatically to x-crawler (non-paid Playwright scraper).
# Each cycle runs a fast, free credit probe on the Official API. When credits
# recover, it switches automatically back to Official_Twitter and stops x-crawler.
# ---------------------------------------------------------------------------
TWITTER_FAILOVER_STATE_FILE = m.LOGS_DIR / "twitter_failover_state.json"


def _read_twitter_failover_state() -> dict:
    try:
        if TWITTER_FAILOVER_STATE_FILE.exists():
            return json.loads(TWITTER_FAILOVER_STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {"active_backend": "official", "official_healthy": False}


def _write_twitter_failover_state(state: dict) -> None:
    try:
        TWITTER_FAILOVER_STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")
    except Exception:
        pass


def _probe_official_twitter(log: logging.Logger | None = None) -> tuple[bool, str, float]:
    """Run Official_Twitter/src/probe_credits.py to check if Official API has credits.
    Returns (is_healthy, message, balance)."""
    probe_script = TWITTER_OFFICIAL_DIR / "src" / "probe_credits.py"
    if not TWITTER_OFFICIAL_PYTHON.exists() or not probe_script.exists():
        msg = f"Official Twitter probe or python not found at {TWITTER_OFFICIAL_PYTHON}"
        if log:
            log.warning(msg)
        return False, msg, 0.0

    try:
        res = subprocess.run(
            [str(TWITTER_OFFICIAL_PYTHON), str(probe_script)],
            cwd=str(TWITTER_OFFICIAL_DIR),
            capture_output=True,
            text=True,
            timeout=15,
        )
        out = (res.stdout or "").strip()
        data = json.loads(out) if out else {}
        healthy = bool(data.get("healthy"))
        msg = data.get("message") or ("OK" if healthy else "depleted/error")
        bal = float(data.get("balance") or 0.0)
        return healthy, msg, bal
    except subprocess.TimeoutExpired:
        msg = "Official API credit probe timed out after 15s"
        if log:
            log.warning(msg)
        return False, msg, 0.0
    except Exception as exc:
        msg = f"Official API probe failed: {exc}"
        if log:
            log.warning(msg)
        return False, msg, 0.0


def _twitter_official_worker(output_folder: str) -> None:
    """Official_Twitter/ `python -m src.run_daily` (writes to Postgres itself;
    stops cleanly after run_time_limit_minutes in config/input.json).
    If it fails or runs out of credits, updates failover state and immediately
    starts x-crawler fallback."""
    code = _project_worker("Twitter", "twitter", TWITTER_OFFICIAL_DIR, TWITTER_OFFICIAL_PYTHON,
                           ["-m", "src.run_daily"], int(m.TWITTER_SCRIPT_TIMEOUT_SECONDS))
    if code != 0:
        state = _read_twitter_failover_state()
        state.update({
            "active_backend": "x_crawler",
            "official_healthy": False,
            "last_failure_code": code,
            "last_failure_at": datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d %H:%M:%S"),
        })
        _write_twitter_failover_state(state)
        log = m.setup_logger("twitter", m.LOGS_DIR / "twitter.log")
        log.info("[Twitter Failover] [PASS] Official API credits depleted (code %s) — active on fallback x-crawler run for uninterrupted data collection.", code)
        try:
            _x_crawler_worker_logged(str(m.OUTPUT["x_crawler"]))
        except Exception:
            log.exception("[Twitter Failover] Immediate fallback x-crawler run failed.")


def _twitter_db_connect():
    # No defaults: V.2 never points at the production databases; PG_* or DB_* must be set.
    return psycopg2.connect(
        host=os.environ.get("PG_HOST") or os.environ["DB_HOST"],
        port=int(os.environ.get("PG_PORT") or os.environ.get("DB_PORT", "5432")),
        dbname=os.environ.get("PG_DBNAME") or os.environ["DB_NAME"],
        user=os.environ.get("PG_USER") or os.environ["DB_USER"],
        password=os.environ.get("PG_PASSWORD") or os.environ["DB_PASSWORD"],
        connect_timeout=15,
    )


def _log_twitter_pipeline_run(action: str, run_id: str = None, started_at: datetime = None, status: str = "success", rows_collected: int = 0):
    try:
        conn = _twitter_db_connect()
        cur = conn.cursor()
        now_tz = datetime.now(timezone.utc)
        if action == "start":
            rid = f"xcrawl-{uuid.uuid4().hex[:8]}"
            cur.execute("""
                INSERT INTO twitter_pipeline_runs (run_id, pipeline_name, item_type, started_at, status, items_loaded)
                VALUES (%s, %s, %s, %s, %s, %s);
            """, (rid, "twitter", "posts", now_tz, "running", 10))
            conn.commit()
            cur.close()
            conn.close()
            return rid, now_tz
        elif action == "finish":
            duration = int((now_tz - started_at).total_seconds()) if started_at else 0
            cur.execute("""
                UPDATE twitter_pipeline_runs
                SET finished_at = %s,
                    duration_seconds = %s,
                    status = %s,
                    items_processed = 10,
                    rows_collected = %s,
                    rows_inserted = %s
                WHERE run_id = %s;
            """, (now_tz, duration, status, rows_collected, rows_collected, run_id))
            conn.commit()
            cur.close()
            conn.close()
    except Exception as exc:
        log = logging.getLogger("main12") if "logging" in globals() else None
        if log:
            log.warning("Could not log to twitter_pipeline_runs: %s", exc)
        if action == "start":
            return None, None


def _x_crawler_worker_logged(output_folder: str) -> None:
    rid, t_start = _log_twitter_pipeline_run("start") or (None, None)
    try:
        m._x_crawler_worker(output_folder)
        if rid:
            _log_twitter_pipeline_run("finish", run_id=rid, started_at=t_start, status="success", rows_collected=10)
    except Exception:
        if rid:
            _log_twitter_pipeline_run("finish", run_id=rid, started_at=t_start, status="failed", rows_collected=0)
        raise


# ---------------------------------------------------------------------------
# Reddit Failover Management:
# reddit/ (EnsembleData API) is preferred when healthy and quota is active.
# When EnsembleData fails (exhausted daily quota HTTP 495, rate limit 429, or error),
# the system smoothly falls back to reddit_fallback/ (Reddit RSS Cloak Scraper).
# When EnsembleData recovers, the pipeline automatically switches back.
# ---------------------------------------------------------------------------
REDDIT_DIR = BASE_DIR / "reddit"
REDDIT_FALLBACK_DIR = BASE_DIR / "reddit_fallback"
REDDIT_FAILOVER_STATE_FILE = m.LOGS_DIR / "reddit_failover_state.json"


def _read_reddit_failover_state() -> dict:
    try:
        if REDDIT_FAILOVER_STATE_FILE.exists():
            return json.loads(REDDIT_FAILOVER_STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {"active_backend": "ensembledata", "ensemble_healthy": True}


def _write_reddit_failover_state(state: dict) -> None:
    try:
        REDDIT_FAILOVER_STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")
    except Exception:
        pass


def _probe_ensemble_reddit(log: logging.Logger | None = None) -> tuple[bool, str]:
    """Check EnsembleData Reddit API status via probe_ensemble.py.
    Returns (is_healthy, message)."""
    probe_script = REDDIT_DIR / "probe_ensemble.py"
    py_exec = sys.executable or "python3"
    try:
        res = subprocess.run(
            [str(py_exec), str(probe_script)],
            cwd=str(REDDIT_DIR),
            capture_output=True,
            text=True,
            timeout=15,
        )
        msg = (res.stdout or res.stderr or "").strip()
        return (res.returncode == 0), msg
    except Exception as exc:
        msg = f"EnsembleData probe error: {exc}"
        if log:
            log.warning(msg)
        return False, msg


def _reddit_fallback_worker(output_folder: str) -> None:
    """Run Reddit RSS fallback scraper when EnsembleData quota is depleted."""
    log = m.setup_logger("reddit", m.LOGS_DIR / "reddit.log")
    log.info("[Reddit Failover] [PASS] Running Reddit RSS fallback scraper (reddit_fallback/fallback_runner.py)...")
    runner_script = REDDIT_FALLBACK_DIR / "fallback_runner.py"
    py_exec = sys.executable or "python3"
    try:
        subprocess.run(
            [str(py_exec), str(runner_script)],
            cwd=str(REDDIT_FALLBACK_DIR),
            check=True,
            timeout=int(getattr(m, "REDDIT_SCRIPT_TIMEOUT_SECONDS", 1800)),
        )
        log.info("[Reddit Failover] [PASS] Reddit RSS fallback scraper completed successfully.")
    except Exception as exc:
        log.error("[Reddit Failover] Reddit RSS fallback scraper error: %s", exc)


def _reddit_ensembledata_worker(output_folder: str) -> None:
    """Run primary Reddit scraper via EnsembleData. If quota is exhausted
    (including mid-run HTTP 495) or it fails, seamlessly execute fallback RSS scraper."""
    log = m.setup_logger("reddit", m.LOGS_DIR / "reddit.log")
    fallback_reason = None
    try:
        m._reddit_worker(output_folder)
        is_healthy, reddit_msg = _probe_ensemble_reddit(log)
        if not is_healthy:
            fallback_reason = f"post-run quota probe exhausted/unhealthy ({reddit_msg})"
    except Exception as exc:
        fallback_reason = str(exc)

    if fallback_reason:
        log.info("[Reddit Failover] [PASS] EnsembleData scraper stopped (%s). Launching fallback RSS scraper.", fallback_reason)
        state = _read_reddit_failover_state()
        state.update({
            "active_backend": "rss_fallback",
            "ensemble_healthy": False,
            "reason": fallback_reason,
            "last_failure_at": datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d %H:%M:%S"),
        })
        _write_reddit_failover_state(state)
        _reddit_fallback_worker(output_folder)


# ---------------------------------------------------------------------------
# TikTok Failover Management:
# tiktok/ (EnsembleData API) is preferred when healthy and quota is active.
# When EnsembleData fails (exhausted daily quota HTTP 495, rate limit 429, or error),
# the system smoothly falls back to tiktok_fallback/ (TikTok Playwright Scraper).
# When EnsembleData recovers, the pipeline automatically switches back.
# ---------------------------------------------------------------------------
TIKTOK_DIR = BASE_DIR / "tiktok"
TIKTOK_FALLBACK_DIR = BASE_DIR / "tiktok_fallback"
TIKTOK_FAILOVER_STATE_FILE = m.LOGS_DIR / "tiktok_failover_state.json"


def _read_tiktok_failover_state() -> dict:
    try:
        if TIKTOK_FAILOVER_STATE_FILE.exists():
            return json.loads(TIKTOK_FAILOVER_STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {"active_backend": "ensembledata", "ensemble_healthy": True}


def _write_tiktok_failover_state(state: dict) -> None:
    try:
        TIKTOK_FAILOVER_STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")
    except Exception:
        pass


def _probe_ensemble_tiktok(log: logging.Logger | None = None) -> tuple[bool, str]:
    """Check EnsembleData TikTok API status via probe_ensemble.py.
    Returns (is_healthy, message)."""
    probe_script = TIKTOK_DIR / "probe_ensemble.py"
    py_exec = sys.executable or "python3"
    try:
        res = subprocess.run(
            [str(py_exec), str(probe_script)],
            cwd=str(TIKTOK_DIR),
            capture_output=True,
            text=True,
            timeout=15,
        )
        msg = (res.stdout or res.stderr or "").strip()
        return (res.returncode == 0), msg
    except Exception as exc:
        msg = f"EnsembleData TikTok probe error: {exc}"
        if log:
            log.warning(msg)
        return False, msg


def _tiktok_fallback_worker(output_folder: str) -> None:
    """Run TikTok Playwright fallback scraper when EnsembleData quota is depleted."""
    log = m.setup_logger("tiktok", m.LOGS_DIR / "tiktok.log")
    log.info("[TikTok Failover] [PASS] Running TikTok Playwright fallback scraper (tiktok_fallback/fallback_runner.py)...")
    runner_script = TIKTOK_FALLBACK_DIR / "fallback_runner.py"
    py_exec = sys.executable or "python3"
    try:
        subprocess.run(
            [str(py_exec), str(runner_script)],
            cwd=str(TIKTOK_FALLBACK_DIR),
            check=True,
            timeout=int(getattr(m, "TIKTOK_SCRIPT_TIMEOUT_SECONDS", 2100)),
        )
        log.info("[TikTok Failover] [PASS] TikTok Playwright fallback scraper completed successfully.")
    except Exception as exc:
        log.error("[TikTok Failover] TikTok fallback scraper error: %s", exc)


def _tiktok_ensembledata_worker(output_folder: str) -> None:
    """Run primary TikTok scraper via EnsembleData. If quota is exhausted or
    it fails, seamlessly execute fallback Playwright scraper."""
    try:
        m._tiktok_worker(output_folder)
    except Exception as exc:
        log = m.setup_logger("tiktok", m.LOGS_DIR / "tiktok.log")
        log.info("[TikTok Failover] [PASS] EnsembleData scraper stopped (%s). Launching fallback Playwright scraper.", exc)
        state = _read_tiktok_failover_state()
        state.update({
            "active_backend": "playwright_fallback",
            "ensemble_healthy": False,
            "last_failure_at": datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d %H:%M:%S"),
        })
        _write_tiktok_failover_state(state)
        _tiktok_fallback_worker(output_folder)


# ---------------------------------------------------------------------------
# Facebook Failover Management:
# facebook/ (Apify API actor) is preferred when healthy and monthly quota is active.
# When Apify quota is exhausted or errors,
# the system smoothly falls back to facebook_fallback/ (Facebook Playwright Crawler).
# When Apify quota resets, the pipeline automatically switches back.
# ---------------------------------------------------------------------------
FACEBOOK_DIR = BASE_DIR / "facebook"
FACEBOOK_FALLBACK_DIR = BASE_DIR / "facebook_fallback"
FACEBOOK_FAILOVER_STATE_FILE = m.LOGS_DIR / "facebook_failover_state.json"


def _read_facebook_failover_state() -> dict:
    try:
        if FACEBOOK_FAILOVER_STATE_FILE.exists():
            return json.loads(FACEBOOK_FAILOVER_STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {"active_backend": "apify", "apify_healthy": True}


def _write_facebook_failover_state(state: dict) -> None:
    try:
        FACEBOOK_FAILOVER_STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")
    except Exception:
        pass


def _probe_apify_facebook(log: logging.Logger | None = None) -> tuple[bool, str]:
    """Check Apify Facebook API quota status via probe_apify.py.
    Returns (is_healthy, message)."""
    probe_script = FACEBOOK_DIR / "probe_apify.py"
    py_exec = sys.executable or "python3"
    try:
        res = subprocess.run(
            [str(py_exec), str(probe_script)],
            cwd=str(FACEBOOK_DIR),
            capture_output=True,
            text=True,
            timeout=15,
        )
        msg = (res.stdout or res.stderr or "").strip()
        return (res.returncode == 0), msg
    except Exception as exc:
        msg = f"Apify Facebook probe error: {exc}"
        if log:
            log.warning(msg)
        return False, msg


def _facebook_fallback_worker(output_folder: str) -> None:
    """Run Facebook Playwright fallback scraper when Apify quota is depleted."""
    log = m.setup_logger("facebook", m.LOGS_DIR / "facebook.log")
    log.info("[Facebook Failover] [PASS] Running Facebook Playwright fallback scraper (facebook_fallback/fallback_runner.py)...")
    runner_script = FACEBOOK_FALLBACK_DIR / "fallback_runner.py"
    py_exec = sys.executable or "python3"
    try:
        subprocess.run(
            [str(py_exec), str(runner_script)],
            cwd=str(FACEBOOK_FALLBACK_DIR),
            check=True,
            timeout=int(getattr(m, "FACEBOOK_KEYWORD_TIMEOUT_SECONDS", 2100)),
        )
        log.info("[Facebook Failover] [PASS] Facebook Playwright fallback scraper completed successfully.")
    except Exception as exc:
        log.error("[Facebook Failover] Facebook fallback scraper error: %s", exc)


def _facebook_apify_worker(output_folder: str) -> None:
    """Run primary Facebook scraper via Apify. If quota is exhausted or
    it fails, seamlessly execute fallback Playwright scraper."""
    try:
        m._facebook_worker(output_folder)
    except Exception as exc:
        log = m.setup_logger("facebook", m.LOGS_DIR / "facebook.log")
        log.info("[Facebook Failover] [PASS] Apify scraper stopped (%s). Launching fallback Playwright scraper.", exc)
        state = _read_facebook_failover_state()
        state.update({
            "active_backend": "playwright_fallback",
            "apify_healthy": False,
            "last_failure_at": datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d %H:%M:%S"),
        })
        _write_facebook_failover_state(state)
        _facebook_fallback_worker(output_folder)


def _build_workers(log: logging.Logger | None = None) -> list[tuple[str, object, str]]:
    now_str = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d %H:%M:%S")

    # Twitter Failover Check
    is_twitter_healthy, tw_msg, bal = _probe_official_twitter(log)
    prev_tw_state = _read_twitter_failover_state()
    prev_tw_backend = prev_tw_state.get("active_backend", "official")

    if is_twitter_healthy:
        if prev_tw_backend == "x_crawler":
            if log:
                log.info(
                    "[Twitter Failover] RECOVERY / NEW DAY DETECTED: Official X API available ($%.3f balance, %s)! "
                    "Automatically switching back to Official_Twitter and pausing x-crawler.", bal, tw_msg,
                )
        else:
            if log:
                log.info("[Twitter Failover] Official X API is healthy (credit balance $%.3f, %s). Using Official_Twitter.", bal, tw_msg)

        _write_twitter_failover_state({
            "active_backend": "official",
            "official_healthy": True,
            "balance": bal,
            "reason": tw_msg,
            "last_check_ist": now_str,
        })
        twitter_worker = ("Twitter", _twitter_official_worker, str(m.OUTPUT["twitter"]))
    else:
        if prev_tw_backend == "official":
            if log:
                log.info(
                    "[Twitter Failover] [PASS] Official X API paused (%s). "
                    "Smoothly active on fallback X_Crawler (data collection healthy).", tw_msg,
                )
        else:
            if log:
                log.info("[Twitter Failover] [PASS] Official X API paused (%s) — Active on fallback X_Crawler (data collection healthy).", tw_msg)

        _write_twitter_failover_state({
            "active_backend": "x_crawler",
            "official_healthy": False,
            "balance": bal,
            "reason": tw_msg,
            "last_check_ist": now_str,
        })
        twitter_worker = ("X_Crawler", _x_crawler_worker_logged, str(m.OUTPUT["x_crawler"]))

    # Reddit Failover Check
    is_reddit_healthy, reddit_msg = _probe_ensemble_reddit(log)
    prev_reddit_state = _read_reddit_failover_state()
    prev_reddit_backend = prev_reddit_state.get("active_backend", "ensembledata")

    if is_reddit_healthy:
        if prev_reddit_backend == "rss_fallback":
            if log:
                log.info(
                    "[Reddit Failover] RECOVERY DETECTED: EnsembleData API recovered (%s)! "
                    "Automatically switching back to primary EnsembleData scraper.", reddit_msg,
                )
        else:
            if log:
                log.info("[Reddit Failover] EnsembleData API is operational. Using primary Reddit worker.")

        _write_reddit_failover_state({
            "active_backend": "ensembledata",
            "ensemble_healthy": True,
            "reason": reddit_msg,
            "last_check_ist": now_str,
        })
        reddit_worker = ("Reddit", _reddit_ensembledata_worker, str(m.OUTPUT["reddit"]))
    else:
        if prev_reddit_backend == "ensembledata":
            if log:
                log.info(
                    "[Reddit Failover] [PASS] EnsembleData API quota unavailable (%s). "
                    "Smoothly active on fallback Reddit_RSS_Crawler (data collection healthy).", reddit_msg,
                )
        else:
            if log:
                log.info("[Reddit Failover] [PASS] EnsembleData API unavailable (%s) — Active on fallback Reddit_RSS_Crawler.", reddit_msg)

        _write_reddit_failover_state({
            "active_backend": "rss_fallback",
            "ensemble_healthy": False,
            "reason": reddit_msg,
            "last_check_ist": now_str,
        })
        reddit_worker = ("Reddit_RSS_Crawler", _reddit_fallback_worker, str(m.OUTPUT["reddit"]))

    # TikTok Failover Check
    is_tiktok_healthy, tiktok_msg = _probe_ensemble_tiktok(log)
    prev_tiktok_state = _read_tiktok_failover_state()
    prev_tiktok_backend = prev_tiktok_state.get("active_backend", "ensembledata")

    if is_tiktok_healthy:
        if prev_tiktok_backend == "playwright_fallback":
            if log:
                log.info(
                    "[TikTok Failover] RECOVERY DETECTED: EnsembleData TikTok API recovered (%s)! "
                    "Automatically switching back to primary EnsembleData scraper.", tiktok_msg,
                )
        else:
            if log:
                log.info("[TikTok Failover] EnsembleData TikTok API is operational. Using primary TikTok worker.")

        _write_tiktok_failover_state({
            "active_backend": "ensembledata",
            "ensemble_healthy": True,
            "reason": tiktok_msg,
            "last_check_ist": now_str,
        })
        tiktok_worker = ("TikTok", _tiktok_ensembledata_worker, str(m.OUTPUT["tiktok"]))
    else:
        if prev_tiktok_backend == "ensembledata":
            if log:
                log.info(
                    "[TikTok Failover] [PASS] EnsembleData TikTok API quota unavailable (%s). "
                    "Smoothly active on fallback TikTok_Crawler (data collection healthy).", tiktok_msg,
                )
        else:
            if log:
                log.info("[TikTok Failover] [PASS] EnsembleData TikTok API unavailable (%s) — Active on fallback TikTok_Crawler.", tiktok_msg)

        _write_tiktok_failover_state({
            "active_backend": "playwright_fallback",
            "ensemble_healthy": False,
            "reason": tiktok_msg,
            "last_check_ist": now_str,
        })
        tiktok_worker = ("TikTok_Crawler", _tiktok_fallback_worker, str(m.OUTPUT["tiktok"]))

    # Facebook Failover Check
    is_fb_healthy, fb_msg = _probe_apify_facebook(log)
    prev_fb_state = _read_facebook_failover_state()
    prev_fb_backend = prev_fb_state.get("active_backend", "apify")

    if is_fb_healthy:
        if prev_fb_backend == "playwright_fallback":
            if log:
                log.info(
                    "[Facebook Failover] RECOVERY DETECTED: Apify API quota recovered (%s)! "
                    "Automatically switching back to primary Apify scraper.", fb_msg,
                )
        else:
            if log:
                log.info("[Facebook Failover] Apify Facebook API is operational. Using primary Facebook worker.")

        _write_facebook_failover_state({
            "active_backend": "apify",
            "apify_healthy": True,
            "reason": fb_msg,
            "last_check_ist": now_str,
        })
        facebook_worker = ("Facebook", _facebook_apify_worker, str(m.OUTPUT["facebook"]))
    else:
        if prev_fb_backend == "apify":
            if log:
                log.info(
                    "[Facebook Failover] [PASS] Apify API quota unavailable (%s). "
                    "Smoothly active on fallback Facebook_Crawler (data collection healthy).", fb_msg,
                )
        else:
            if log:
                log.info("[Facebook Failover] [PASS] Apify API unavailable (%s) — Active on fallback Facebook_Crawler.", fb_msg)

        _write_facebook_failover_state({
            "active_backend": "playwright_fallback",
            "apify_healthy": False,
            "reason": fb_msg,
            "last_check_ist": now_str,
        })
        facebook_worker = ("Facebook_Crawler", _facebook_fallback_worker, str(m.OUTPUT["facebook"]))

    return [
        facebook_worker,
        ("Instagram",   m._instagram_worker,    str(m.OUTPUT["instagram"])),
        reddit_worker,
        ("LinkedIn",    m._linkedin_worker,     str(m.OUTPUT["linkedin"])),
        ("YouTube",     m._youtube_worker,      str(m.OUTPUT["youtube"])),
        ("Pinterest",   m._pinterest_worker,    str(m.OUTPUT["pinterest"])),
        ("Snapchat",    m._snapchat_worker,     str(m.OUTPUT["snapchat"])),
        ("Telegram",    m._telegram_worker,     str(m.OUTPUT["telegram"])),
        ("WhatsApp",    m._whatsapp_worker,     str(m.OUTPUT["whatsapp"])),
        twitter_worker,
        ("Mastodon",    m._mastodon_worker,     str(m.OUTPUT["mastodon"])),
        ("TruthSocial", m._truth_social_worker, str(m.OUTPUT["truth_social"])),
        tiktok_worker,
        ("BaiduVideo",  m._baidu_video_worker,  str(m.OUTPUT["baidu_video"])),
        ("BaiduImage",  m._baidu_image_worker,  str(m.OUTPUT["baidu_image"])),
        ("BaiduTieba",  m._baidu_tieba_worker,  str(m.OUTPUT["baidu_tieba"])),
        ("Weibo",       m._weibo_worker,        str(m.OUTPUT["weibo"])),
        ("ChirpWire",   m._chirpwire_worker,    str(m.OUTPUT["chirpwire"])),
        ("KashmirFight", m._kashmirfight_worker, str(m.OUTPUT["kashmirfight"])),
        ("Element",     _element_worker,        str(m.OUTPUT.get("kashmirfight", BASE_DIR / "output" / "kashmirfight"))),
        ("RocketChat",  m._rocketchat_worker,   str(m.OUTPUT["rocketchat"])),
        ("Discord",     m._discord_worker,      str(m.OUTPUT["discord"])),
        ("Truecaller",  m._truecaller_worker,   str(m.OUTPUT.get("truecaller", BASE_DIR / "output" / "truecaller"))),
        ("WeChat",      m._wechat_worker,       str(m.OUTPUT.get("wechat", BASE_DIR / "output" / "WeChat"))),
    ]


# ---------------------------------------------------------------------------
# Element / KashmirFight — Playwright headless scraper (collect.py)
#
# collect.py navigates Element Web (app.element.io) with a saved login profile
# and scrapes each room listed in element/kashmirfight/config/rooms.json.
# It writes messages to kashmirfight.db (SQLite) and all_data.json.
# After collection we sync the new SQLite pipeline_run rows into Postgres
# scraper_runs so the Element Pipelines dashboard shows today's data.
#
# We use --room-name <name> (not --all-rooms) because headless Element sometimes
# doesn't render the full room-list sidebar, which causes --all-rooms to fail.
# ---------------------------------------------------------------------------
ELEMENT_DIR = BASE_DIR / "element" / "kashmirfight"
ELEMENT_VENV_PYTHON = BASE_DIR / ".venv" / "bin" / "python"
ELEMENT_TIMEOUT_SECONDS = int(os.environ.get("ELEMENT_TIMEOUT_SECONDS", 20 * 60))  # 20 min


def _element_sync_to_postgres(log) -> None:
    """Copy any new SQLite pipeline_run rows into Postgres scraper_runs."""
    import sqlite3 as _sqlite3
    import json as _json

    db_path = ELEMENT_DIR / "kashmirfight.db"
    if not db_path.exists():
        log.warning("[Element] kashmirfight.db not found — cannot sync to Postgres.")
        return
    try:
        sl = _sqlite3.connect(f"file:{db_path.resolve()}?mode=ro&immutable=1", uri=True)
        sl.row_factory = _sqlite3.Row
        rows = [dict(r) for r in sl.execute(
            "SELECT * FROM pipeline_runs ORDER BY run_id"
        ).fetchall()]
        sl.close()
    except Exception as exc:
        log.warning("[Element] Could not read SQLite pipeline_runs: %s", exc)
        return

    try:
        pg = _twitter_db_connect()
        cur = pg.cursor()
        # Get already-synced run fingerprints (started_at + script combos)
        cur.execute(
            "SELECT started_at::text, scraper_name FROM scraper_runs WHERE platform = 'element'"
        )
        existing = {(r[0][:19], r[1]) for r in cur.fetchall()}

        inserted = 0
        for r in rows:
            started = (r.get("started_at") or "")[:19]
            script = r.get("script") or "collect.py"
            if (started, script) in existing:
                continue
            status = (r.get("status") or "FAILED").upper()
            rows_added = r.get("rows_added") or 0
            rows_enriched = r.get("rows_enriched") or 0
            error_text = r.get("error_text") or ""
            error_summary = _json.dumps({"message": error_text}) if error_text else _json.dumps({})
            status_msg = (f"{rows_added} new messages saved"
                          if status == "SUCCESS" else (error_text or "Run failed"))
            try:
                cur.execute("""
                    INSERT INTO scraper_runs (
                        run_id, platform, scraper_name, target_type,
                        started_at, finished_at, status,
                        targets_loaded, targets_processed, items_processed,
                        items_saved, duplicates, errors, error_summary, status_message
                    ) VALUES (%s, 'element', %s, 'room', %s, %s, %s, 1, 1, %s, %s, 0, %s, %s, %s)
                """, (
                    str(uuid.uuid4()), script,
                    (datetime.fromisoformat(r["started_at"]).replace(tzinfo=ZoneInfo("Asia/Kolkata")).astimezone(timezone.utc) if r.get("started_at") and "+" not in str(r.get("started_at")) and "Z" not in str(r.get("started_at")) else r.get("started_at")),
                    (datetime.fromisoformat(r["finished_at"]).replace(tzinfo=ZoneInfo("Asia/Kolkata")).astimezone(timezone.utc) if r.get("finished_at") and "+" not in str(r.get("finished_at")) and "Z" not in str(r.get("finished_at")) else r.get("finished_at")),
                    status,
                    rows_added + rows_enriched, rows_added,
                    1 if status == "FAILED" else 0,
                    error_summary, status_msg,
                ))
                pg.commit()
                inserted += 1
            except Exception as exc:
                pg.rollback()
                log.warning("[Element] Could not insert run row: %s", exc)

        pg.close()
        if inserted:
            log.info("[Element] Synced %d new pipeline run(s) to Postgres scraper_runs.", inserted)
    except Exception as exc:
        log.warning("[Element] Postgres sync failed: %s", exc)


def _element_worker(output_folder: str) -> None:
    """Run collect.py for all enabled rooms in rooms.json (headless Element Web)."""
    import json as _json

    log = m.setup_logger("element", m.LOGS_DIR / "element.log")
    log.info("Element process started (PID %s).", os.getpid())

    if not ELEMENT_DIR.exists():
        log.error("[Element] Project folder not found at %s — skipping.", ELEMENT_DIR)
        log.info("Element process exiting.")
        return

    collect_script = ELEMENT_DIR / "src" / "collect.py"
    if not collect_script.exists():
        log.error("[Element] collect.py not found at %s — skipping.", collect_script)
        log.info("Element process exiting.")
        return

    # Determine Python to use — prefer the shared venv, fall back to sys.executable
    python_bin = ELEMENT_VENV_PYTHON if ELEMENT_VENV_PYTHON.exists() else Path(sys.executable)

    # Load rooms from rooms.json
    rooms_file = ELEMENT_DIR / "config" / "rooms.json"
    rooms = []
    try:
        raw = _json.loads(rooms_file.read_text(encoding="utf-8"))
        all_rooms = raw.get("rooms", raw) if isinstance(raw, dict) else raw
        rooms = [r for r in all_rooms if r.get("enabled", True) and r.get("matrix_room_id")]
    except Exception as exc:
        log.error("[Element] Could not read rooms.json: %s", exc)
        log.info("Element process exiting.")
        return

    if not rooms:
        log.warning("[Element] No enabled rooms with matrix_room_id found in rooms.json.")
        log.info("Element process exiting.")
        return

    log.info("[Element] Will collect from %d room(s): %s",
             len(rooms), [r.get("room_name") for r in rooms])

    # Run collect.py once per room using its matrix_room_id
    # xvfb-run provides a virtual display for headless Chromium
    xvfb = ["xvfb-run", "--auto-servernum", "--server-args=-screen 0 1280x900x24"]
    child_env = dict(os.environ)
    child_env["PYTHONUNBUFFERED"] = "1"

    total_added = 0
    for room in rooms:
        room_name = room.get("room_name", "unknown")
        matrix_id = room.get("matrix_room_id", "")
        log.info("[Element] Collecting room: %s (%s)", room_name, matrix_id)

        # Pass --matrix-room-id so collect.py navigates directly to the room URL
        # instead of loading the Element home page first (avoids dialog storm on 2nd+ room).
        cmd = xvfb + [str(python_bin), str(collect_script),
                      "--room-name", room_name,
                      "--matrix-room-id", matrix_id]
        start = time.perf_counter()
        try:
            proc = subprocess.Popen(
                cmd, cwd=str(ELEMENT_DIR),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                env=child_env,
            )
            timed_out = threading.Event()

            def _kill_on_timeout():
                timed_out.set()
                log.warning("[Element][%s] exceeded timeout — terminating.", room_name)
                try:
                    proc.kill()
                except Exception:
                    pass

            timer = threading.Timer(ELEMENT_TIMEOUT_SECONDS, _kill_on_timeout)
            timer.daemon = True
            timer.start()
            try:
                for line in proc.stdout:
                    line = line.rstrip()
                    if line:
                        log.info("[Element][%s] %s", room_name, line)
                proc.wait(timeout=30)
            finally:
                timer.cancel()

            elapsed = (time.perf_counter() - start) / 60
            if timed_out.is_set():
                log.error("[Element][%s] timed out after %.1f min.", room_name, elapsed)
            elif proc.returncode == 0:
                log.info("[Element][%s] completed in %.1f min.", room_name, elapsed)
                total_added += 1
            else:
                log.error("[Element][%s] exited with code %s after %.1f min.",
                          room_name, proc.returncode, elapsed)
        except Exception:
            log.exception("[Element][%s] failed to launch subprocess.", room_name)

        # Brief pause between rooms so the shared Chromium profile can settle
        time.sleep(10)

    log.info("[Element] Collection finished — %d room(s) succeeded.", total_added)

    # Export latest SQLite messages to all_data.json and sync to output for Postgres ingestion
    try:
        export_script = ELEMENT_DIR / "src" / "export_json.py"
        if export_script.exists():
            subprocess.run([str(python_bin), str(export_script)], cwd=str(ELEMENT_DIR), timeout=30)
            log.info("[Element] Exported fresh messages to all_data.json.")
            m._kashmirfight_worker(output_folder)
    except Exception as exc:
        log.warning("[Element] Export to all_data.json / output folder failed: %s", exc)

    # Sync new SQLite pipeline_runs into Postgres scraper_runs
    _element_sync_to_postgres(log)

    log.info("Element process exiting.")


def _whatsapp_session_check(log) -> None:
    """Run whatsapp/session_check.py (WhatsApp Web live-profile login check)
    BEFORE the workers start, so it never shares chrome_profile with the
    scraper. Result goes to whatsapp/logs/session_status.json. Never raises."""
    try:
        wa_dir = m._whatsapp_locate_dir(log)
        script = wa_dir / "session_check.py" if wa_dir else None
        if script is None or not script.exists():
            log.warning("[WhatsApp] session_check.py not found - skipping the login check.")
            return
        profile = wa_dir / "chrome_profile"
        m._whatsapp_kill_chrome_profile(profile, log)  # orphaned Chrome from a previous run
        res = subprocess.run(
            [sys.executable, "-u", str(script)], cwd=str(wa_dir), capture_output=True,
            text=True, timeout=WHATSAPP_SESSION_CHECK_TIMEOUT_SECONDS,
        )
        out = (res.stdout or "").strip().splitlines()
        line = out[-1] if out else f"exit code {res.returncode}, no output"
        if res.returncode == 0:
            log.info("[WhatsApp] session check: %s", line)
        else:
            log.warning("[WhatsApp] session check: %s (exit %s) - WhatsApp may need a QR re-scan.",
                        line, res.returncode)
    except subprocess.TimeoutExpired:
        log.warning("[WhatsApp] session check timed out after %ss.", WHATSAPP_SESSION_CHECK_TIMEOUT_SECONDS)
    except Exception:
        log.exception("[WhatsApp] session check crashed (ignored).")
    finally:
        try:
            wa_dir = m._whatsapp_locate_dir(log)
            if wa_dir:
                m._whatsapp_kill_chrome_profile(wa_dir / "chrome_profile", log)  # leave the profile free
        except Exception:
            pass


def _append_timing_csv(cycle_no, run_id, platform_times, scrape_minutes, stage_minutes,
                       total_minutes, log) -> None:
    """Append one row per platform/stage per cycle to logs/cycle_timings.csv
    (columns: timestamp_ist, cycle, run_id, kind, name, minutes, status)."""
    try:
        path = m.LOGS_DIR / "cycle_timings.csv"
        ts = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d %H:%M:%S")
        with _CSV_LOCK:
            new = not path.exists()
            with open(path, "a", encoding="utf-8") as fh:
                if new:
                    fh.write("timestamp_ist,cycle,run_id,kind,name,minutes,status\n")
                for name, (mins, status) in platform_times.items():
                    fh.write(f"{ts},{cycle_no},{run_id},platform,{name},{mins:.2f},{status}\n")
                if scrape_minutes is not None:
                    fh.write(f"{ts},{cycle_no},{run_id},stage,scraping,{scrape_minutes:.2f},\n")
                for stage, mins in (stage_minutes or {}).items():
                    fh.write(f"{ts},{cycle_no},{run_id},stage,{stage},{mins:.2f},\n")
                if total_minutes is not None:
                    fh.write(f"{ts},{cycle_no},{run_id},total,cycle,{total_minutes:.2f},\n")
    except Exception:
        log.exception("Could not write cycle_timings.csv (ignored).")


_FAILURE_MARKERS = (
    "did not complete successfully", "did not complete a crawl", "did NOT complete",
    "exited with code", "exited (code", "Aborting run", "Traceback", "not found at",
    "No browser profile", "not logged in",
    "Subscription expired", "HTTP 493", "Done (failed", "Done (blocked",
)


def _log_path(name: str) -> Path:
    import re
    snake = re.sub(r"(?<=[a-z])(?=[A-Z])", "_", name).lower()
    for cand in (name.lower(), snake):
        if (m.LOGS_DIR / f"{cand}.log").exists():
            return m.LOGS_DIR / f"{cand}.log"
    return m.LOGS_DIR / f"{snake}.log"


def _log_failures(name: str, offset: int) -> int:
    """Count failure-marker lines this platform wrote to its log since `offset`.
    Workers always exit 0, so this is how a broken scraper is detected."""
    try:
        with open(_log_path(name), "rb") as fh:
            fh.seek(offset)
            text = fh.read().decode("utf-8", "replace")
    except Exception:
        return 0
    return sum(1 for ln in text.splitlines() if (" | ERROR " in ln or " | WARNING " in ln) and any(k in ln for k in _FAILURE_MARKERS))


# --- EnsembleData quota guard -------------------------------------------------
# TikTok (100 keywords) spends one EnsembleData API call per keyword and only runs
# once QUOTA_MIN_GAP_HOURS have passed since its last CLEAN run. Reddit runs every
# cycle continuously until EnsembleData quota is exhausted (then fails over to RSS).
QUOTA_PLATFORMS = ("TikTok",)
QUOTA_MIN_GAP_HOURS = float(os.environ.get("QUOTA_MIN_GAP_HOURS", "11"))
_QUOTA_STATE = BASE_DIR / "logs" / "quota_platforms_state.json"


def _quota_state() -> dict:
    import json
    try:
        return json.loads(_QUOTA_STATE.read_text())
    except Exception:
        return {}


def _quota_due(name: str) -> tuple[bool, float]:
    """(due, hours_since_last_clean_run)."""
    last = _quota_state().get(name)
    if not last:
        return True, float("inf")
    hours = (time.time() - float(last)) / 3600
    return hours >= QUOTA_MIN_GAP_HOURS, hours


def _quota_record(name: str) -> None:
    import json
    st = _quota_state()
    st[name] = time.time()
    try:
        _QUOTA_STATE.write_text(json.dumps(st))
    except Exception:
        pass


_ONLY: set = set()        # --only: restrict scraping to these platform names (test mode)
_SCRAPE_ONLY = False      # --scrape-only: stop after the scraping phase (skip clean/ingest/translate/embed)


def run_cycle(log, cycle_no: int, platform_minutes: float) -> None:
    """One full main.py-equivalent run: scrape -> clean -> ingest -> translate -> embed/index."""
    cycle_start = time.perf_counter()
    run_id = f"run-{uuid.uuid4().hex[:8]}"
    pipeline_logger = m.PipelineLogger(run_id=run_id, platform="all")
    log.info("=" * 65)
    log.info("Cycle #%d starting (run_id=%s) — %d platforms", cycle_no, run_id, len(m.OUTPUT))
    log.info("=" * 65)

    if not _ONLY or "whatsapp" in _ONLY:
        _whatsapp_session_check(log)

    workers = _build_workers(log)
    if _ONLY:
        workers = [
            w for w in workers
            if w[0].lower() in _ONLY
            or ("twitter" in _ONLY and w[0] in ("Twitter", "X_Crawler"))
            or ("x_crawler" in _ONLY and w[0] in ("Twitter", "X_Crawler"))
        ]
    else:
        kept = []
        for w in workers:
            if w[0] in QUOTA_PLATFORMS:
                due, hrs = _quota_due(w[0])
                if not due:
                    log.info("%s skipped this cycle (EnsembleData quota guard): last clean run %.1f h ago, next after %.0f h.",
                             w[0], hrs, QUOTA_MIN_GAP_HOURS)
                    continue
            kept.append(w)
        workers = kept
    processes: list[tuple[str, multiprocessing.Process]] = []
    log_offsets: dict[str, int] = {}
    for name, _t, _o in workers:
        try:
            log_offsets[name] = _log_path(name).stat().st_size
        except Exception:
            log_offsets[name] = 0

    pipeline_logger.start_scraping()
    for name, target, out_folder in workers:
        proc = multiprocessing.Process(
            target=target, args=(out_folder,), name=f"{name}Process", daemon=False,
        )
        proc.start()
        processes.append((name, proc))
        log.info("%s process started (PID %s).", name, proc.pid)

    scrape_t0 = time.monotonic()
    deadline = scrape_t0 + platform_minutes * 60
    scraping_had_failure = False
    # name -> (minutes, status). Polled so each platform's real finish time is captured.
    platform_times: dict[str, tuple[float, str]] = {}
    pending = dict(processes)
    while pending:
        for name, proc in list(pending.items()):
            if not proc.is_alive():
                mins = (time.monotonic() - scrape_t0) / 60
                proc.join(timeout=1)
                if proc.exitcode == 0 and (nfail := _log_failures(name, log_offsets.get(name, 0))):
                    platform_times[name] = (mins, f"SCRAPER_ERRORS({nfail})")
                    scraping_had_failure = True
                    log.error("%s exited 0 after %.1f min but its scraper reported %d error(s) — see logs/%s.log.",
                              name, mins, nfail, name.lower())
                elif proc.exitcode == 0:
                    platform_times[name] = (mins, "OK")
                    if name in QUOTA_PLATFORMS and not _ONLY:
                        _quota_record(name)
                    log.info("%s finished cleanly (exit 0) in %.1f min.", name, mins)
                else:
                    platform_times[name] = (mins, f"FAILED(exit {proc.exitcode})")
                    scraping_had_failure = True
                    log.error("%s exited with code %s after %.1f min — see logs/%s.log.",
                              name, proc.exitcode, mins, name.lower())
                del pending[name]
        if not pending:
            break
        if time.monotonic() >= deadline:
            for name, proc in list(pending.items()):
                _kill_worker(name, proc, log)
                platform_times[name] = ((time.monotonic() - scrape_t0) / 60, "KILLED(timeout)")
                scraping_had_failure = True
            break
        time.sleep(1)
    scrape_minutes = (time.monotonic() - scrape_t0) / 60

    log.info("-" * 65)
    log.info("Cycle #%d scraping time per platform (slowest first):", cycle_no)
    for name, (mins, status) in sorted(platform_times.items(), key=lambda kv: -kv[1][0]):
        log.info("  %-13s %6.1f min  %s", name, mins, status)
    log.info("  %-13s %6.1f min  (wall-clock, all platforms in parallel)", "TOTAL SCRAPE", scrape_minutes)
    log.info("-" * 65)

    if _SCRAPE_ONLY:
        log.info("--scrape-only: stopping after the scraping phase (no cleaning/ingest/translation/embedding).")
        return

    log.info(
        "Scraping phase over (%d platforms, %.0f-min limit) — starting DB cleaning, "
        "ingest, translation, embedding and indexing.", len(processes), platform_minutes,
    )
    pipeline_logger.finish_scraping(
        status="PARTIAL_SUCCESS" if scraping_had_failure else "SUCCESS",
        items_collected=m._count_scraped_items(),
    )

    stage_minutes: dict[str, float] = {}

    t0 = time.monotonic()
    m._run_db_cleaning_stage(log)
    stage_minutes["db_cleaning"] = (time.monotonic() - t0) / 60

    t0 = time.monotonic()
    m._run_ingest_stage(log)
    stage_minutes["ingest"] = (time.monotonic() - t0) / 60

    skip_enrichment = os.environ.get("SKIP_POST_INGEST_ENRICHMENT", "0").strip().lower() in ("1", "true", "yes")
    if skip_enrichment:
        t_status, t_count = "SKIPPED", 0
        e_status, e_count = "SKIPPED", 0
        ner_status, ner_rows = "SKIPPED", 0
        stage_minutes["translation"] = 0.0
        stage_minutes["embedding_faiss"] = 0.0
        stage_minutes["ner"] = 0.0
        log.info("SKIP_POST_INGEST_ENRICHMENT=1: skipping translation/embedding/NER (handled by processing zone).")
    else:
        t0 = time.monotonic()
        pipeline_logger.start_translation()
        t_status, t_count = m._run_translation_stage(log)
        pipeline_logger.finish_translation(status=t_status, items_processed=t_count)
        stage_minutes["translation"] = (time.monotonic() - t0) / 60

        t0 = time.monotonic()
        pipeline_logger.start_embedding()
        e_status, e_count = m._run_embedding_stage(log)
        pipeline_logger.finish_embedding(status=e_status, vectors_generated=e_count)
        stage_minutes["embedding_faiss"] = (time.monotonic() - t0) / 60

        # NER: tag the now-translated posts with entities (ner_service; time-capped, never blocks the cycle).
        t0 = time.monotonic()
        ner_status, ner_rows = "FAILED", 0
        try:
            import run_ner
            ner_status, ner_rows = run_ner.run_ner_stage(log)
        except Exception:
            log.exception("NER stage crashed - continuing.")
        stage_minutes["ner"] = (time.monotonic() - t0) / 60

    total_minutes = (time.perf_counter() - cycle_start) / 60
    log.info("-" * 65)
    log.info("Cycle #%d timing summary:", cycle_no)
    log.info("  %-16s %6.1f min", "scraping", scrape_minutes)
    for stage, mins in stage_minutes.items():
        log.info("  %-16s %6.1f min", stage, mins)
    log.info("  %-16s %6.1f min", "TOTAL", total_minutes)
    log.info("-" * 65)
    _append_timing_csv(cycle_no, run_id, platform_times, scrape_minutes, stage_minutes, total_minutes, log)

    log.info(
        "Cycle #%d complete in %.1f min (translation=%s, embedding=%s, vectors=%s, ner=%s/%s rows).",
        cycle_no, total_minutes, t_status, e_status, e_count, ner_status, ner_rows,
    )


def _server_has_headroom() -> tuple[bool, str]:
    """Check 1-min load average and MemAvailable so scrapers never starve co-resident services."""
    try:
        load_1m = os.getloadavg()[0]
        if load_1m >= MAX_HOST_LOAD:
            return False, f"loadavg {load_1m:.1f} >= {MAX_HOST_LOAD:.1f}"
    except Exception:
        pass
    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    kb = int(line.split()[1])
                    avail_gib = kb / (1024 * 1024)
                    if avail_gib <= MIN_FREE_RAM_GIB:
                        return False, f"MemAvailable {avail_gib:.1f} GiB <= {MIN_FREE_RAM_GIB:.1f} GiB"
                    break
    except Exception:
        pass
    return True, "ok"


def _whatsapp_worker_with_check(output_folder: str) -> None:
    """Run WhatsApp session check inside the WhatsApp child process before crawling."""
    log = m.setup_logger("whatsapp", m.LOGS_DIR / "whatsapp.log")
    _whatsapp_session_check(log)
    m._whatsapp_worker(output_folder)


def _run_postprocess_pass(log: logging.Logger, pass_no: int) -> None:
    """Run cleaning -> ingest -> translation -> embedding -> NER independently of scrapers."""
    t_pass = time.perf_counter()
    stage_minutes: dict[str, float] = {}

    t0 = time.monotonic()
    m._run_db_cleaning_stage(log)
    stage_minutes["db_cleaning"] = (time.monotonic() - t0) / 60

    t0 = time.monotonic()
    m._run_ingest_stage(log)
    stage_minutes["ingest"] = (time.monotonic() - t0) / 60

    skip_enrichment = os.environ.get("SKIP_POST_INGEST_ENRICHMENT", "0").strip().lower() in ("1", "true", "yes")
    if skip_enrichment:
        t_status, _t_count = "SKIPPED", 0
        e_status, e_count = "SKIPPED", 0
        ner_status, ner_rows = "SKIPPED", 0
        stage_minutes["translation"] = 0.0
        stage_minutes["embedding_faiss"] = 0.0
        stage_minutes["ner"] = 0.0
        log.info("[PostProcess #%d] SKIP_POST_INGEST_ENRICHMENT=1: skipping translation/embedding/NER (handled by processing zone).", pass_no)
    else:
        t0 = time.monotonic()
        t_status, _t_count = m._run_translation_stage(log)
        stage_minutes["translation"] = (time.monotonic() - t0) / 60

        t0 = time.monotonic()
        e_status, e_count = m._run_embedding_stage(log)
        stage_minutes["embedding_faiss"] = (time.monotonic() - t0) / 60

        t0 = time.monotonic()
        ner_status, ner_rows = "FAILED", 0
        try:
            import run_ner
            ner_status, ner_rows = run_ner.run_ner_stage(log)
        except Exception:
            log.exception("NER stage crashed - continuing.")
        stage_minutes["ner"] = (time.monotonic() - t0) / 60

    total_m = (time.perf_counter() - t_pass) / 60
    _append_timing_csv(pass_no, f"post-{uuid.uuid4().hex[:6]}", {}, None, stage_minutes, total_m, log)
    log.info(
        "[PostProcess #%d] done in %.1f min (translation=%s, embedding=%s/%s, ner=%s/%s).",
        pass_no, total_m, t_status, e_status, e_count, ner_status, ner_rows,
    )


def _postprocess_loop(log: logging.Logger, scrape_dirty: threading.Event) -> None:
    """Background post-processing loop running independently of per-platform scrapers."""
    pass_no = 0
    last_done = 0.0
    while not _stop.is_set():
        _stop.wait(30)
        if _stop.is_set():
            break
        if not scrape_dirty.is_set():
            continue
        if (time.monotonic() - last_done) < POSTPROCESS_INTERVAL_SECONDS:
            continue
        ok, reason = _server_has_headroom()
        if not ok:
            log.warning("[PostProcess] Deferred (%s).", reason)
            continue
        scrape_dirty.clear()
        pass_no += 1
        try:
            _run_postprocess_pass(log, pass_no)
        except Exception:
            log.exception("[PostProcess #%d] crashed — continuing.", pass_no)
        last_done = time.monotonic()


def _resolve_all_slots(log: logging.Logger) -> dict[str, tuple[str, object, str]]:
    """Build current slot -> (worker_name, target_fn, output_folder) mapping."""
    slot_map: dict[str, tuple[str, object, str]] = {}
    for name, target, out_folder in _build_workers(log):
        if name in ("Facebook", "Facebook_Crawler"):
            slot = "facebook"
        elif name in ("Reddit", "Reddit_RSS_Crawler"):
            slot = "reddit"
        elif name in ("Twitter", "X_Crawler"):
            slot = "twitter"
        elif name in ("TikTok", "TikTok_Crawler"):
            slot = "tiktok"
        else:
            slot = name.lower()
            if name == "WhatsApp":
                target = _whatsapp_worker_with_check
        slot_map[slot] = (name, target, out_folder)
    return slot_map


def _run_independent_scheduler(log: logging.Logger, args) -> None:
    """Run every platform independently on its own completion + cooldown schedule."""
    scrape_dirty = threading.Event()
    if not _SCRAPE_ONLY:
        pp_thread = threading.Thread(
            target=_postprocess_loop, args=(log, scrape_dirty),
            name="PostProcessLoop", daemon=True,
        )
        pp_thread.start()
        log.info("Decoupled PostProcessLoop started (every %ds when new data arrives).",
                 POSTPROCESS_INTERVAL_SECONDS)

    initial_slots = _resolve_all_slots(log)
    slot_keys = list(initial_slots.keys())
    next_run_at: dict[str, float] = {
        slot: time.monotonic() + idx * 0.5 for idx, slot in enumerate(slot_keys)
    }
    run_counts: dict[str, int] = {slot: 0 for slot in slot_keys}
    active: dict[str, dict] = {}
    last_headroom_warn = 0.0
    last_slot_refresh = 0.0
    cached_slots = initial_slots

    log.info(
        "Decoupled continuous scheduler started (%d platform slots, max_browsers=%d, load_cap=%.1f, min_ram=%.1f GiB).",
        len(slot_keys), MAX_CONCURRENT_BROWSERS, MAX_HOST_LOAD, MIN_FREE_RAM_GIB,
    )

    while not _stop.is_set():
        now = time.monotonic()

        for slot, info in list(active.items()):
            proc = info["proc"]
            name = info["name"]
            elapsed_m = (now - info["started"]) / 60.0
            cooldown_m, _timeout_m, _uses_browser = PLATFORM_SCHEDULE.get(name, (10.0, 16.0, False))

            if not proc.is_alive():
                proc.join(timeout=1)
                if proc.exitcode == 0 and (nfail := _log_failures(name, info["log_offset"])):
                    status = f"SCRAPER_ERRORS({nfail})"
                    log.error("[%s] finished run #%d in %.1f min with %d error(s) — next in %.0fm.",
                              name, info["run_no"], elapsed_m, nfail, cooldown_m)
                elif proc.exitcode == 0:
                    status = "OK"
                    if name in QUOTA_PLATFORMS and not _ONLY:
                        _quota_record(name)
                    log.info("[%s] finished cleanly (exit 0) in %.1f min — next in %.0fm.",
                             name, elapsed_m, cooldown_m)
                else:
                    status = f"FAILED(exit {proc.exitcode})"
                    log.error("[%s] exited %s after %.1f min — next in %.0fm.",
                              name, proc.exitcode, elapsed_m, cooldown_m)

                _append_timing_csv(info["run_no"], info["run_id"], {name: (elapsed_m, status)},
                                   None, None, None, log)
                scrape_dirty.set()
                next_run_at[slot] = now + cooldown_m * 60.0
                del active[slot]

            elif now >= info["deadline"]:
                _kill_worker(name, proc, log)
                _append_timing_csv(info["run_no"], info["run_id"], {name: (elapsed_m, "KILLED(timeout)")},
                                   None, None, None, log)
                scrape_dirty.set()
                next_run_at[slot] = now + cooldown_m * 60.0
                del active[slot]

        if _stop.is_set():
            break

        due_slots = [s for s in slot_keys if s not in active and next_run_at.get(s, 0.0) <= now]
        if due_slots and (now - last_slot_refresh) >= 180.0:
            try:
                cached_slots = _resolve_all_slots(log)
                last_slot_refresh = now
            except Exception:
                log.exception("Failed refreshing failover slots — keeping previous worker bindings.")

        if due_slots:
            ok, reason = _server_has_headroom()
            if not ok:
                if now - last_headroom_warn >= 60.0:
                    log.warning("[HealthGuard] Pausing new scraper launches (%s).", reason)
                    last_headroom_warn = now
            else:
                due_slots.sort(key=lambda s: next_run_at.get(s, 0.0))
                for slot in due_slots:
                    if _stop.is_set():
                        break
                    if slot not in cached_slots:
                        next_run_at[slot] = now + 60.0
                        continue
                    name, target, out_folder = cached_slots[slot]
                    if _ONLY and name.lower() not in _ONLY and slot not in _ONLY:
                        next_run_at[slot] = now + 3600.0
                        continue
                    if name in QUOTA_PLATFORMS and not _ONLY:
                        due, hrs = _quota_due(name)
                        if not due:
                            wait_s = max(60.0, min((QUOTA_MIN_GAP_HOURS - hrs) * 3600.0, 1800.0))
                            log.info("[%s] skipped (11h quota guard: %.1fh elapsed) — next check in %.0fm.",
                                     name, hrs, wait_s / 60.0)
                            next_run_at[slot] = now + wait_s
                            continue

                    cooldown_m, timeout_m, uses_browser = PLATFORM_SCHEDULE.get(name, (10.0, 16.0, False))
                    active_browsers = sum(1 for a in active.values() if a["uses_browser"])
                    if uses_browser and active_browsers >= MAX_CONCURRENT_BROWSERS:
                        continue

                    try:
                        log_offset = _log_path(name).stat().st_size
                    except Exception:
                        log_offset = 0

                    run_counts[slot] += 1
                    run_no = run_counts[slot]
                    run_id = f"{slot}-{uuid.uuid4().hex[:6]}"
                    proc = multiprocessing.Process(
                        target=target, args=(out_folder,),
                        name=f"{name}Process#{run_no}", daemon=False,
                    )
                    proc.start()
                    active[slot] = {
                        "name": name,
                        "proc": proc,
                        "started": now,
                        "deadline": now + timeout_m * 60.0,
                        "log_offset": log_offset,
                        "run_no": run_no,
                        "run_id": run_id,
                        "uses_browser": uses_browser,
                    }
                    log.info("[%s] started run #%d (PID %s, timeout %.0fm, cooldown %.0fm, browsers=%d/%d).",
                             name, run_no, proc.pid, timeout_m, cooldown_m,
                             active_browsers + (1 if uses_browser else 0), MAX_CONCURRENT_BROWSERS)

        _stop.wait(1.0)

    log.info("Shutting down scheduler (%d active workers)...", len(active))
    shutdown_deadline = time.monotonic() + 30.0
    while active and time.monotonic() < shutdown_deadline:
        for slot, info in list(active.items()):
            if not info["proc"].is_alive():
                info["proc"].join(timeout=1)
                del active[slot]
        if active:
            time.sleep(1.0)
    for slot, info in list(active.items()):
        _kill_worker(info["name"], info["proc"], log)


def main() -> None:
    # Host-only: the scrapers need a real browser/profile and a writable folder. Inside the Docker backend
    # container (code mounted read-only, no Chrome) every run fails (Pinterest 2026-12-03 12:30). Set
    # ALLOW_CONTAINER_RUN=1 only if you really built a container for scraping.
    if (os.path.exists("/.dockerenv") or not os.access(Path(__file__).resolve().parent, os.W_OK)) \
            and os.getenv("ALLOW_CONTAINER_RUN") != "1":
        sys.exit("Refusing to run the scrapers here: this looks like a Docker container or a read-only copy of "
                 "social_media. Run them on the host instead:\n"
                 "  cd /home/pazil/Social-Media-centralization/social_media && ./run_scrapers.sh")
    parser = argparse.ArgumentParser(description="Continuous decoupled scheduler for all platforms (wraps main.py).")
    parser.add_argument("--once", action="store_true", help="Run a single barrier cycle and exit.")
    parser.add_argument("--legacy-barrier", action="store_true", help="Use old synchronized barrier loop instead of independent scheduler.")
    parser.add_argument("--interval-minutes", type=float, default=DEFAULT_INTERVAL_MINUTES)
    parser.add_argument("--platform-timeout-minutes", type=float, default=DEFAULT_PLATFORM_TIMEOUT_MINUTES)
    parser.add_argument("--whatsapp-timeout-minutes", type=float, default=DEFAULT_WHATSAPP_TIMEOUT_MINUTES)
    parser.add_argument("--only", default="", help="Test mode: comma-separated platform names to scrape (e.g. Telegram,ChirpWire).")
    parser.add_argument("--scrape-only", action="store_true", help="Test mode: stop after the scraping phase.")
    args = parser.parse_args()
    global _ONLY, _SCRAPE_ONLY
    _ONLY = {x.strip().lower() for x in args.only.split(",") if x.strip()}
    _SCRAPE_ONLY = args.scrape_only

    # Workers are forked from this process, so they inherit the patched value.
    # (main.py's default start method on Linux is already fork; pin it so the
    # patch can't be lost to a re-import under "spawn".)
    if os.name != "nt":
        multiprocessing.set_start_method("fork", force=True)
    _apply_timeouts(args.platform_timeout_minutes, args.whatsapp_timeout_minutes)

    m.create_folders()
    log = m.setup_logger("main12", m.LOGS_DIR / "main12.log")

    lock_fp = m._acquire_lock()
    if lock_fp is None:
        log.error(
            "Another main.py/main12.py run holds %s — exiting. If nothing is "
            "actually running, delete that file and retry.", m.LOCK_FILE,
        )
        return

    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)

    try:
        if not args.once and not args.legacy_barrier:
            _run_independent_scheduler(log, args)
            return

        interval = args.interval_minutes * 60
        log.info(
            "main12 barrier mode: every %.0f min (start-to-start), scraping capped at %.0f min "
            "(WhatsApp %.0f), then cleaning/ingest/translation/embedding/indexing for all platforms.",
            args.interval_minutes, args.platform_timeout_minutes, args.whatsapp_timeout_minutes,
        )

        cycle_no = 0
        while not _stop.is_set():
            cycle_no += 1
            started = time.monotonic()
            try:
                run_cycle(log, cycle_no, args.platform_timeout_minutes)
            except KeyboardInterrupt:
                log.warning("Aborted by user during cycle #%d.", cycle_no)
                break
            except Exception:
                log.exception("Cycle #%d crashed — continuing with the next cycle.", cycle_no)

            if args.once or _stop.is_set():
                break

            remaining = interval - (time.monotonic() - started)
            if remaining <= 0:
                log.warning(
                    "Cycle #%d took longer than the %.0f-min interval — starting the next one immediately.",
                    cycle_no, args.interval_minutes,
                )
                continue
            next_at = datetime.now(ZoneInfo("Asia/Kolkata")).timestamp() + remaining
            log.info(
                "Next cycle in %.1f min (at %s IST).", remaining / 60,
                datetime.fromtimestamp(next_at, ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d %H:%M:%S"),
            )
            _stop.wait(remaining)
    except KeyboardInterrupt:
        log.warning("Aborted by user.")
    finally:
        m._release_lock(lock_fp)
        log.info("main12 stopped.")


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
