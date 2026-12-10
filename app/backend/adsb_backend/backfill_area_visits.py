"""One-off: build aircraft_area_visits from the stored history (default last 7 days), oldest first.

    python -m adsb_backend.backfill_area_visits --days 7

Run it before enabling the ingestor's tracker (or any time: it resumes from where the table ends if the table already has coverage). The
ingestor replays the short gap after this on its next start.
"""
import argparse
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import psycopg2


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=float, default=7)
    ap.add_argument("--chunk-hours", type=float, default=6)
    args = ap.parse_args()
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, os.path.dirname(here))
    try:
        from dotenv import load_dotenv
        load_dotenv(os.path.join(os.path.dirname(here), ".env"))
    except Exception:
        pass
    from adsb_backend import area_tracker as at
    conn = psycopg2.connect(os.environ.get("ADSB_DATABASE_URL") or os.environ["DATABASE_URL"])
    with conn.cursor() as cur:
        at.apply_sync(cur)
    conn.commit()
    tracker, last = at.load_tracker(conn)
    now = datetime.now(timezone.utc)
    start = max(last, now - timedelta(days=args.days)) if last else now - timedelta(days=args.days)
    print(f"replaying {start.isoformat()} -> {now.isoformat()}", flush=True)
    t0 = time.time()
    fed = at.replay(conn, tracker, start, now, chunk_hours=args.chunk_hours,
                    progress=lambda t, n: print(f"  up to {t.isoformat()}  sightings {n:,}  open visits {len(tracker.open)}  {time.time() - t0:.0f}s", flush=True))
    print(f"done: {fed:,} sightings in {time.time() - t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
