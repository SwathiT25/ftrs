"""SQLite pipeline logger for the KashmirFight archive.

Writes one row per run to pipeline_runs and mirrors log records (INFO and up)
into pipeline_events, so the v_runs view shows status, counts and warnings.

    with PipelineRunLogger(args=vars(args)) as run_log:
        ...
        run_log.add_rows(added, enriched)

Logging never breaks the collector: every DB error is swallowed and printed to stderr.
"""

import json
import logging
import os
import socket
import sqlite3
import sys
import threading
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.getenv("KASHMIR_DB", ROOT / "kashmirfight.db"))

# Same definitions as the archive schema, so the logger works on a fresh file too.
PIPELINE_DDL = """
CREATE TABLE IF NOT EXISTS pipeline_runs (
    run_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    script        TEXT NOT NULL,
    args_json     TEXT,
    status        TEXT NOT NULL DEFAULT 'running'
                  CHECK (status IN ('running','success','failed','stopped')),
    started_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S','now','localtime')),
    finished_at   TEXT,
    rows_added    INTEGER NOT NULL DEFAULT 0,
    rows_enriched INTEGER NOT NULL DEFAULT 0,
    error_text    TEXT,
    host          TEXT
);
CREATE TABLE IF NOT EXISTS pipeline_events (
    event_id  INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id    INTEGER NOT NULL REFERENCES pipeline_runs(run_id) ON DELETE CASCADE,
    ts        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S','now','localtime')),
    level     TEXT NOT NULL,
    logger    TEXT,
    message   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_run ON pipeline_events(run_id);
"""

_SELF = "pipeline_logger"


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _warn(msg):
    print(f"[{_SELF}] {msg}", file=sys.stderr)


class _EventHandler(logging.Handler):
    """Copies log records into pipeline_events for the active run."""

    def __init__(self, owner, level=logging.INFO):
        super().__init__(level)
        self.owner = owner
        self._fmt = logging.Formatter()

    def emit(self, record):
        if record.name == _SELF:                     # avoid feedback loops
            return
        try:
            text = record.getMessage()
            if record.exc_info:
                text += "\n" + self._fmt.formatException(record.exc_info)
            self.owner._write_event(record.levelname, record.name, text)
        except Exception:
            pass


class PipelineRunLogger:
    def __init__(self, script=None, args=None, db_path=DB_PATH, level=logging.INFO):
        self.script = script or Path(sys.argv[0]).name or "unknown"
        self.args = args if args is not None else sys.argv[1:]
        self.db_path = Path(db_path)
        self.level = level
        self.run_id = None
        self.rows_added = 0
        self.rows_enriched = 0
        self._ok_rooms, self._failed_rooms = [], []
        self._conn = None
        self._lock = threading.Lock()
        self._handler = None
        self._finished = False

    # ------------------------------------------------------------ db plumbing
    def _exec(self, sql, params=()):
        if self._conn is None:
            return None
        try:
            with self._lock:
                cur = self._conn.execute(sql, params)
                return cur.lastrowid
        except Exception as exc:
            _warn(f"DB write failed: {exc}")
            return None

    def _write_event(self, level, logger_name, message):
        if self.run_id is None:
            return
        self._exec(
            "INSERT INTO pipeline_events (run_id, ts, level, logger, message) VALUES (?,?,?,?,?)",
            (self.run_id, _now(), level, logger_name, message[:8000]),
        )

    # ------------------------------------------------------------ lifecycle
    def start(self):
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(
                str(self.db_path), timeout=30, check_same_thread=False, isolation_level=None
            )
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.execute("PRAGMA busy_timeout = 30000")
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.executescript(PIPELINE_DDL)
        except Exception as exc:
            _warn(f"Could not open {self.db_path}: {exc}. Run will not be recorded.")
            self._conn = None
            return self

        self.run_id = self._exec(
            "INSERT INTO pipeline_runs (script, args_json, status, started_at, host) "
            "VALUES (?, ?, 'running', ?, ?)",
            (self.script, json.dumps(self.args, default=str, ensure_ascii=False),
             _now(), socket.gethostname()),
        )
        self._handler = _EventHandler(self, self.level)
        logging.getLogger().addHandler(self._handler)
        logging.getLogger(_SELF).info("Run %s started (%s)", self.run_id, self.script)
        return self

    def add_rows(self, added=0, enriched=0):
        """Call after every batch so counts survive a crash."""
        self.rows_added += added
        self.rows_enriched += enriched
        if self.run_id is not None and (added or enriched):
            self._exec(
                "UPDATE pipeline_runs SET rows_added = rows_added + ?, "
                "rows_enriched = rows_enriched + ? WHERE run_id = ?",
                (added, enriched, self.run_id),
            )

    def room_ok(self, room_name, added=0):
        self._ok_rooms.append(room_name)
        self._write_event("INFO", _SELF, f"room ok: {room_name} (+{added} new)")

    def room_failed(self, room_name, error):
        self._failed_rooms.append((room_name, str(error)[:500]))
        self._write_event("ERROR", _SELF, f"room failed: {room_name}: {error}")

    def finish(self, status=None, error_text=None):
        """status: success | failed | stopped. Default is derived from room results."""
        if self._finished:
            return
        self._finished = True
        if status is None:
            if error_text:
                status = "failed"
            elif self._failed_rooms and not self._ok_rooms:
                status = "failed"
            else:
                status = "success"        # some rooms ok; failures listed in error_text
        if not error_text and self._failed_rooms:
            error_text = "; ".join(f"{n}: {e}" for n, e in self._failed_rooms)[:4000]

        logging.getLogger(_SELF).info(
            "Run %s finished: %s | +%d added, %d enriched",
            self.run_id, status, self.rows_added, self.rows_enriched,
        )
        self._write_event("INFO", _SELF,
                          f"finished: {status} | +{self.rows_added} added, "
                          f"{self.rows_enriched} enriched")
        if self.run_id is not None:
            self._exec(
                "UPDATE pipeline_runs SET status=?, finished_at=?, error_text=? WHERE run_id=?",
                (status, _now(), error_text, self.run_id),
            )
        if self._handler:
            logging.getLogger().removeHandler(self._handler)
            self._handler = None
        if self._conn:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    # ------------------------------------------------------------ context manager
    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.finish()
        elif issubclass(exc_type, KeyboardInterrupt):
            self.finish("stopped", "Stopped by user")
        else:
            self.finish("failed", "".join(traceback.format_exception(exc_type, exc, tb))[-4000:])
        return False                      # never swallow the exception