#!/usr/bin/env python3
"""Resume ACLED cursor-based historical ingestion directly into PostgreSQL.

Existing JSON batches and their audit rows are left untouched. The script starts
at the verified next cursor after recovered batch 356 (1781049) unless a
checkpoint row already exists. Each page's upserts, import-tracking row, and
next-cursor checkpoint commit in one PostgreSQL transaction.
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import psycopg2
from dotenv import load_dotenv

from acled_common import (
    ACLED_URL, BASE_DIR, PAGE_SIZE, build_session, connect_db, create_run, ensure_checkpoint_table,
    fetch_json_page, finish_run, get_token, try_advisory_lock, release_advisory_lock,
    upsert_events,
)

LOG_DIR = BASE_DIR / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
logging.basicConfig(level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[logging.FileHandler(LOG_DIR / "historical_db_ingestion.log"), logging.StreamHandler(sys.stdout)])
logger = logging.getLogger("acled_pipeline")
CHECKPOINT_NAME = "historical_cursor"
LOCK_NAME = "acled_historical_db_ingestion"


def main() -> int:
    parser = argparse.ArgumentParser(description="Resume ACLED historical ingestion directly into PostgreSQL")
    parser.add_argument("--start-cursor", type=int, default=1781049,
                        help="Verified next cursor after recovered batch 356; used only if no DB checkpoint exists")
    parser.add_argument("--max-pages", type=int, default=20,
                        help="Maximum pages per invocation (default 20); rerun to continue safely")
    parser.add_argument("--dry-run", action="store_true", help="Fetch/validate pages without writing data or checkpoints")
    parser.add_argument("--page-size", type=int, default=PAGE_SIZE, choices=[5000],
                        help="ACLED page size; this project uses the API's 5000-record maximum")
    args = parser.parse_args()
    if args.start_cursor < 0 or args.max_pages < 1:
        parser.error("start cursor must be >= 0 and max-pages must be >= 1")

    load_dotenv(BASE_DIR / ".env")
    conn = connect_db()
    session = build_session()
    run_id = None
    fetched_total = inserted_total = updated_total = skipped_total = 0
    pages = 0
    locked = False
    cursor = None
    run_started_monotonic = time.monotonic()
    try:
        if not args.dry_run:
            ensure_checkpoint_table(conn)
        if not try_advisory_lock(conn, LOCK_NAME):
            raise RuntimeError("Another historical ingestion process is already running")
        locked = True
        saved = None
        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass('acled_pipeline_checkpoints')")
            table_exists = cur.fetchone()[0] is not None
            if table_exists:
                cur.execute("SELECT cursor_value, status FROM acled_pipeline_checkpoints WHERE pipeline_name=%s", (CHECKPOINT_NAME,))
                saved = cur.fetchone()
        if saved and saved[1] == "completed":
            print("Historical cursor checkpoint is already completed. No action taken.")
            print("Use a separate, explicit recovery plan if ACLED confirms additional historical records are available.")
            return 0
        cursor = int(saved[0]) if saved and saved[0] is not None else args.start_cursor
        logger.info("Historical DB ingestion starting at cursor=%s; max_pages=%s; dry_run=%s", cursor, args.max_pages, args.dry_run)
        # Create the audit row before OAuth so authentication failures are recorded too.
        if not args.dry_run:
            run_id = create_run(conn, "historical")
        token = get_token(session)

        # Keep a local set to prevent infinite loops if an API response repeats a cursor.
        seen_next: set[int] = set()
        checkpoint_status = "running"
        while pages < args.max_pages:
            response = fetch_json_page(session, token, ACLED_URL, {"limit": args.page_size, "cursor": cursor})
            records = response["data"]
            if "next_cursor" not in response:
                raise RuntimeError("ACLED response omitted next_cursor; refusing to mark historical data complete")
            next_cursor_raw = response.get("next_cursor")
            if records and next_cursor_raw is not None:
                next_cursor = int(next_cursor_raw)
                if next_cursor == cursor or next_cursor in seen_next:
                    raise RuntimeError(f"Repeated ACLED cursor detected: {next_cursor}")
                seen_next.add(next_cursor)
            else:
                next_cursor = None

            if args.dry_run:
                # Validation happens before any writes.
                from acled_common import unique_records
                unique = unique_records(records)
                pages += 1
                fetched_total += len(records)
                logger.info("DRY RUN page=%s cursor=%s fetched=%s unique=%s next_cursor=%s", pages, cursor, len(records), len(unique), next_cursor)
                print(f"DRY RUN page {pages}: cursor={cursor}, fetched={len(records)}, unique={len(unique)}, next_cursor={next_cursor}")
            else:
                unique_count = len(records)
                # Page rows, batch audit, run totals and next cursor are atomic.
                with conn:
                    with conn.cursor() as cur:
                        inserted, updated, skipped = upsert_events(cur.connection, records)
                        next_batch = cur.connection.cursor()
                        next_batch.execute("SELECT COALESCE(MAX(batch_number), 0) + 1 FROM acled_imported_files")
                        batch_number = int(next_batch.fetchone()[0])
                        next_batch.close()
                        tracking_path = f"api://historical/cursor/{cursor}"
                        cur.execute("""
                            INSERT INTO acled_imported_files
                                (file_path, batch_number, cursor_value, retrieved_at, record_count,
                                 inserted_count, updated_count, status, started_at, completed_at, error_message)
                            VALUES (%s,%s,%s,NOW(),%s,%s,%s,'completed',NOW(),NOW(),NULL)
                            ON CONFLICT (file_path) DO UPDATE SET
                                record_count=EXCLUDED.record_count,
                                inserted_count=EXCLUDED.inserted_count,
                                updated_count=EXCLUDED.updated_count,
                                status='completed', completed_at=NOW(), error_message=NULL
                        """, (tracking_path, batch_number, cursor, unique_count, inserted, updated))
                        if next_cursor is None:
                            checkpoint_status = "completed"
                        cur.execute("""
                            INSERT INTO acled_pipeline_checkpoints
                                (pipeline_name, cursor_value, status, updated_at, last_error)
                            VALUES (%s,%s,%s,NOW(),NULL)
                            ON CONFLICT (pipeline_name) DO UPDATE SET
                                cursor_value=EXCLUDED.cursor_value, status=EXCLUDED.status,
                                updated_at=NOW(), last_error=NULL
                        """, (CHECKPOINT_NAME, next_cursor, checkpoint_status))
                        cur.execute("""
                            UPDATE acled_ingestion_runs SET
                                fetched_count=fetched_count+%s,
                                inserted_count=inserted_count+%s,
                                updated_count=updated_count+%s,
                                skipped_count=skipped_count+%s
                            WHERE run_id=%s
                        """, (len(records), inserted, updated, skipped, run_id))
                pages += 1
                fetched_total += len(records)
                inserted_total += inserted
                updated_total += updated
                skipped_total += skipped
                logger.info("Page committed cursor=%s fetched=%s inserted=%s updated=%s next_cursor=%s", cursor, len(records), inserted, updated, next_cursor)
                print(f"PAGE {pages}: cursor={cursor}, fetched={len(records)}, inserted={inserted}, updated={updated}, next_cursor={next_cursor}")

            if not records or next_cursor is None:
                checkpoint_status = "completed"
                break
            cursor = next_cursor
            time.sleep(0.2)

        if args.dry_run:
            print(f"DRY RUN FINISHED: pages={pages}, fetched={fetched_total}. No database event/checkpoint/run writes were made.")
            return 0

        final_status = "completed" if checkpoint_status == "completed" else "partial"
        final_message = (
            None if final_status == "completed"
            else "Page limit reached; historical checkpoint remains resumable. This run is partial, not a completed backfill."
        )
        finish_run(
            conn, run_id, final_status, fetched_total, inserted_total,
            updated_total, skipped_total, 0, final_message,
        )
        duration_seconds = round(time.monotonic() - run_started_monotonic, 2)
        logger.info(
            "Historical run finalized: run_id=%s status=%s pages=%s fetched=%s inserted=%s updated=%s skipped=%s duration_seconds=%s checkpoint_status=%s",
            run_id, final_status, pages, fetched_total, inserted_total,
            updated_total, skipped_total, duration_seconds, checkpoint_status,
        )
        print(f"HISTORICAL CHUNK {final_status.upper()}: run_id={run_id}, pages={pages}, fetched={fetched_total}, inserted={inserted_total}, updated={updated_total}, skipped={skipped_total}, duration_seconds={duration_seconds}, checkpoint_status={checkpoint_status}")
        if checkpoint_status != "completed":
            print("Historical backfill is NOT complete yet. Rerun this command to continue from the saved database cursor.")
        else:
            print("ACLED API returned no further cursor. Historical cursor traversal is complete for the current API access/query scope.")
        return 0
    except Exception as exc:
        logger.exception("Historical DB ingestion failed")
        if not args.dry_run and run_id is not None:
            try:
                duration_seconds = round(time.monotonic() - run_started_monotonic, 2)
                finish_run(
                    conn, run_id, "failed", fetched_total, inserted_total,
                    updated_total, skipped_total, 1, str(exc),
                )
                with conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            """INSERT INTO acled_pipeline_checkpoints
                                   (pipeline_name, cursor_value, status, updated_at, last_error)
                               VALUES (%s, %s, 'failed', NOW(), %s)
                               ON CONFLICT (pipeline_name) DO UPDATE SET
                                   cursor_value=COALESCE(EXCLUDED.cursor_value, acled_pipeline_checkpoints.cursor_value),
                                   status='failed', updated_at=NOW(), last_error=EXCLUDED.last_error""",
                            (CHECKPOINT_NAME, cursor, str(exc)[:2000]),
                        )
                logger.error(
                    "Historical run finalized: run_id=%s status=failed pages=%s fetched=%s inserted=%s updated=%s skipped=%s duration_seconds=%s",
                    run_id, pages, fetched_total, inserted_total, updated_total,
                    skipped_total, duration_seconds,
                )
            except Exception:
                logger.exception("Could not finalize historical failed run")
        print(f"HISTORICAL INGESTION FAILED: {exc}", file=sys.stderr)
        return 1
    finally:
        if locked:
            release_advisory_lock(conn, LOCK_NAME)
        conn.close()
        session.close()

if __name__ == "__main__":
    raise SystemExit(main())
