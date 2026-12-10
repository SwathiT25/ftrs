#!/usr/bin/env python3
"""Fetch new/updated ACLED records using the API upload timestamp and upsert them.

First run defaults to the historical-download interruption time (2026-10-04
13:50 IST) with a 24-hour overlap. A successful full pass advances the checkpoint
to the run start time; a failed/partial pass never advances it.
"""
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

from acled_common import (
    ACLED_URL, BASE_DIR, PAGE_SIZE, build_session, connect_db, get_ts_checkpoint, save_ts_checkpoint, create_run, fetch_json_page,
    finish_run, get_token, try_advisory_lock, release_advisory_lock, upsert_events,
)

DATA_DIR = BASE_DIR / "data"
LOG_DIR = BASE_DIR / "logs"
CHECKPOINT_FILE = DATA_DIR / "incremental_checkpoint.json"
LOG_DIR.mkdir(parents=True, exist_ok=True)
DATA_DIR.mkdir(parents=True, exist_ok=True)
logging.basicConfig(level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[logging.FileHandler(LOG_DIR / "incremental_ingestion.log"), logging.StreamHandler(sys.stdout)])
logger = logging.getLogger("acled_pipeline")
LOCK_NAME = "acled_incremental_ingestion"
CHECKPOINT_NAME = "incremental_timestamp"
# Last observed successful historical downloader checkpoint: 2026-10-04 13:50:14 IST.
# The overlap is subtracted below to catch boundary events and retry safety.
BOOTSTRAP_EPOCH = 1791102014
OVERLAP_SECONDS = 24 * 60 * 60  # weekly ACLED releases: re-check last 24h for safety


def load_checkpoint() -> dict | None:
    if not CHECKPOINT_FILE.exists():
        return None
    with CHECKPOINT_FILE.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or not isinstance(data.get("last_success_epoch"), int):
        raise ValueError("Invalid incremental checkpoint file; preserve it and inspect before continuing")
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
    parser = argparse.ArgumentParser(description="Incremental ACLED sync for new and updated events")
    parser.add_argument("--dry-run", action="store_true", help="Fetch and validate without DB/checkpoint writes")
    parser.add_argument("--overlap-seconds", type=int, default=OVERLAP_SECONDS)
    parser.add_argument("--max-pages", type=int, default=0, help="Optional page limit for testing; 0 means all pages")
    args = parser.parse_args()
    if args.overlap_seconds < 0 or args.max_pages < 0:
        parser.error("overlap-seconds and max-pages must be >= 0")

    load_dotenv(BASE_DIR / ".env")
    conn = connect_db()
    session = build_session()
    locked = False
    run_id = None
    fetched_total = inserted_total = updated_total = skipped_total = 0
    pages = 0
    fully_processed = False
    recency_restricted = False
    run_started_epoch = int(time.time())
    try:
        if not try_advisory_lock(conn, LOCK_NAME):
            raise RuntimeError("Another incremental ACLED process is already running")
        locked = True
        saved_ts = get_ts_checkpoint(conn, CHECKPOINT_NAME)
        last_success = saved_ts if saved_ts is not None else BOOTSTRAP_EPOCH
        timestamp_floor = max(0, last_success - args.overlap_seconds)
        logger.info("Incremental sync starts; timestamp_floor=%s last_success=%s overlap=%s dry_run=%s",
                    timestamp_floor, last_success, args.overlap_seconds, args.dry_run)
        print(f"Incremental timestamp floor: {timestamp_floor} (Unix seconds)")
        token = get_token(session)
        if not args.dry_run:
            run_id = create_run(conn, "incremental")

        cursor = 0
        seen_next: set[int] = set()
        while True:
            if args.max_pages and pages >= args.max_pages:
                logger.warning("Page limit reached before end of API results; checkpoint will NOT advance")
                break
            payload = fetch_json_page(session, token, ACLED_URL, {
                "limit": PAGE_SIZE,
                "timestamp": timestamp_floor,
                "timestamp_where": ">=",
                "cursor": cursor,
            })
            records = payload["data"]
            if (payload.get("data_query_restrictions") or {}).get("date_recency"):
                recency_restricted = True
            if "next_cursor" not in payload:
                raise RuntimeError("ACLED response omitted next_cursor; refusing to advance incremental checkpoint")
            next_raw = payload.get("next_cursor")
            if records and next_raw is not None:
                next_cursor = int(next_raw)
                if next_cursor == cursor or next_cursor in seen_next:
                    raise RuntimeError(f"Repeated API cursor detected: {next_cursor}")
                seen_next.add(next_cursor)
            else:
                next_cursor = None

            if args.dry_run:
                from acled_common import unique_records
                unique = unique_records(records)
                fetched_total += len(records)
                skipped_total += len(unique)
                pages += 1
                print(f"DRY RUN page {pages}: fetched={len(records)}, unique_valid={len(unique)}, next_cursor={next_cursor}")
            else:
                # Each page is committed independently. If a later page fails, the
                # timestamp checkpoint stays old and the next run replays safely.
                with conn:
                    inserted, updated, skipped = upsert_events(conn, records)
                    # Update run totals in the same page transaction as event upserts.
                    with conn.cursor() as cur:
                        cur.execute("""UPDATE acled_ingestion_runs SET
                            fetched_count=fetched_count+%s, inserted_count=inserted_count+%s,
                            updated_count=updated_count+%s, skipped_count=skipped_count+%s
                            WHERE run_id=%s""", (len(records), inserted, updated, skipped, run_id))
                fetched_total += len(records)
                inserted_total += inserted
                updated_total += updated
                skipped_total += skipped
                pages += 1
                logger.info("Incremental page=%s cursor=%s fetched=%s inserted=%s updated=%s next_cursor=%s",
                            pages, cursor, len(records), inserted, updated, next_cursor)
                print(f"PAGE {pages}: fetched={len(records)}, inserted={inserted}, updated={updated}, next_cursor={next_cursor}")

            if not records or next_cursor is None:
                fully_processed = True
                break
            cursor = next_cursor
            time.sleep(0.2)

        if args.dry_run:
            print(f"DRY RUN FINISHED: pages={pages}, fetched={fetched_total}. No database or checkpoint writes.")
            return 0

        if fully_processed:
            # Using run-start as the next watermark ensures uploads during this run
            # are picked up next time; the overlap safely re-fetches recent events.
            if recency_restricted:
                logger.warning("ACLED recency restriction is active: checkpoint NOT advanced so no weeks are skipped. "
                               "Once ACLED lifts it, run backfill_by_date.py once.")
            else:
                save_ts_checkpoint(conn, CHECKPOINT_NAME, run_started_epoch)
            finish_run(conn, run_id, "completed", fetched_total, inserted_total, updated_total, skipped_total, 0)
            print(f"INCREMENTAL SUCCESS: run_id={run_id}, pages={pages}, fetched={fetched_total}, inserted={inserted_total}, updated={updated_total}, skipped={skipped_total}")
        else:
            finish_run(conn, run_id, "failed", fetched_total, inserted_total, updated_total, skipped_total, 1,
                       "Testing page limit reached before API results were exhausted; checkpoint was not advanced")
            print("PARTIAL TEST RUN: checkpoint was not advanced. Do not use --max-pages in the hourly schedule.")
        return 0 if fully_processed else 2
    except Exception as exc:
        logger.exception("Incremental sync failed")
        if run_id is not None:
            try:
                finish_run(conn, run_id, "failed", fetched_total, inserted_total, updated_total, skipped_total, 1, str(exc))
            except Exception:
                logger.exception("Could not finalize failed incremental run")
        print(f"INCREMENTAL FAILED: {exc}", file=sys.stderr)
        return 1
    finally:
        if locked:
            release_advisory_lock(conn, LOCK_NAME)
        conn.close()
        session.close()

if __name__ == "__main__":
    raise SystemExit(main())
