"""Run ledger (SQLite). One row per run; delivered-unit keys make a re-run of a window idempotent; failures go to dead letters."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

_SCHEMA = Path(__file__).resolve().parents[1] / "migrations" / "001_run_ledger.sql"      # shipped inside the package, so an installed image finds it


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class Ledger:
    def __init__(self, path: str):
        self.path = path
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA.read_text(encoding="utf-8"))
        self._conn.execute("CREATE TABLE IF NOT EXISTS schedules (feed TEXT PRIMARY KEY, spec TEXT NOT NULL, updated_at TEXT NOT NULL, updated_by TEXT)")
        for ddl in ("ALTER TABLE controls ADD COLUMN run_hours REAL", "ALTER TABLE controls ADD COLUMN run_quiet INTEGER NOT NULL DEFAULT 0",
                    "ALTER TABLE runs ADD COLUMN cancel_requested INTEGER NOT NULL DEFAULT 0", "ALTER TABLE runs ADD COLUMN progress TEXT", "ALTER TABLE runs ADD COLUMN progress_pct REAL", "ALTER TABLE runs ADD COLUMN stage TEXT"):
            try:                                   # older ledgers get the two columns once
                self._conn.execute(ddl)
            except sqlite3.OperationalError:
                pass

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            yield self._conn

    # --- runs
    def start_run(self, feed: str, window: "tuple[Optional[str], Optional[str]]" = (None, None)) -> int:
        with self._tx() as c:
            cur = c.execute("INSERT INTO runs(feed, window_start, window_end, status, started_at) VALUES (?,?,?,?,?)",
                            (feed, window[0], window[1], "running", _now()))
            return int(cur.lastrowid)

    def finish_run(self, run_id: int, status: str, rows_in: int = 0, rows_out: int = 0, error: Optional[str] = None,
                   stages: Optional[list[dict[str, Any]]] = None) -> None:
        with self._tx() as c:
            c.execute("UPDATE runs SET status=?, finished_at=?, rows_in=?, rows_out=?, error=?, stages_json=? WHERE run_id=?",
                      (status, _now(), rows_in, rows_out, error, json.dumps(stages or []), run_id))
            c.execute("UPDATE requests SET status='done' WHERE run_id=? AND status='running'", (run_id,))

    def set_progress(self, run_id: int, text: Optional[str] = None, pct: Optional[float] = None, stage: Optional[str] = None) -> None:
        """What a long run is doing right now, how far along it is (0-100) and in which step: shown live on the OSM operations page so a slow run can be told from a stuck one."""
        sets, args = [], []
        if text is not None:
            sets.append("progress=?"); args.append(text[:200])
        if pct is not None:
            sets.append("progress_pct=MAX(COALESCE(progress_pct,0), ?)"); args.append(max(0.0, min(100.0, float(pct))))      # never goes backwards
        if stage is not None:
            sets.append("stage=?"); args.append(stage)
        if sets:
            with self._tx() as c:
                c.execute(f"UPDATE runs SET {', '.join(sets)} WHERE run_id=? AND status='running'", (*args, run_id))

    def runs(self, feed: Optional[str] = None, limit: int = 50) -> list[dict[str, Any]]:
        q, a = "SELECT * FROM runs", []
        if feed:
            q += " WHERE feed=?"; a.append(feed)
        q += " ORDER BY run_id DESC LIMIT ?"; a.append(limit)
        with self._tx() as c:
            return [dict(r) | {"stages": json.loads(r["stages_json"])} for r in c.execute(q, a)]

    def fail_orphans(self, feed: str) -> int:
        """Runs still marked `running` when the feed's process starts were cut off by a restart: end them as `interrupted` (with the reason) so they do not look alive for ever."""
        with self._tx() as c:
            ids = [r["run_id"] for r in c.execute("SELECT run_id FROM runs WHERE feed=? AND status='running'", (feed,))]
            for rid in ids:
                c.execute("UPDATE runs SET status='interrupted', finished_at=?, error='interrupted by a restart' WHERE run_id=?", (_now(), rid))
                c.execute("UPDATE requests SET status='done' WHERE run_id=? AND status='running'", (rid,))
            c.execute("UPDATE requests SET status='cancelled' WHERE feed=? AND status='running' AND run_id IS NULL", (feed,))
            return len(ids)

    def resume_interrupted(self, feed: str, max_in_a_row: int = 4) -> "Optional[int]":
        """If the feed's latest run was cut off (a restart), queue it again with the same options so the pipeline heals itself at once instead of waiting for tomorrow.
        Gives up after `max_in_a_row` cut-offs in a row (a run that is killed every time must not loop). Returns the new request id, or None."""
        with self._tx() as c:
            rows = c.execute("SELECT run_id, status FROM runs WHERE feed=? ORDER BY run_id DESC LIMIT ?", (feed, max_in_a_row)).fetchall()
            if not rows or rows[0]["status"] != "interrupted" or (len(rows) >= max_in_a_row and all(r["status"] == "interrupted" for r in rows)):
                return None
            req = c.execute("SELECT options_json FROM requests WHERE run_id=? ORDER BY request_id DESC LIMIT 1", (rows[0]["run_id"],)).fetchone()
            opts = json.loads(req["options_json"] or "{}") if req else {}
            if c.execute("SELECT 1 FROM requests WHERE feed=? AND status IN ('queued','running')", (feed,)).fetchone():
                return None
            opts["resume_of"] = rows[0]["run_id"]
            cur = c.execute("INSERT INTO requests(feed, options_json, status, requested_at, requested_by) VALUES (?,?,?,?,?)",
                            (feed, json.dumps(opts, default=str), "queued", _now(), "auto-resume"))
            return int(cur.lastrowid)

    def failure_streak(self, feed: str) -> "tuple[int, Optional[str]]":
        """(how many runs in a row ended failed/interrupted, when the last one ended). `cancelled` and `idle` neither extend nor end it."""
        with self._tx() as c:
            n, when = 0, None
            for r in c.execute("SELECT status, finished_at FROM runs WHERE feed=? AND status!='running' ORDER BY run_id DESC LIMIT 20", (feed,)):
                if r["status"] in ("failed", "interrupted"):
                    n += 1; when = when or r["finished_at"]
                elif r["status"] in ("cancelled", "idle"):
                    continue
                else:
                    break
            return n, when

    def last_finished(self, feed: str) -> Optional[str]:
        """When this feed's latest run ended, whatever its outcome (a restart must not make a feed run again at once)."""
        with self._tx() as c:
            r = c.execute("SELECT finished_at FROM runs WHERE feed=? AND finished_at IS NOT NULL ORDER BY run_id DESC LIMIT 1", (feed,)).fetchone()
            return r["finished_at"] if r else None

    def last_success(self, feed: str) -> Optional[str]:
        with self._tx() as c:
            r = c.execute("SELECT finished_at FROM runs WHERE feed=? AND status IN ('ok','partial') ORDER BY run_id DESC LIMIT 1", (feed,)).fetchone()
            return r["finished_at"] if r else None

    # --- idempotency
    def is_delivered(self, feed: str, unit_key: str) -> bool:
        with self._tx() as c:
            return c.execute("SELECT 1 FROM delivered_units WHERE feed=? AND unit_key=?", (feed, unit_key)).fetchone() is not None

    def mark_delivered(self, feed: str, unit_key: str, run_id: int) -> None:
        with self._tx() as c:
            c.execute("INSERT OR IGNORE INTO delivered_units(feed, unit_key, run_id, delivered_at) VALUES (?,?,?,?)", (feed, unit_key, run_id, _now()))

    # --- dead letters
    def dead_letter(self, feed: str, unit_key: str, payload: Any, error: str, attempts: int) -> None:
        with self._tx() as c:
            c.execute("INSERT INTO dead_letters(feed, unit_key, payload_json, error, attempts, created_at) VALUES (?,?,?,?,?,?)",
                      (feed, unit_key, json.dumps(payload, default=str), error[:2000], attempts, _now()))

    def dead_letters(self, feed: Optional[str] = None, include_resolved: bool = False) -> list[dict[str, Any]]:
        q, a = "SELECT * FROM dead_letters WHERE 1=1", []
        if feed:
            q += " AND feed=?"; a.append(feed)
        if not include_resolved:
            q += " AND resolved_at IS NULL"
        with self._tx() as c:
            return [dict(r) for r in c.execute(q + " ORDER BY id", a)]

    def dead_letter_by_id(self, dl_id: int) -> "Optional[dict[str, Any]]":
        with self._tx() as c:
            r = c.execute("SELECT * FROM dead_letters WHERE id=?", (dl_id,)).fetchone()
            return dict(r) if r else None

    def resolve_dead_letter(self, dl_id: int) -> None:
        with self._tx() as c:
            c.execute("UPDATE dead_letters SET resolved_at=? WHERE id=?", (_now(), dl_id))

    # --- operator controls
    def set_paused(self, feed: str, paused: bool) -> None:
        with self._tx() as c:
            c.execute("INSERT INTO controls(feed, paused) VALUES (?,?) ON CONFLICT(feed) DO UPDATE SET paused=excluded.paused", (feed, int(paused)))

    # --- trigger requests (what a caller polls)
    def create_request(self, feed: str, options: "Optional[dict[str, Any]]" = None, by: str = "") -> "tuple[dict[str, Any], bool]":
        """Queue a run. A feed runs one at a time: while one is queued or running, that one is returned (`already=True`) and nothing new is queued.
        A run for named areas (`area_ids`, a newly added area loading its own history) is different: it joins a queued targeted request, or waits behind the running one,
        so a second area added a moment later is never dropped."""
        opts = dict(options or {})
        with self._tx() as c:
            if opts.get("area_ids"):
                q = c.execute("SELECT * FROM requests WHERE feed=? AND status='queued' ORDER BY request_id", (feed,)).fetchall()
                for r in q:
                    have = json.loads(r["options_json"] or "{}")
                    if have.get("area_ids"):
                        have["area_ids"] = sorted(set(have["area_ids"]) | set(opts["area_ids"]))
                        have["hours"] = max(float(have.get("hours") or 0), float(opts.get("hours") or 0)) or None
                        have = {k: v for k, v in have.items() if v is not None}
                        c.execute("UPDATE requests SET options_json=? WHERE request_id=?", (json.dumps(have, default=str), r["request_id"]))
                        return self._req(c.execute("SELECT * FROM requests WHERE request_id=?", (r["request_id"],)).fetchone()), True
                if not q:                                   # nothing queued: add one behind whatever is running
                    cur = c.execute("INSERT INTO requests(feed, options_json, status, requested_at, requested_by) VALUES (?,?,?,?,?)", (feed, json.dumps(opts, default=str), "queued", _now(), by or None))
                    return self._req(c.execute("SELECT * FROM requests WHERE request_id=?", (cur.lastrowid,)).fetchone()), False
            r = c.execute("SELECT * FROM requests WHERE feed=? AND status IN ('queued','running') ORDER BY request_id LIMIT 1", (feed,)).fetchone()
            if r:
                return self._req(r), True
            cur = c.execute("INSERT INTO requests(feed, options_json, status, requested_at, requested_by) VALUES (?,?,?,?,?)",
                            (feed, json.dumps(opts, default=str), "queued", _now(), by or None))
            return self._req(c.execute("SELECT * FROM requests WHERE request_id=?", (cur.lastrowid,)).fetchone()), False

    @staticmethod
    def _req(r: "sqlite3.Row") -> "dict[str, Any]":
        d = dict(r)
        d["options"] = json.loads(d.pop("options_json") or "{}")
        return d

    def request(self, request_id: int) -> "Optional[dict[str, Any]]":
        with self._tx() as c:
            r = c.execute("SELECT * FROM requests WHERE request_id=?", (request_id,)).fetchone()
            return self._req(r) if r else None

    def take_request(self, feed: str) -> "Optional[dict[str, Any]]":
        """The oldest queued request of this feed becomes `running` (called by the feed's own loop)."""
        with self._tx() as c:
            r = c.execute("SELECT * FROM requests WHERE feed=? AND status='queued' ORDER BY request_id LIMIT 1", (feed,)).fetchone()
            if not r:
                return None
            c.execute("UPDATE requests SET status='running', taken_at=? WHERE request_id=?", (_now(), r["request_id"]))
            return self._req(r)

    def link_request(self, request_id: int, run_id: int) -> None:
        with self._tx() as c:
            c.execute("UPDATE requests SET run_id=? WHERE request_id=?", (run_id, request_id))

    def cancel_request(self, request_id: int) -> str:
        """queued -> cancelled at once; running -> the run is asked to stop between steps. Returns what happened."""
        with self._tx() as c:
            r = c.execute("SELECT * FROM requests WHERE request_id=?", (request_id,)).fetchone()
            if not r:
                return "unknown"
            if r["status"] == "queued":
                c.execute("UPDATE requests SET status='cancelled' WHERE request_id=?", (request_id,))
                return "cancelled"
            if r["status"] == "running" and r["run_id"]:
                c.execute("UPDATE runs SET cancel_requested=1 WHERE run_id=? AND status='running'", (r["run_id"],))
                return "stopping"
            return r["status"]

    def cancel_run(self, run_id: int) -> str:
        with self._tx() as c:
            r = c.execute("SELECT status FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if not r:
                return "unknown"
            if r["status"] != "running":
                return r["status"]
            c.execute("UPDATE runs SET cancel_requested=1 WHERE run_id=?", (run_id,))
            return "stopping"

    def is_cancel_requested(self, run_id: int) -> bool:
        with self._tx() as c:
            r = c.execute("SELECT cancel_requested FROM runs WHERE run_id=?", (run_id,)).fetchone()
            return bool(r and r["cancel_requested"])

    def run(self, run_id: int) -> "Optional[dict[str, Any]]":
        with self._tx() as c:
            r = c.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
            return (dict(r) | {"stages": json.loads(r["stages_json"])}) if r else None

    def requests(self, feed: Optional[str] = None, limit: int = 50) -> "list[dict[str, Any]]":
        q, a = "SELECT * FROM requests", []
        if feed:
            q += " WHERE feed=?"; a.append(feed)
        with self._tx() as c:
            return [self._req(r) for r in c.execute(q + " ORDER BY request_id DESC LIMIT ?", a + [limit])]

    # --- compatibility with the first control API: "run now" = a request with these options
    def request_run_now(self, feed: str, hours: Optional[float] = None, quiet: bool = False) -> None:
        opts: dict[str, Any] = {"quiet": bool(quiet)}
        if hours:
            opts["hours"] = hours
        self.create_request(feed, opts)

    def take_run_request(self, feed: str) -> "Optional[dict[str, Any]]":
        r = self.take_request(feed)
        if not r:
            return None
        o = r["options"]
        return {"hours": o.get("hours"), "quiet": bool(o.get("quiet")), "request_id": r["request_id"], "options": o}

    def take_run_now(self, feed: str) -> bool:
        return self.take_run_request(feed) is not None

    # --- schedule chosen on the Settings tab (overrides the INGEST_OSM_RUN_AT default; removing it returns to the default)
    def get_schedule(self, feed: str) -> "Optional[str]":
        with self._tx() as c:
            r = c.execute("SELECT spec FROM schedules WHERE feed=?", (feed,)).fetchone()
            return r["spec"] if r else None

    def set_schedule(self, feed: str, spec: "Optional[str]", by: str = "") -> None:
        with self._tx() as c:
            if spec is None:
                c.execute("DELETE FROM schedules WHERE feed=?", (feed,))
            else:
                c.execute("INSERT INTO schedules(feed, spec, updated_at, updated_by) VALUES (?,?,?,?) ON CONFLICT(feed) DO UPDATE SET spec=excluded.spec, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
                          (feed, spec, _now(), by or None))

    def is_paused(self, feed: str) -> bool:
        with self._tx() as c:
            r = c.execute("SELECT paused FROM controls WHERE feed=?", (feed,)).fetchone()
            return bool(r and r["paused"])
