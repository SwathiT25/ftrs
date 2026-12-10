"""SQLite layer + pipeline-run tracking.

  python src/db.py init      create tables from sql/schema.sql
  python src/db.py report    table list, row counts, per-room/user counts
  python src/db.py runs      last pipeline runs
"""
import functools
import json
import logging
import os
import socket
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.environ.get("KF_DB", ROOT / "kashmirfight.db"))
SCHEMA = ROOT / "sql" / "schema.sql"

_current_run = None  # run_id of the running pipeline (None outside tracked scripts)


def connect(path=None):
    conn = sqlite3.connect(str(path or DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db(path=None):
    conn = connect(path)
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    conn.commit()
    return conn


def current_run():
    return _current_run


# ---------------------------------------------------------------- pipeline runs
class _DBLogHandler(logging.Handler):
    def __init__(self, run_id):
        super().__init__(logging.INFO)
        self.run_id = run_id

    def emit(self, record):
        try:
            c = connect()
            c.execute(
                "INSERT INTO pipeline_events(run_id, level, logger, message) VALUES (?,?,?,?)",
                (self.run_id, record.levelname, record.name, self.format(record)[:4000]),
            )
            c.commit(); c.close()
        except Exception:
            pass


def start_run(script, args=None):
    global _current_run
    conn = init_db()
    cur = conn.execute(
        "INSERT INTO pipeline_runs(script, args_json, host) VALUES (?,?,?)",
        (script, json.dumps(args if args is not None else sys.argv[1:], default=str), socket.gethostname()),
    )
    conn.commit(); run_id = cur.lastrowid; conn.close()
    _current_run = run_id
    root = logging.getLogger()
    if root.level == logging.NOTSET or root.level > logging.INFO:
        root.setLevel(logging.INFO)
    root.addHandler(_DBLogHandler(run_id))
    return run_id


def bump(added=0, enriched=0):
    if _current_run is None:
        return
    conn = connect()
    conn.execute(
        "UPDATE pipeline_runs SET rows_added = rows_added + ?, rows_enriched = rows_enriched + ? WHERE run_id = ?",
        (added, enriched, _current_run),
    )
    conn.commit(); conn.close()


def finish_run(status, error=None):
    global _current_run
    if _current_run is None:
        return
    for h in list(logging.getLogger().handlers):
        if isinstance(h, _DBLogHandler):
            logging.getLogger().removeHandler(h)
    conn = connect()
    conn.execute(
        "UPDATE pipeline_runs SET status=?, finished_at=strftime('%Y-%m-%dT%H:%M:%S','now','localtime'), error_text=? WHERE run_id=?",
        (status, error, _current_run),
    )
    conn.commit(); conn.close()
    _current_run = None


def tracked(script):
    """Decorator for a script's main(): records start/end/status in pipeline_runs."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*a, **kw):
            start_run(script)
            try:
                result = fn(*a, **kw)
            except KeyboardInterrupt:
                finish_run("stopped", "KeyboardInterrupt"); raise
            except SystemExit as e:
                finish_run("success" if e.code in (None, 0) else "failed", f"exit {e.code}"); raise
            except BaseException as e:
                finish_run("failed", f"{type(e).__name__}: {e}"); raise
            finish_run("success")
            return result
        return wrapper
    return deco


# ---------------------------------------------------------------- lookups
def get_room_pk(conn, room_name, matrix_room_id):
    if matrix_room_id:
        row = conn.execute("SELECT room_pk, room_name FROM rooms WHERE matrix_room_id=?", (matrix_room_id,)).fetchone()
        if row:
            return row["room_pk"]
        row = conn.execute(
            "SELECT room_pk FROM rooms WHERE matrix_room_id IS NULL AND room_name=?", (room_name,)).fetchone()
        if row:  # complete an id-less room
            conn.execute("UPDATE rooms SET matrix_room_id=? WHERE room_pk=?", (matrix_room_id, row["room_pk"]))
            return row["room_pk"]
        return conn.execute("INSERT INTO rooms(room_name, matrix_room_id) VALUES (?,?)",
                            (room_name or matrix_room_id, matrix_room_id)).lastrowid
    if not room_name:
        return None
    row = conn.execute("SELECT room_pk FROM rooms WHERE room_name=? ORDER BY matrix_room_id IS NULL LIMIT 1",
                       (room_name,)).fetchone()
    if row:
        return row["room_pk"]
    return conn.execute("INSERT INTO rooms(room_name) VALUES (?)", (room_name,)).lastrowid


def get_user_pk(conn, username):
    if not username:
        return None
    conn.execute("INSERT OR IGNORE INTO users(username) VALUES (?)", (username,))
    return conn.execute("SELECT user_pk FROM users WHERE username=?", (username,)).fetchone()[0]


# ---------------------------------------------------------------- CLI
def _report():
    conn = init_db()
    print(f"Database: {DB_PATH}\n")
    for t in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"):
        n = conn.execute(f"SELECT COUNT(*) FROM {t['name']}").fetchone()[0]
        print(f"  {t['name']:<22}{n:>8} rows")
    for title, view in (("Rooms", "v_room_counts"), ("Top users", "v_user_counts LIMIT 10")):
        print(f"\n{title}:")
        for r in conn.execute(f"SELECT * FROM {view}"):
            print("  ", dict(r))


def _runs(limit=15):
    conn = init_db()
    for r in conn.execute("SELECT * FROM v_runs LIMIT ?", (limit,)):
        print(dict(r))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "report"
    if cmd == "init":
        init_db(); print(f"Created tables in {DB_PATH}")
    elif cmd == "runs":
        _runs()
    else:
        _report()