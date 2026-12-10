#!/usr/bin/env python3
"""SATP run bridge: derive raw.pipeline_runs rows from the SATP crawler's own log lines.

Why: the SATP crawler's audit_trail.start_run() cannot write raw.pipeline_runs on the Chaisvr test DB (role collector_news has INSERT on the
table but no USAGE on raw.pipeline_runs_run_id_seq1), so it returns -1 and every raw.pipeline_logs row has run_id NULL. News Monitoring builds the
SATP view only from raw.pipeline_runs, so SATP shows "Not reporting". The proper fix is the DBA grant (infra/db/satp_pipeline_runs_grants.sql).
Until that is applied this job rebuilds the runs from the log lines the crawler DOES write:

    "Starting <name>"                                  -> run start
    "Finished <name> — <N> new row(s) in <table>"      -> run end, rows_collected = N

Safety properties (all tested in tests/contracts/test_satp_bridge.py):
  * run_id is NEGATIVE: -log_id of the run's last log line. It never touches the sequence, can never collide with a real (positive) run_id, is
    idempotent (re-runs insert nothing new) and identifies synthetic rows. Remove them all with:  DELETE FROM raw.pipeline_runs WHERE run_id < 0;
  * hand-over: a window that already has a REAL run (run_id > 0, same pipeline) is skipped, so once the DBA grant is applied the crawler's own
    rows win and the bridge goes quiet by itself;
  * the crawler's log rows are never modified; only raw.pipeline_runs is written, with the role that the DBA already granted INSERT on it.

    python processing/enrich/satp_run_bridge.py --dry-run      # print what would be inserted
    python processing/enrich/satp_run_bridge.py                # insert
Env: BRIDGE_PGHOST, BRIDGE_PGPORT, BRIDGE_PGUSER, BRIDGE_PGPASSWORD (processing/secrets/satp_bridge.env), optional BRIDGE_DB=landing_news.
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import sys
from typing import Iterable

SATP_KEYS = ("terrorism_updates", "incidents", "second_sight", "assessments", "documents")  # same as newsmon_backend/db_source.py
_START = re.compile(r"^\s*Starting\s+(\w+)\b", re.I)
_FINISH = re.compile(r"^\s*Finished\s+(\w+)\b.*?(\d[\d,]*)\s+new\s+row", re.I)
RUNNING_WINDOW = dt.timedelta(hours=3)   # a start with no finish newer than this is shown as RUNNING, older as PARTIAL


def pair_runs(logs: Iterable[dict], now: dt.datetime) -> list[dict]:
    """logs: dicts with log_id, pipeline_name, level, message, logged_at (tz-aware), sorted by log_id. Returns run dicts."""
    runs: list[dict] = []
    open_run: dict[str, dict] = {}   # pipeline_name -> run being built

    def close(name: str, status: str, finished, last_log_id: int, rows: int = 0, error: str | None = None):
        r = open_run.pop(name)
        r.update(status=status, finished_at=finished, rows_collected=rows, error_message=error, run_id=-int(last_log_id))
        runs.append(r)

    for lg in logs:
        name, msg, lvl = lg["pipeline_name"], str(lg["message"] or ""), str(lg["level"] or "").upper()
        if name not in SATP_KEYS:
            continue
        m_start, m_fin = _START.match(msg), _FINISH.match(msg)
        if m_start and m_start.group(1) == name:
            if name in open_run:   # the previous run never logged a finish
                close(name, "PARTIAL", None, open_run[name]["last_log_id"], 0, "no 'Finished' log line was recorded for this run")
            open_run[name] = {"pipeline_source": "SATP", "pipeline_name": name, "started_at": lg["logged_at"], "last_log_id": lg["log_id"], "problems": []}
        elif m_fin and m_fin.group(1) == name:
            rows = int(m_fin.group(2).replace(",", ""))
            if name not in open_run:   # finish without a start line: a zero-length run at the finish time
                open_run[name] = {"pipeline_source": "SATP", "pipeline_name": name, "started_at": lg["logged_at"], "last_log_id": lg["log_id"], "problems": []}
            open_run[name]["last_log_id"] = lg["log_id"]
            probs = open_run[name]["problems"]
            if any(l == "ERROR" for l, _ in probs):
                close(name, "FAILED", lg["logged_at"], lg["log_id"], rows, next(m for l, m in probs if l == "ERROR"))
            elif probs:
                close(name, "PARTIAL", lg["logged_at"], lg["log_id"], rows, probs[0][1])
            else:
                close(name, "SUCCESS", lg["logged_at"], lg["log_id"], rows)
        elif name in open_run:
            open_run[name]["last_log_id"] = lg["log_id"]
            if lvl in ("WARNING", "ERROR"):
                open_run[name]["problems"].append((lvl, msg))
    for name, r in list(open_run.items()):   # starts that never finished
        if now - r["started_at"] <= RUNNING_WINDOW:
            close(name, "RUNNING", None, r["last_log_id"])
        elif any(l == "ERROR" for l, _ in r["problems"]):
            close(name, "FAILED", None, r["last_log_id"], 0, next(m for l, m in r["problems"] if l == "ERROR"))
        else:
            close(name, "PARTIAL", None, r["last_log_id"], 0, "no 'Finished' log line was recorded for this run")
    for r in runs:
        r.pop("last_log_id", None); r.pop("problems", None)
    return sorted(runs, key=lambda r: (r["started_at"], r["pipeline_name"]))


def covered_by_real_run(run: dict, real: list[dict], slack: dt.timedelta = dt.timedelta(minutes=10)) -> bool:
    """True when the crawler itself recorded a run (run_id > 0) for this pipeline overlapping this window."""
    end = run["finished_at"] or run["started_at"]
    return any(r["pipeline_name"] == run["pipeline_name"] and r["started_at"] <= end + slack and (r["finished_at"] or r["started_at"]) >= run["started_at"] - slack
               for r in real)


def _connect():
    import psycopg2
    return psycopg2.connect(host=os.environ["BRIDGE_PGHOST"], port=os.environ.get("BRIDGE_PGPORT", "15432"), dbname=os.environ.get("BRIDGE_DB", "landing_news"),
                            user=os.environ["BRIDGE_PGUSER"], password=os.environ["BRIDGE_PGPASSWORD"], connect_timeout=10,
                            options="-c statement_timeout=60000 -c lock_timeout=10000 -c idle_in_transaction_session_timeout=60000")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--days", type=int, default=90)
    a = ap.parse_args(argv)
    host = os.environ.get("BRIDGE_PGHOST", "")
    if host in ("10.10.180.241", "10.10.116.215", "localhost", "127.0.0.1", ""):
        print(f"REFUSED: '{host}' is not the Chaisvr test DB", file=sys.stderr); return 3
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT log_id, pipeline_name, level, message, logged_at FROM raw.pipeline_logs WHERE pipeline_source='SATP' AND logged_at > now() - (%s || ' days')::interval ORDER BY log_id", (str(a.days),))
        logs = [dict(zip(("log_id", "pipeline_name", "level", "message", "logged_at"), r)) for r in cur.fetchall()]
        cur.execute("SELECT run_id, pipeline_name, started_at, finished_at FROM raw.pipeline_runs WHERE pipeline_source='SATP' AND run_id > 0")
        real = [dict(zip(("run_id", "pipeline_name", "started_at", "finished_at"), r)) for r in cur.fetchall()]
        cur.execute("SELECT run_id, status FROM raw.pipeline_runs WHERE pipeline_source='SATP' AND run_id < 0")
        have = dict(cur.fetchall())
        runs = pair_runs(logs, dt.datetime.now(dt.timezone.utc))
        ins = upd = skipped = 0
        for r in runs:
            if covered_by_real_run(r, real):
                skipped += 1; continue
            if r["run_id"] in have:
                if have[r["run_id"]] == r["status"]:
                    continue
                if not a.dry_run:   # RUNNING/PARTIAL -> final state
                    cur.execute("UPDATE raw.pipeline_runs SET status=%s, finished_at=%s, rows_collected=%s, error_message=%s WHERE run_id=%s AND run_id<0",
                                (r["status"], r["finished_at"], r["rows_collected"], r["error_message"], r["run_id"]))
                upd += 1; continue
            print(f"  {'would insert' if a.dry_run else 'insert'} run_id={r['run_id']:>5} {r['pipeline_name']:<18} {r['status']:<8} {r['started_at']:%Y-%m-%d %H:%M} -> {(r['finished_at'] or r['started_at']):%H:%M} rows={r['rows_collected']}")
            if not a.dry_run:
                cur.execute("INSERT INTO raw.pipeline_runs (run_id, pipeline_source, pipeline_name, status, started_at, finished_at, rows_collected, error_message) VALUES (%s,'SATP',%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                            (r["run_id"], r["pipeline_name"], r["status"], r["started_at"], r["finished_at"], r["rows_collected"], r["error_message"]))
            ins += 1
        if a.dry_run:
            conn.rollback()
        else:
            conn.commit()
        print(f"satp-run-bridge: {len(runs)} runs derived from {len(logs)} log lines; {'would insert' if a.dry_run else 'inserted'} {ins}, updated {upd}, skipped {skipped} (real crawler run exists)")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
