"""Run ledger (SQLite for v1.0; Postgres `ops.*` in the landing DB from v1.1). Same shape as the
SICD kit's `runs`/`controls`, plus the egress profile and write mode of each run."""
from __future__ import annotations
import sqlite3, threading
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs(
  run_id INTEGER PRIMARY KEY AUTOINCREMENT, feed TEXT NOT NULL, status TEXT NOT NULL,
  started_at TEXT NOT NULL, finished_at TEXT, exit_code INTEGER, error TEXT,
  write_mode TEXT, egress_profile TEXT, trigger TEXT);
CREATE INDEX IF NOT EXISTS runs_feed_started ON runs(feed, started_at);
CREATE TABLE IF NOT EXISTS controls(feed TEXT PRIMARY KEY, paused INTEGER NOT NULL DEFAULT 0,
  run_now INTEGER NOT NULL DEFAULT 0);
"""

def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

class Ledger:
    def __init__(self, path: str):
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(SCHEMA)
            # a process that died mid-run leaves 'running' rows: close them honestly
            self._db.execute("UPDATE runs SET status='abandoned', finished_at=? WHERE status='running'", (now(),))

    def start(self, feed: str, mode: str, profile: str, trigger: str) -> int:
        with self._lock:
            return self._db.execute("INSERT INTO runs(feed,status,started_at,write_mode,egress_profile,trigger) "
                                    "VALUES(?,?,?,?,?,?)", (feed, "running", now(), mode, profile, trigger)).lastrowid

    def finish(self, run_id: int, status: str, exit_code: int | None, error: str | None = None) -> None:
        with self._lock:
            self._db.execute("UPDATE runs SET status=?,finished_at=?,exit_code=?,error=? WHERE run_id=?",
                             (status, now(), exit_code, (error or "")[:2000] or None, run_id))

    def last(self, feed: str, status: str | None = None) -> dict | None:
        q = "SELECT run_id,status,started_at,finished_at,exit_code,error FROM runs WHERE feed=?"
        args: list = [feed]
        if status:
            q += " AND status=?"; args.append(status)
        with self._lock:
            r = self._db.execute(q + " ORDER BY run_id DESC LIMIT 1", args).fetchone()
        return dict(zip(["run_id", "status", "started_at", "finished_at", "exit_code", "error"], r)) if r else None

    def recent(self, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT run_id,feed,status,started_at,finished_at,exit_code,trigger FROM runs "
                                    "ORDER BY run_id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(zip(["run_id", "feed", "status", "started_at", "finished_at", "exit_code", "trigger"], r)) for r in rows]

    def counts(self) -> dict[tuple[str, str], int]:
        with self._lock:
            return {(f, s): n for f, s, n in self._db.execute("SELECT feed,status,count(*) FROM runs GROUP BY 1,2")}

    def control(self, feed: str) -> tuple[bool, bool]:
        with self._lock:
            r = self._db.execute("SELECT paused,run_now FROM controls WHERE feed=?", (feed,)).fetchone()
        return (bool(r[0]), bool(r[1])) if r else (False, False)

    def set_control(self, feed: str, paused: bool | None = None, run_now: bool | None = None) -> None:
        p, rn = self.control(feed)
        p = p if paused is None else paused
        rn = rn if run_now is None else run_now
        with self._lock:
            self._db.execute("INSERT INTO controls(feed,paused,run_now) VALUES(?,?,?) ON CONFLICT(feed) DO UPDATE "
                             "SET paused=excluded.paused, run_now=excluded.run_now", (feed, int(p), int(rn)))
