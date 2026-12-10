"""One acquisition cycle: find GDELT files the database does not have yet, download, load, record.

No watermark and no silent fallback: every cycle compares the master list over the last LOOKBACK_HOURS against the database's own
processed-files table, so a gap (an outage, a skipped file, a late-published file) heals itself on the next cycle. A second process is
excluded two ways: a file lock on this host and a Postgres advisory lock on the target database.
"""

import fcntl
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import psycopg
from psycopg.types.json import Jsonb

from config.settings import advisory_lock, get_logger
from tmc import db

from . import config, download, ingest, masterlist

log = get_logger("acquire")


def raw_schema_lock_key(raw_schema):
    """the raw schema decides the ingest lock: production raw -> 'tmc' keys; a staging raw schema -> keys of its own"""
    return "tmc" if raw_schema == "raw" else raw_schema
CHUNK = 24                    # files per transaction: bounds memory and the cost of a retry
INGEST_STATEMENT_TIMEOUT_MS = 30 * 60 * 1000
KEEPALIVE = {"keepalives": 1, "keepalives_idle": 30, "keepalives_interval": 10, "keepalives_count": 5}


def _connect(dsn):
    conn = psycopg.connect(dsn, connect_timeout=20, **KEEPALIVE)
    with conn.cursor() as cur:
        cur.execute(f"SET statement_timeout = {INGEST_STATEMENT_TIMEOUT_MS}")
    conn.commit()
    return conn


@contextmanager
def _file_lock(name):
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    fh = open(config.STATE_DIR / name, "w")
    try:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True
    finally:
        fh.close()


def _track_start(dsn, tmc_schema, stage, cfg):
    with db.connect(dsn) as c:
        with c.cursor() as cur:
            cur.execute(f"INSERT INTO {tmc_schema}.run_log (stage, status, note, config) VALUES (%s, 'running', %s, %s) RETURNING run_id",
                        (stage, f"{stage} cycle", Jsonb(cfg)))
            rid = cur.fetchone()["run_id"]
        c.commit()
    return rid


def _track_end(dsn, tmc_schema, rid, status, counts, note=""):
    with db.connect(dsn) as c:
        with c.cursor() as cur:
            cur.execute(f"UPDATE {tmc_schema}.run_log SET status = %s, finished_at = now(), counts = %s, note = %s WHERE run_id = %s",
                        (status, Jsonb(counts), note[:900], rid))
        c.commit()


def acquire_once(dsn, raw_schema=None, tmc_schema=None, lookback_hours=None, refresh=False, limit=None, workers=8, dry_run=False,
                 keep_csv=None, now=None):
    """-> dict(result=ok|idle|locked|failed|dry_run, ...counts). Never raises for a per-file problem; a failed file is retried next cycle.
    tmc_schema=None: do not write a run_log row (tests, dry runs)."""
    raw_schema = config.raw_schema(raw_schema)
    keep_csv = config.KEEP_CSV if keep_csv is None else keep_csv
    now = now or datetime.now(timezone.utc)
    lookback = lookback_hours or config.LOOKBACK_HOURS
    t0 = time.time()
    res = dict(result="failed", raw_schema=raw_schema, lookback_hours=lookback, published=0, already_loaded=0, todo=0, downloaded=0,
               download_errors=0, pending=0, loaded_files=0, skipped_claimed=0, rows_inserted=0, rows_rejected=0, masterlist=None, masterlist_lag_min=None,
               newest_loaded=None, day_log=[], errors={}, seconds=0.0)
    with _file_lock("acquire.lock") as got:
        if not got:
            res.update(result="locked", note="another acquire cycle holds the file lock")
            return res
        rid = None
        conn = None
        try:
            if refresh:
                res["masterlist"] = masterlist.refresh()
            res["masterlist_lag_min"] = masterlist.lag_minutes(now=now)
            since = (now - timedelta(hours=lookback)).strftime("%Y%m%d%H%M%S")
            entries = masterlist.read_entries(since)
            res["published"] = len(entries)
            if not entries:
                res.update(result="failed", note="no master-list entries in the lookback window (list missing or stale)")
                return res

            conn = _connect(dsn)
            with conn.cursor() as cur:
                cur.execute("SELECT pg_try_advisory_lock(%s, %s)", advisory_lock(config.LOCK_INGEST_N, raw_schema_lock_key(raw_schema)))
                if not cur.fetchone()[0]:
                    res.update(result="locked", note="another ingest holds the database advisory lock")
                    return res
            created = {} if dry_run else ingest.ensure_tables(conn, raw_schema)
            if dry_run:
                with conn.cursor() as cur:
                    cur.execute("SELECT to_regclass(%s)", (f"{raw_schema}.{config.PROCESSED_TABLE}",))
                    have = cur.fetchone()[0] is not None
                loaded = ingest.processed_set(conn, raw_schema, [e[5] for e in entries]) if have else set()
            else:
                loaded = ingest.processed_set(conn, raw_schema, [e[5] for e in entries])
            res["already_loaded"] = len(loaded)
            todo = [e for e in entries if e[5] not in loaded]
            if limit:
                todo = todo[:limit]
            res["todo"] = len(todo)
            res["created_tables"] = [k for k, v in created.items() if v]
            if dry_run:
                res.update(result="dry_run", todo_sample=[e[5] for e in todo[:5]], seconds=round(time.time() - t0, 2))
                return res
            if not todo:
                res.update(result="idle")
                res["newest_loaded"] = max(ingest.newest_processed_ts(conn, raw_schema).values(), default=None)
                res["seconds"] = round(time.time() - t0, 2)
                if tmc_schema:
                    rid = _track_start(dsn, tmc_schema, "acquire", dict(raw_schema=raw_schema, lookback_hours=lookback))
                    _track_end(dsn, tmc_schema, rid, "ok", {k: res[k] for k in ("published", "already_loaded", "todo", "masterlist_lag_min")}, "idle")
                return res

            if tmc_schema:
                rid = _track_start(dsn, tmc_schema, "acquire", dict(raw_schema=raw_schema, lookback_hours=lookback, todo=len(todo)))
            dl = download.download_entries(todo, workers=workers, log=log.warning)
            res["downloaded"], res["download_errors"], res["errors"] = dl["downloaded"], dl["error"], dict(dl["errors"])
            res["pending"] = dl["pending"]
            by_type = {ft: [(e[5], download.csv_path(e[0], ft)) for e in dl["ok"] if e[1] == ft] for ft in config.FTYPES}
            published = {ft: [e[5] for e in entries if e[1] == ft] for ft in config.FTYPES}
            done_names, done_ts = [], []
            for ft in config.FTYPES:
                files = by_type[ft]
                for i in range(0, len(files), CHUNK):
                    part = files[i:i + CHUNK]
                    try:
                        r = ingest.ingest_files(conn, raw_schema, ft, part)
                    except Exception as exc:                                    # noqa: BLE001 (this chunk rolled back; retried next cycle)
                        res["errors"][f"{ft}:{part[0][0]}..{part[-1][0]}"] = f"{type(exc).__name__}: {exc}"[:200]
                        log.error("ingest %s %s..%s failed: %s", ft, part[0][0], part[-1][0], exc)
                        continue
                    res["loaded_files"] += r["claimed"]
                    res["skipped_claimed"] += r["skipped_claimed"]
                    res["rows_inserted"] += r["inserted"]
                    res["rows_rejected"] += r["rejected"]
                    done_names += [z for z, _ in part]
                    done_ts += [(z[:14], ft) for z, _ in part]
                    if not keep_csv:
                        for _, p in part:
                            p.unlink(missing_ok=True)
            if done_ts:
                res["day_log"] = ingest.update_day_log(conn, raw_schema, done_ts, published)
                download.mark_ingested(done_names)
            res["newest_loaded"] = max(ingest.newest_processed_ts(conn, raw_schema).values(), default=None)
            res["result"] = "ok" if not res["errors"] else ("partial" if res["loaded_files"] else "failed")
            res["seconds"] = round(time.time() - t0, 2)
            if rid:
                _track_end(dsn, tmc_schema, rid, "ok" if res["result"] in ("ok", "partial") else "failed",
                           {k: res[k] for k in ("published", "already_loaded", "todo", "downloaded", "download_errors", "pending", "loaded_files",
                                                "rows_inserted", "rows_rejected", "masterlist_lag_min", "newest_loaded")} | {"errors": len(res["errors"])},
                           "; ".join(f"{k}: {v}" for k, v in list(res["errors"].items())[:3]))
            return res
        except Exception as exc:                                                # noqa: BLE001
            res.update(result="failed", note=f"{type(exc).__name__}: {exc}"[:400], seconds=round(time.time() - t0, 2))
            log.error("acquire cycle failed: %s", exc)
            if rid:
                try:
                    _track_end(dsn, tmc_schema, rid, "failed", {"error": res["note"]}, res["note"])
                except Exception:                                               # noqa: BLE001
                    pass
            return res
        finally:
            if conn is not None:
                try:
                    conn.close()                                                 # releases the session advisory lock
                except Exception:                                               # noqa: BLE001
                    pass
