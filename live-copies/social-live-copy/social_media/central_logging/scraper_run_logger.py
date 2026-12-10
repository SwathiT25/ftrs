"""Central pipeline-run + monthly-log writer shared by every scraper.

* Monthly file: <platform_dir>/logs/<platform>_YYYY-MM.log (JSON lines, all runs append).
* PostgreSQL:   scraper_runs, scraper_run_targets, platform_log_files, platform_log_entries.
* Never raises into the scraper. DB down => file logging continues; DB writes are
  skipped for a cool-down so a dead server cannot slow the scrape.
* No lock files. File appends use O_APPEND (retry on transient Windows sharing errors).
  DB log lines are plain INSERTs (no shared hot row); the per-month file-metadata row
  is touched only at run start/finish.
"""
from __future__ import annotations

import json, logging, os, re, signal, sys, threading, time, traceback, uuid, weakref
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

try:                       # file logging must work without a driver
    import psycopg2
    from psycopg2.extras import Json
    psycopg = None
    _PG_EXC = (psycopg2.OperationalError, psycopg2.InterfaceError)
except ImportError:        # pragma: no cover
    psycopg2 = None
    try:
        import psycopg
        from psycopg.types.json import Jsonb as Json
        _PG_EXC = (psycopg.OperationalError, psycopg.InterfaceError)
    except ImportError:
        psycopg = None
        Json = None
        _PG_EXC = ()

PLATFORM_DIRS = {
    "youtube": "YOUTUBE1", "linkedin": "linkedIn", "snapchat": "snapchat",
    "pinterest": "pinterest", "twitter": "Official_Twitter", "reddit": "reddit",
    "facebook": "facebook", "instagram": "instagram", "telegram": "telegram",
    "whatsapp": "whatsapp", "mastodon": "Mastodon_Social", "tiktok": "tiktok",
    "truthsocial": "truth_social", "baidu-video": "BaiduVideo", "baidu-tieba": "BaiduTieba",
    "baidu-image": "BaiduImage", "discord": "discord_scraper", "element": "element",
    "rocketchat": "RocketChat", "rocket-chat": "RocketChat", "weibo": "Weibo", "chirpwire": "ChirpWire",
    "wechat": "WeChat", "truecaller": "Truecaller",
}
_LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
_BAD_STATUS = {"FAILED"}


# ---------------- crash capture ----------------
# Uncaught exceptions and SIGTERM (e.g. a launcher killing a timed-out scraper) must reach the
# monthly file and the DB, and must close the run as FAILED instead of leaving it RUNNING.
_LIVE: "weakref.WeakSet[ScraperRunLogger]" = weakref.WeakSet()
_hooks_installed = False


def _live_runs() -> list:
    return [r for r in list(_LIVE) if not r._finished]


def _install_crash_hooks() -> None:
    global _hooks_installed
    if _hooks_installed:
        return
    _hooks_installed = True
    try:
        prev_hook = sys.excepthook

        def _excepthook(etype, value, tb):
            try:
                text = "".join(traceback.format_exception(etype, value, tb)).rstrip()
                for r in _live_runs():
                    r.log("ERROR", "Unhandled exception\n" + text, logger_name="uncaught")
                    r.finish_run(status="FAILED", error=f"{etype.__name__}: {value}")
            except Exception:
                pass
            prev_hook(etype, value, tb)
        sys.excepthook = _excepthook

        prev_thread_hook = getattr(threading, "excepthook", None)
        if prev_thread_hook is not None:
            def _thread_hook(args):
                try:
                    if args.exc_type is not SystemExit:
                        text = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)).rstrip()
                        for r in _live_runs():
                            r.log("ERROR", f"Unhandled exception in thread {getattr(args.thread, 'name', '?')}\n" + text,
                                  logger_name="uncaught")
                except Exception:
                    pass
                prev_thread_hook(args)
            threading.excepthook = _thread_hook

        if threading.current_thread() is threading.main_thread():
            prev_sig = signal.getsignal(signal.SIGTERM)

            def _on_term(signum, frame):
                try:
                    for r in _live_runs():
                        r.log("ERROR", "Process terminated by SIGTERM (killed or timed out by the launcher)",
                              logger_name="signal")
                        r.finish_run(status="FAILED", error="Terminated by SIGTERM")
                except Exception:
                    pass
                if callable(prev_sig):
                    prev_sig(signum, frame)
                else:
                    signal.signal(signal.SIGTERM, signal.SIG_DFL)
                    os.kill(os.getpid(), signal.SIGTERM)
            if prev_sig in (signal.SIG_DFL, None) or callable(prev_sig):
                signal.signal(signal.SIGTERM, _on_term)
    except Exception:
        pass

# Process-local append coordination only: no .lock files and no OS-level file locks.
# All logger instances targeting the same monthly path share this lock. O_APPEND still
# protects append positioning across processes; this lock prevents same-process line
# interleaving when multiple scraper threads share the monthly file.
_PATH_LOCKS: dict[str, threading.Lock] = {}
_PATH_LOCKS_GUARD = threading.Lock()
_ACTIVE_CENTRAL_LOGGER: ContextVar[object | None] = ContextVar("active_central_logger", default=None)

def _path_lock(path: Path) -> threading.Lock:
    key = os.path.normcase(os.path.abspath(str(path)))
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PATH_LOCKS[key] = lock
        return lock


def _safe(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_.-]+", "_", str(value).strip()).strip("._") or "unknown"


def _env(*names: str, default: Optional[str] = None) -> Optional[str]:
    for n in names:
        v = os.getenv(n)
        if v not in (None, ""):
            return v
    return default


def _month_start(dt: datetime) -> datetime:
    return dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


class ScraperRunLogger:
    """One instance per scraper run."""

    _DB_COOLDOWN = 30.0

    def __init__(self, platform: str, scraper_name: str, *, run_id: Optional[str] = None,
                 logs_root: Optional[str | Path] = None, retention_days: Optional[int] = None,
                 target_type: Optional[str] = None, adopt_existing: bool = False):
        self.platform = _safe(platform.lower())
        self.scraper_name = str(scraper_name)[:160]
        self.target_type = target_type
        self.run_id = str(run_id or uuid.uuid4())
        self.started_at = datetime.now(timezone.utc)
        root = Path(logs_root or os.getenv("SOCIAL_MEDIA_ROOT") or Path(__file__).resolve().parents[1])
        self.log_dir = root / PLATFORM_DIRS.get(self.platform, self.platform) / "logs"
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        self.log_file = self._file_for(self.started_at)
        self.retention_days = int(retention_days or _env("CENTRAL_LOG_RETENTION_DAYS", default="180"))
        self.db_min_level = _LEVELS.get((_env("CENTRAL_LOG_DB_MIN_LEVEL", default="INFO")).upper(), 20)
        self.targets_loaded = self.targets_processed = 0
        self.items_processed = self.items_saved = self.duplicates = self.errors = 0
        self._target_ids: dict[str, int] = {}
        self._target_fail: dict[str, bool] = {}
        self._conn = None
        self._down_until = 0.0
        self._ready_months: set[str] = set()
        self._pending_entries = 0
        self._first_entry: Optional[datetime] = None
        self._db_failed = False
        self._finished = False
        self._adopt = bool(adopt_existing)   # legacy logger owns the scraper_runs row's counters/status
        self._last_msg: tuple = ("", "", 0.0)
        self._lock = threading.RLock()
        self._start_run_row(adopt_existing)
        _LIVE.add(self)
        _install_crash_hooks()
        self.log("INFO", "Pipeline run started",
                 details={"run_id": self.run_id, "target_type": target_type})

    # ---------------- files ----------------
    def _file_for(self, when: datetime) -> Path:
        return self.log_dir / f"{self.platform}_{when:%Y-%m}.log"

    def _write_file(self, level: str, message: str, details: Optional[dict] = None) -> None:
        now = datetime.now(timezone.utc)
        path = self._file_for(now)
        rec = {"timestamp": now.isoformat(), "level": level, "platform": self.platform,
               "scraper": self.scraper_name, "run_id": self.run_id,
               "message": str(message), "details": details or {}}
        data = (json.dumps(rec, ensure_ascii=False, default=str) + "\n").encode("utf-8", "replace")
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0)
        # Never hold a file handle for the life of the run and never create a lock file.
        # Serialize writers to this path only inside this process; independent processes
        # append with O_APPEND and each record is emitted in one write syscall.
        with _path_lock(path):
            for attempt in range(5):
                try:
                    fd = os.open(str(path), flags, 0o640)
                    try:
                        written = os.write(fd, data)
                        if written != len(data):
                            remainder = memoryview(data)[written:]
                            while remainder:
                                n = os.write(fd, remainder)
                                remainder = remainder[n:]
                    finally:
                        os.close(fd)
                    self.log_file = path
                    return
                except OSError:
                    time.sleep(0.02 * (attempt + 1))
        # give up silently: logging must never break a scrape

    # ---------------- database ----------------
    def _connect(self):
        if psycopg2 is None and psycopg is None:
            raise RuntimeError("neither psycopg2 nor psycopg is installed")
        try:  # same shared resolution as target_store (fills DB_* if missing; never overrides)
            import sys as _sys
            _root = str(Path(__file__).resolve().parents[1])
            if _root not in _sys.path:
                _sys.path.insert(0, _root)
            from db_env import ensure_db_env
            ensure_db_env()
        except Exception:
            pass
        user = _env("TARGETS_DB_USER", "DB_USER", "YOUTUBE_DB_USER", "PGUSER")
        pw = _env("TARGETS_DB_PASSWORD", "DB_PASSWORD", "YOUTUBE_DB_PASSWORD", "PGPASSWORD")
        if not user or pw is None:
            raise RuntimeError("DB credentials not set in environment")
        kw = dict(
            host=_env("TARGETS_DB_HOST", "DB_HOST", "YOUTUBE_DB_HOST", "PGHOST", default="localhost"),
            port=int(_env("TARGETS_DB_PORT", "DB_PORT", "YOUTUBE_DB_PORT", "PGPORT", default="5432")),
            dbname=_env("TARGETS_DB_NAME", "DB_NAME", "YOUTUBE_DB_NAME", "PGDATABASE", default="shaktidb_social"),
            user=user, password=pw, connect_timeout=5,
            options="-c statement_timeout=15000 -c lock_timeout=5000",
        )
        if psycopg2 is not None:
            conn = psycopg2.connect(**kw)
            conn.autocommit = True
            return conn
        return psycopg.connect(**kw, autocommit=True)

    def _db(self, sql: str, params: tuple = (), fetch: bool = False):
        """Run one statement. Returns (ok, row)."""
        with self._lock:
            if time.monotonic() < self._down_until:
                return False, None
            for attempt in (1, 2):
                try:
                    if self._conn is None or self._conn.closed:
                        self._conn = self._connect()
                    with self._conn.cursor() as cur:
                        cur.execute(sql, params)
                        row = cur.fetchone() if fetch else None
                    return True, row
                except Exception as exc:
                    try:
                        if self._conn is not None:
                            self._conn.close()
                    except Exception:
                        pass
                    self._conn = None
                    if attempt == 2 or not _PG_EXC or not isinstance(exc, _PG_EXC):
                        self._note_db_failure(exc)
                        return False, None
            return False, None

    def _note_db_failure(self, exc: Exception) -> None:
        self._down_until = time.monotonic() + self._DB_COOLDOWN
        if not self._db_failed:
            self._db_failed = True
            self._write_file("ERROR", f"Central logging DB write failed: {exc}", {"run_id": self.run_id})

    def _ensure_partition(self, when: datetime) -> bool:
        key = f"{when:%Y-%m}"
        if key in self._ready_months:
            return True
        ok, _ = self._db("SELECT ensure_log_partition(%s::date)", (_month_start(when).date(),))
        if ok:
            self._ready_months.add(key)
        return ok

    def _start_run_row(self, adopt_existing: bool) -> None:
        self._ensure_partition(self.started_at)
        # adopt_existing: a legacy logger already inserted this run_id; just enrich it.
        self._db("""INSERT INTO scraper_runs(run_id,platform,scraper_name,target_type,started_at,status,log_file)
                    VALUES (%s,%s,%s,%s,%s,'RUNNING',%s)
                    ON CONFLICT(run_id) DO UPDATE SET log_file=EXCLUDED.log_file""",
                 (self.run_id, self.platform, self.scraper_name, self.target_type,
                  self.started_at, str(self.log_file)))
        self._touch_file_row(0)

    def _touch_file_row(self, added: int) -> None:
        now = datetime.now(timezone.utc)
        self._db("""INSERT INTO platform_log_files(platform,log_month,file_name,file_path,first_entry_at,last_entry_at,entry_count)
                    VALUES (%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT(platform,log_month) DO UPDATE SET
                      last_entry_at=GREATEST(platform_log_files.last_entry_at,EXCLUDED.last_entry_at),
                      first_entry_at=LEAST(COALESCE(platform_log_files.first_entry_at,EXCLUDED.first_entry_at),EXCLUDED.first_entry_at),
                      entry_count=platform_log_files.entry_count+EXCLUDED.entry_count,
                      file_path=EXCLUDED.file_path""",
                 (self.platform, _month_start(now).date(), self.log_file.name, str(self.log_file),
                  self._first_entry or now, now, added))

    # ---------------- logging ----------------
    def log(self, level: str, message: Any, *, details: Optional[dict] = None,
            logger_name: Optional[str] = None, dedupe: bool = False) -> None:
        level = (level or "INFO").upper()
        if level == "WARN":
            level = "WARNING"
        details = dict(details or {})
        if level in ("CRITICAL", "FATAL"):
            # The UI filters on INFO / WARNING / ERROR only: CRITICAL must show up as ERROR.
            details.setdefault("original_level", level)
            level = "ERROR"
        try:
            if dedupe:
                key = (level, str(message))
                if key == self._last_msg[:2] and time.monotonic() - self._last_msg[2] < 1.0:
                    return
                self._last_msg = (key[0], key[1], time.monotonic())
            self._write_file(level, message, details)
            if _LEVELS.get(level, 20) < self.db_min_level:
                return
            now = datetime.now(timezone.utc)
            if self._first_entry is None:
                self._first_entry = now
            if not self._ensure_partition(now):
                return
            ok, _ = self._db(
                """INSERT INTO platform_log_entries(logged_at,platform,scraper_name,run_id,level,message,logger_name,details)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                (now, self.platform, self.scraper_name, self.run_id, level, str(message)[:20000],
                 logger_name or self.scraper_name, Json(details, dumps=lambda o: json.dumps(o, default=str))))
            if ok:
                self._pending_entries += 1
        except Exception:
            pass

    def info(self, m, **kw): self.log("INFO", m, **kw)
    def warning(self, m, **kw): self.log("WARNING", m, **kw)
    def error(self, m, **kw): self.log("ERROR", m, **kw)


    @staticmethod
    def activate_context(logger):
        """Set this logger as the current stdlib-log destination for this context."""
        return _ACTIVE_CENTRAL_LOGGER.set(logger)

    @staticmethod
    def reset_context(token) -> None:
        try:
            _ACTIVE_CENTRAL_LOGGER.reset(token)
        except Exception:
            pass

    def logging_handler(self, level: int = logging.INFO) -> logging.Handler:
        """Attach to an existing std-logging logger so current log calls flow here unchanged."""
        outer = self

        noisy = ("urllib3", "httpx", "httpcore", "asyncio", "selenium", "playwright",
                 "charset_normalizer", "websockets", "hpack", "sqlalchemy.engine")

        class _H(logging.Handler):
            _block = None          # lines of an open ERROR_START ... ERROR_END structured block

            def _flush_block(self, lines):
                friendly = etype = None
                rest = []
                for ln in lines:
                    if ln.startswith("Friendly Message :") and friendly is None:
                        friendly = ln.split(":", 1)[1].strip()
                    elif ln.startswith("Exception Type :") and etype is None:
                        etype = ln.split(":", 1)[1].strip()
                    elif ln != "Traceback:":
                        rest.append(ln)
                head = friendly or etype or "Unknown Error"
                parts = [head] + ([f"Exception Type : {etype}"] if etype else []) + rest
                outer.log("ERROR", "\n".join(parts), logger_name="error_block", dedupe=False)

            def emit(self, record: logging.LogRecord) -> None:
                try:
                    if record.levelno < logging.WARNING and record.name.startswith(noisy):
                        return
                    active = _ACTIVE_CENTRAL_LOGGER.get()
                    # Avoid cross-writing one scraper's root-logger messages into another
                    # scraper's monthly file when runs overlap in threads/tasks.
                    # Worker threads / executors do not inherit the context (active is None):
                    # keep their lines. Only drop lines that belong to ANOTHER active run.
                    if active is not None and active is not outer:
                        return
                    msg = record.getMessage()
                    # Legacy structured error blocks (ERROR_START / Friendly Message / Traceback /
                    # ERROR_END, one log record per line): store them as ONE ERROR entry, like the
                    # log-file parsers show them.
                    if record.levelno >= logging.ERROR:
                        stripped = msg.strip()
                        if self._block is None and stripped == "ERROR_START":
                            self._block = []
                            return
                        if self._block is not None:
                            if stripped == "ERROR_END" or len(self._block) > 400:
                                blk, self._block = self._block, None
                                self._flush_block(blk)
                                if stripped == "ERROR_END":
                                    return
                            else:
                                self._block.append(msg.rstrip())
                                return
                    if record.exc_info and record.exc_info[0] is not None:
                        # logger.exception()/exc_info=True: keep the traceback, as the old log files did.
                        msg += "\n" + "".join(traceback.format_exception(*record.exc_info)).rstrip()
                    elif record.stack_info:
                        msg += "\n" + str(record.stack_info)
                    outer.log(record.levelname, msg, logger_name=record.name, dedupe=True)
                except Exception:
                    pass
        h = _H(level)
        return h

    def attach_to_nonpropagating(self, handler: logging.Handler) -> list:
        """Loggers with propagate=False never reach the root handler (e.g. WhatsApp's own logger):
        attach the handler to each of them so their lines are mirrored too. Returns the loggers."""
        attached = []
        try:
            for lg in list(logging.root.manager.loggerDict.values()):
                if isinstance(lg, logging.Logger) and not lg.propagate and handler not in lg.handlers:
                    lg.addHandler(handler)
                    attached.append(lg)
        except Exception:
            pass
        return attached

    # ---------------- run/target counters ----------------
    def set_targets_loaded(self, count: int) -> None:
        self.targets_loaded = max(0, int(count))
        if not self._adopt:
            self._db("UPDATE scraper_runs SET targets_loaded=%s WHERE run_id=%s", (self.targets_loaded, self.run_id))
        self.log("INFO", "Targets loaded", details={"targets_loaded": self.targets_loaded})

    def target_started(self, target: Any) -> None:
        t = str(target)[:500]
        ok, row = self._db("INSERT INTO scraper_run_targets(run_id,target) VALUES (%s,%s) RETURNING id",
                           (self.run_id, t), fetch=True)
        if ok and row:
            self._target_ids[t] = row[0]
        self.log("INFO", "Target started", details={"target": t})

    def target_finished(self, target: Any, *, status: str = "SUCCESS", items_found: int = 0,
                        items_saved: int = 0, duplicates: int = 0, error: Optional[str] = None) -> None:
        t = str(target)[:500]
        status = (status or "SUCCESS").upper()
        if status not in {"SUCCESS", "PARTIAL", "FAILED", "SKIPPED"}:
            status = "FAILED"
        f, s, d = (max(0, int(x or 0)) for x in (items_found, items_saved, duplicates))
        tid = self._target_ids.pop(t, None)
        if tid:
            self._db("""UPDATE scraper_run_targets SET status=%s,finished_at=now(),items_found=%s,
                        items_saved=%s,duplicates=%s,error_details=%s WHERE id=%s""",
                     (status, f, s, d, error, tid))
        else:   # target_started missed (DB blip) - still record the outcome
            self._db("""INSERT INTO scraper_run_targets(run_id,target,status,finished_at,items_found,items_saved,duplicates,error_details)
                        VALUES (%s,%s,%s,now(),%s,%s,%s,%s)""", (self.run_id, t, status, f, s, d, error))
        if status != "SKIPPED":
            self.targets_processed += 1
        self.items_processed += f
        self.items_saved += s
        self.duplicates += d
        if status == "FAILED":
            self.errors += 1
        self.log("ERROR" if status == "FAILED" else "INFO", "Target finished",
                 details={"target": t, "status": status, "items_found": f, "items_saved": s,
                          "duplicates": d, "error": error})
        if not self._adopt:
            self._db("""UPDATE scraper_runs SET targets_processed=%s,items_processed=%s,items_saved=%s,
                        duplicates=%s,errors=%s WHERE run_id=%s""",
                     (self.targets_processed, self.items_processed, self.items_saved,
                      self.duplicates, self.errors, self.run_id))

    def add_items(self, found: int = 0, saved: int = 0, duplicates: int = 0, errors: int = 0) -> None:
        """For scrapers with no per-target loop: bump run-level counters directly."""
        self.items_processed += max(0, int(found))
        self.items_saved += max(0, int(saved))
        self.duplicates += max(0, int(duplicates))
        self.errors += max(0, int(errors))

    def set_counters(self, *, targets_loaded=None, targets_processed=None, items_processed=None,
                     items_saved=None, duplicates=None, errors=None) -> None:
        """Absolute counters (used when mirroring a legacy logger's totals)."""
        for name, val in (("targets_loaded", targets_loaded), ("targets_processed", targets_processed),
                          ("items_processed", items_processed), ("items_saved", items_saved),
                          ("duplicates", duplicates), ("errors", errors)):
            if val is not None:
                setattr(self, name, max(0, int(val)))

    def finish_run(self, *, status: Optional[str] = None, error: Optional[str] = None,
                   message: Optional[str] = None) -> str:
        if self._finished:
            return status or "SUCCESS"
        self._finished = True
        _LIVE.discard(self)
        if error:
            self.errors += 1
        if status:
            status = status.upper()
        else:
            if error and self.targets_processed == 0:
                status = "FAILED"
            elif self.errors:
                status = "FAILED" if (self.targets_processed and self.errors >= self.targets_processed) else "PARTIAL"
            else:
                status = "SUCCESS"
        if status not in {"SUCCESS", "PARTIAL", "FAILED", "SKIPPED"}:
            status = "FAILED"
        # Existing installations may declare error_summary NOT NULL. JSON {} is a valid
        # empty summary; SQL NULL would make finalization fail and leave RUNNING rows.
        summary = {"error": error} if error else {}
        if not self._adopt:
          self._db("""UPDATE scraper_runs SET finished_at=now(),status=%s,targets_loaded=%s,targets_processed=%s,
                    items_processed=%s,items_saved=%s,duplicates=%s,errors=%s,error_summary=%s,
                    status_message=COALESCE(%s,status_message),log_file=%s WHERE run_id=%s""",
                   (status, self.targets_loaded, self.targets_processed, self.items_processed,
                    self.items_saved, self.duplicates, self.errors,
                    (Json(summary) if Json is not None else json.dumps(summary)),
                    message or error, str(self.log_file), self.run_id))
        self.log("ERROR" if status == "FAILED" else "INFO", "Pipeline run finished",
                 details={"status": status, "targets_loaded": self.targets_loaded,
                          "targets_processed": self.targets_processed, "items_processed": self.items_processed,
                          "items_saved": self.items_saved, "duplicates": self.duplicates,
                          "errors": self.errors, "error": error})
        self._touch_file_row(self._pending_entries)
        self._pending_entries = 0
        self._db("SELECT prune_central_pipeline_logs(%s)", (self.retention_days,))
        self._db("SELECT close_stale_scraper_runs(12)")
        self._prune_monthly_files()
        self.close()
        return status

    def _prune_monthly_files(self) -> None:
        """Remove whole monthly files only when the entire month is outside retention."""
        try:
            from datetime import timedelta
            cutoff = datetime.now(timezone.utc) - timedelta(days=max(1, self.retention_days))
            if not self.log_dir.exists():
                return
            prefix = f"{self.platform}_"
            for path in self.log_dir.glob(f"{prefix}????-??.log"):
                try:
                    month_text = path.stem[len(prefix):]
                    month_start = datetime.strptime(month_text, "%Y-%m").replace(tzinfo=timezone.utc)
                    if month_start.month == 12:
                        next_month = month_start.replace(year=month_start.year + 1, month=1)
                    else:
                        next_month = month_start.replace(month=month_start.month + 1)
                    # Keep the whole month if any part of it is still within the retention window.
                    if next_month <= cutoff:
                        path.unlink(missing_ok=True)
                except (OSError, ValueError):
                    continue
        except Exception:
            # Retention must never interrupt a scraper run.
            pass

    def close(self) -> None:
        with self._lock:
            try:
                if self._conn is not None:
                    self._conn.close()
            except Exception:
                pass
            self._conn = None

    def __enter__(self): return self

    def __exit__(self, exc_type, exc, tb):
        if exc is not None:
            self.finish_run(status="FAILED", error=f"{type(exc).__name__}: {exc}")
        else:
            self.finish_run()
        return False
