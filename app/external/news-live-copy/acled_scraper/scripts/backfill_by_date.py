#!/usr/bin/env python3
"""Backfill / reconcile ACLED events by EVENT DATE (not upload timestamp).

Why: the incremental sync only sees records whose upload timestamp is newer than
its checkpoint. When ACLED lifts the 12-month recency restriction, the events
from ~Nov 2025 -> today have OLD timestamps, so incremental would never fetch
them. This script fetches a date window directly and upserts it (timestamp-guarded,
idempotent, safe to re-run).

Usage:
  python scripts/backfill_by_date.py --dry-run                  # check access, writes nothing
  python scripts/backfill_by_date.py                            # from (latest event_date - 30d) to today
  python scripts/backfill_by_date.py --from 2025-11-01         # explicit start
  python scripts/backfill_by_date.py --days 60                 # weekly reconciliation: last 60 days

It refuses to write (exit 3) if ACLED still reports a date_recency restriction
that hides part of the requested window, so you never get a silently partial load.
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import date, datetime, timedelta, timezone

from acled_common import (
    ACLED_URL, BASE_DIR, PAGE_SIZE, build_session, connect_db, create_run, fetch_json_page,
    finish_run, get_token, release_advisory_lock, try_advisory_lock, unique_records, upsert_events,
)

LOG_DIR = BASE_DIR / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s",
                    handlers=[logging.FileHandler(LOG_DIR / "backfill_by_date.log"), logging.StreamHandler(sys.stdout)])
logger = logging.getLogger("acled_pipeline")
LOCK_NAME = "acled_backfill_by_date"


def restricted_until(payload: dict) -> date | None:
    """Return the newest event_date the account may see, if a recency limit applies."""
    r = (payload.get("data_query_restrictions") or {}).get("date_recency")
    if r and r.get("date"):
        return date.fromisoformat(r["date"])
    return None


def main() -> int:
    p = argparse.ArgumentParser(description="Backfill ACLED events by event_date window")
    p.add_argument("--from", dest="start", help="start date YYYY-MM-DD")
    p.add_argument("--to", dest="end", help="end date YYYY-MM-DD (default today)")
    p.add_argument("--days", type=int, help="instead of --from: window = last N days")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--allow-restricted", action="store_true",
                   help="write even if a recency restriction hides part of the window (not recommended)")
    args = p.parse_args()

    end = date.fromisoformat(args.end) if args.end else datetime.now(timezone.utc).date()
    conn = connect_db()
    session = build_session()
    locked = False
    run_id = None
    fetched = inserted = updated = skipped = pages = 0
    try:
        if not try_advisory_lock(conn, LOCK_NAME):
            raise RuntimeError("Another backfill is already running")
        locked = True

        if args.days:
            start = end - timedelta(days=args.days)
        elif args.start:
            start = date.fromisoformat(args.start)
        else:
            with conn.cursor() as cur:
                cur.execute("SELECT max(event_date) FROM acled_events")
                latest = cur.fetchone()[0]
            conn.commit()
            start = (latest - timedelta(days=30)) if latest else date(2018, 1, 1)
        if start > end:
            raise RuntimeError(f"Start {start} is after end {end}")
        logger.info("Backfill window %s -> %s dry_run=%s", start, end, args.dry_run)

        token = get_token(session)
        if not args.dry_run:
            run_id = create_run(conn, "historical")

        cursor, seen = 0, set()
        while True:
            payload = fetch_json_page(session, token, ACLED_URL, {
                "limit": PAGE_SIZE,
                "event_date": f"{start.isoformat()}|{end.isoformat()}",
                "event_date_where": "BETWEEN",
                "cursor": cursor,
            })
            limit_date = restricted_until(payload)
            if limit_date and limit_date < end and not args.allow_restricted:
                logger.error("ACLED still restricts data to events on/before %s; window ends %s. "
                             "Nothing written. Ask ACLED to lift the recency limit.", limit_date, end)
                if run_id is not None:
                    finish_run(conn, run_id, "failed", 0, 0, 0, 0, 1, f"recency restriction until {limit_date}")
                return 3
            records = payload["data"]
            if "next_cursor" not in payload:
                raise RuntimeError("ACLED response omitted next_cursor; refusing to continue")
            nxt = payload.get("next_cursor")
            nxt = int(nxt) if (records and nxt is not None) else None
            if nxt is not None:
                if nxt == cursor or nxt in seen:
                    raise RuntimeError(f"Repeated API cursor detected: {nxt}")
                seen.add(nxt)

            pages += 1
            fetched += len(records)
            if args.dry_run:
                print(f"DRY RUN page {pages}: fetched={len(records)} unique={len(unique_records(records))} next={nxt}")
            else:
                with conn:
                    i, u, s = upsert_events(conn, records)
                    with conn.cursor() as cur:
                        cur.execute("""UPDATE acled_ingestion_runs SET fetched_count=fetched_count+%s,
                            inserted_count=inserted_count+%s, updated_count=updated_count+%s,
                            skipped_count=skipped_count+%s WHERE run_id=%s""",
                                    (len(records), i, u, s, run_id))
                inserted += i; updated += u; skipped += s
                logger.info("Backfill page=%s fetched=%s inserted=%s updated=%s next=%s",
                            pages, len(records), i, u, nxt)
            if nxt is None:
                break
            cursor = nxt
            time.sleep(0.2)

        if not args.dry_run:
            finish_run(conn, run_id, "completed", fetched, inserted, updated, skipped, 0)
        print(f"BACKFILL {'DRY RUN ' if args.dry_run else ''}DONE: {start}..{end} pages={pages} "
              f"fetched={fetched} inserted={inserted} updated={updated} skipped={skipped}")
        return 0
    except Exception as exc:
        logger.exception("Backfill failed")
        if run_id is not None:
            try:
                finish_run(conn, run_id, "failed", fetched, inserted, updated, skipped, 1, str(exc))
            except Exception:
                logger.exception("Could not finalize failed run")
        print(f"BACKFILL FAILED: {exc}", file=sys.stderr)
        return 1
    finally:
        if locked:
            release_advisory_lock(conn, LOCK_NAME)
        conn.close()
        session.close()


if __name__ == "__main__":
    raise SystemExit(main())
