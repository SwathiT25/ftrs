#!/usr/bin/env python3
"""Synchronize ACLED deleted event IDs, retaining an audit trail."""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import psycopg2
from dotenv import load_dotenv

from acled_common import connect_db, get_ts_checkpoint, save_ts_checkpoint, BASE_DIR, DELETED_URL, PAGE_SIZE, build_session, create_run, fetch_json_page, finish_run, get_token, try_advisory_lock, release_advisory_lock

DATA_DIR = BASE_DIR / "data"
LOG_DIR = BASE_DIR / "logs"
CHECKPOINT_FILE = DATA_DIR / "deleted_checkpoint.json"
LOG_DIR.mkdir(parents=True, exist_ok=True)
DATA_DIR.mkdir(parents=True, exist_ok=True)
logging.basicConfig(level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[logging.FileHandler(LOG_DIR / "deleted_sync.log"), logging.StreamHandler(sys.stdout)])
logger = logging.getLogger("acled_pipeline")
LOCK_NAME = "acled_deleted_sync"
CHECKPOINT_NAME = "deleted_timestamp"
# Last observed historical-download interruption (2026-10-04 13:50:14 IST).
BOOTSTRAP_EPOCH = 1791102014
OVERLAP_SECONDS = 24 * 60 * 60


def load_checkpoint() -> dict | None:
    if not CHECKPOINT_FILE.exists():
        return None
    with CHECKPOINT_FILE.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or not isinstance(data.get("last_success_epoch"), int):
        raise ValueError("Invalid deletion checkpoint; preserve it and inspect before continuing")
    return data


def save_checkpoint(data: dict) -> None:
    temporary = CHECKPOINT_FILE.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
        handle.flush()
        import os
        os.fsync(handle.fileno())
    temporary.replace(CHECKPOINT_FILE)


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync ACLED deletions and retain deletion audit history")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--overlap-seconds", type=int, default=OVERLAP_SECONDS)
    args = parser.parse_args()
    if args.overlap_seconds < 0:
        parser.error("overlap-seconds must be >= 0")

    load_dotenv(BASE_DIR / ".env")
    conn = connect_db()
    session = build_session()
    locked = False
    run_id = None
    fetched_total = audit_new_total = deleted_total = already_absent_total = 0
    run_started_epoch = int(time.time())
    try:
        if not try_advisory_lock(conn, LOCK_NAME):
            raise RuntimeError("Another ACLED deletion sync is already running")
        locked = True
        saved_ts = get_ts_checkpoint(conn, CHECKPOINT_NAME)
        last_success = saved_ts if saved_ts is not None else BOOTSTRAP_EPOCH
        floor = max(0, last_success - args.overlap_seconds)
        print(f"Deletion timestamp floor: {floor} (Unix seconds)")
        token = get_token(session)
        if not args.dry_run:
            with conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        CREATE TABLE IF NOT EXISTS acled_deleted_events (
                            event_id_cnty TEXT PRIMARY KEY,
                            deleted_timestamp BIGINT NOT NULL,
                            first_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                            last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                        )
                    """)
            run_id = create_run(conn, "deletions")

        cursor = 0
        seen_next: set[int] = set()
        pages = 0
        while True:
            payload = fetch_json_page(session, token, DELETED_URL, {
                "limit": PAGE_SIZE,
                "deleted_timestamp": floor,
                "deleted_timestamp_where": ">=",
                "cursor": cursor,
            })
            records = payload["data"]
            if "next_cursor" not in payload:
                raise RuntimeError("Deletion API response omitted next_cursor; refusing to advance deletion checkpoint")
            next_raw = payload.get("next_cursor")
            if records and next_raw is not None:
                next_cursor = int(next_raw)
                if next_cursor == cursor or next_cursor in seen_next:
                    raise RuntimeError(f"Repeated deletion cursor detected: {next_cursor}")
                seen_next.add(next_cursor)
            else:
                next_cursor = None
            pages += 1
            fetched_total += len(records)
            validated = []
            for record in records:
                if not isinstance(record, dict) or not record.get("event_id_cnty") or record.get("deleted_timestamp") in (None, ""):
                    raise ValueError("Deletion API returned a record missing event_id_cnty/deleted_timestamp")
                validated.append((str(record["event_id_cnty"]), int(record["deleted_timestamp"])))
            if args.dry_run:
                print(f"DRY RUN page {pages}: fetched deletions={len(validated)}, next_cursor={next_cursor}")
            else:
                with conn:
                    with conn.cursor() as cur:
                        for event_id, deleted_ts in validated:
                            cur.execute("""
                                INSERT INTO acled_deleted_events (event_id_cnty, deleted_timestamp)
                                VALUES (%s,%s)
                                ON CONFLICT (event_id_cnty) DO UPDATE SET
                                    deleted_timestamp=GREATEST(acled_deleted_events.deleted_timestamp, EXCLUDED.deleted_timestamp),
                                    last_seen_at=NOW()
                            """, (event_id, deleted_ts))
                            audit_new_total += 1
                        ids = [item[0] for item in validated]
                        deleted_page = 0
                        if ids:
                            cur.execute("""
                                DELETE FROM acled_events e
                                USING (SELECT unnest(%s::text[]) AS id, unnest(%s::bigint[]) AS ts) d
                                WHERE e.event_id_cnty = d.id
                                  AND (e.source_timestamp IS NULL OR e.source_timestamp <= d.ts)
                            """, ([i for i, _ in validated], [t for _, t in validated]))
                            cur.execute("""
                                DELETE FROM scraped_articles_acled a
                                USING (SELECT unnest(%s::text[]) AS id, unnest(%s::bigint[]) AS ts) d
                                WHERE a.event_id_cnty = d.id
                                  AND (a.source_timestamp IS NULL OR a.source_timestamp <= d.ts)
                            """, ([i for i, _ in validated], [t for _, t in validated]))
                            deleted_page = cur.rowcount
                            deleted_total += deleted_page
                            already_absent_total += max(0, len(ids) - deleted_page)
                        cur.execute("""UPDATE acled_ingestion_runs SET
                            fetched_count=fetched_count+%s,
                            inserted_count=inserted_count+%s,
                            skipped_count=skipped_count+%s
                            WHERE run_id=%s""", (len(validated), deleted_page, max(0, len(ids)-deleted_page), run_id))
                logger.info("Deletion page=%s fetched=%s deleted_from_active=%s", pages, len(validated), deleted_total)
                print(f"PAGE {pages}: fetched={len(validated)}, cumulative active rows deleted={deleted_total}, next_cursor={next_cursor}")
            if not records or next_cursor is None:
                break
            cursor = next_cursor
            time.sleep(0.2)

        if args.dry_run:
            print(f"DELETION DRY RUN OK: pages={pages}, deletion rows={fetched_total}; no DB/checkpoint writes")
            return 0
        save_ts_checkpoint(conn, CHECKPOINT_NAME, run_started_epoch)
        finish_run(conn, run_id, "completed", fetched_total, deleted_total, 0, already_absent_total, 0,
                   f"Deletion audit rows processed={audit_new_total}; active event rows deleted={deleted_total}")
        print(f"DELETION SYNC SUCCESS: run_id={run_id}, fetched={fetched_total}, active_rows_deleted={deleted_total}, already_absent={already_absent_total}")
        return 0
    except Exception as exc:
        logger.exception("Deletion sync failed")
        if run_id is not None:
            try:
                finish_run(conn, run_id, "failed", fetched_total, deleted_total, 0, already_absent_total, 1, str(exc))
            except Exception:
                logger.exception("Could not finalize deletion run")
        print(f"DELETION SYNC FAILED: {exc}", file=sys.stderr)
        return 1
    finally:
        if locked:
            release_advisory_lock(conn, LOCK_NAME)
        conn.close()
        session.close()

if __name__ == "__main__":
    raise SystemExit(main())
