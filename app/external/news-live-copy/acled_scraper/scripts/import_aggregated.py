#!/usr/bin/env python3
"""Import ACLED *aggregated weekly* CSV exports into raw.acled_weekly_aggregated.

This is NOT event-level data (no event IDs), so it goes in its own table and never
touches raw.acled_events. Re-importing a week replaces that week's rows (ACLED revises).

  python scripts/import_aggregated.py --dry-run "ACLED Data_....csv"
  python scripts/import_aggregated.py "ACLED Data_....csv" [more.csv ...]
"""
from __future__ import annotations

import argparse
import csv
import logging
import sys
from pathlib import Path

from psycopg2.extras import execute_values

from acled_common import BASE_DIR, connect_db, release_advisory_lock, try_advisory_lock

LOG_DIR = BASE_DIR / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s",
                    handlers=[logging.FileHandler(LOG_DIR / "aggregated_import.log"), logging.StreamHandler(sys.stdout)])
logger = logging.getLogger("acled_pipeline")
REQUIRED = {"week", "country", "event_type", "sub_event_type", "events", "fatalities"}

DDL = """
CREATE TABLE IF NOT EXISTS raw.acled_weekly_aggregated (
    week                date        NOT NULL,
    region              text,
    country             text        NOT NULL,
    admin1              text        NOT NULL DEFAULT '',
    event_type          text        NOT NULL,
    sub_event_type      text        NOT NULL,
    disorder_type       text,
    events              integer     NOT NULL,
    fatalities          integer     NOT NULL,
    population_exposure text,
    centroid_latitude   numeric(10,6),
    centroid_longitude  numeric(10,6),
    source_file         text,
    first_ingested_at   timestamptz NOT NULL DEFAULT now(),
    last_ingested_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (week, country, admin1, event_type, sub_event_type)
);
CREATE INDEX IF NOT EXISTS idx_acled_weekly_week    ON raw.acled_weekly_aggregated (week);
CREATE INDEX IF NOT EXISTS idx_acled_weekly_country ON raw.acled_weekly_aggregated (country);
"""
COLS = ["week", "region", "country", "admin1", "event_type", "sub_event_type", "disorder_type",
        "events", "fatalities", "population_exposure", "centroid_latitude", "centroid_longitude", "source_file"]


def read_rows(path: Path):
    with path.open("r", encoding="utf-8-sig", newline="") as h:
        first = h.readline(); h.seek(0)
        reader = csv.DictReader(h, delimiter=max(("\t", ",", ";"), key=first.count))
        header = {(c or "").strip() for c in (reader.fieldnames or [])}
        if REQUIRED - header:
            raise ValueError(f"{path.name}: missing column(s) {sorted(REQUIRED - header)}. "
                             "If it has event_id_cnty it is event-level: use import_csv.py instead.")
        for n, raw in enumerate(reader, start=2):
            yield {k.strip(): (v.strip() if isinstance(v, str) else v) for k, v in raw.items() if k}, n


def clean(row: dict, source: str) -> tuple:
    def num(k, cast):
        v = row.get(k)
        return cast(float(v)) if v not in (None, "") else None
    return (row["week"][:10], row.get("region") or None, row["country"], row.get("admin1") or "",
            row["event_type"], row["sub_event_type"], row.get("disorder_type") or None,
            num("events", int), num("fatalities", int), row.get("population_exposure") or None,
            num("centroid_latitude", float), num("centroid_longitude", float), source)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+", type=Path)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    conn, locked = None, False
    total = bad = upserted = 0
    weeks: set[str] = set()
    ev = fa = 0
    try:
        if not args.dry_run:
            conn = connect_db()
            if not try_advisory_lock(conn, "acled_aggregated_import"):
                raise RuntimeError("Another aggregated import is running")
            locked = True
            with conn, conn.cursor() as cur:
                cur.execute(DDL)
        for path in args.files:
            if not path.is_file():
                raise FileNotFoundError(path)
            rows = []
            for row, n in read_rows(path):
                try:
                    r = clean(row, path.name)
                    if r[7] is None or r[8] is None:
                        raise ValueError("events/fatalities missing")
                except (KeyError, ValueError, TypeError) as exc:
                    bad += 1
                    logger.warning("%s line %s skipped: %s", path.name, n, exc)
                    continue
                rows.append(r); weeks.add(r[0]); ev += r[7]; fa += r[8]
            total += len(rows)
            if rows and not args.dry_run:
                # Duplicate keys inside one file would break ON CONFLICT: sum them.
                merged: dict[tuple, list] = {}
                for r in rows:
                    k = (r[0], r[2], r[3], r[4], r[5])
                    if k in merged:
                        merged[k][7] += r[7]; merged[k][8] += r[8]
                    else:
                        merged[k] = list(r)
                sql = f"""INSERT INTO raw.acled_weekly_aggregated ({', '.join(COLS)}) VALUES %s
                          ON CONFLICT (week, country, admin1, event_type, sub_event_type) DO UPDATE SET
                          region=EXCLUDED.region, disorder_type=EXCLUDED.disorder_type, events=EXCLUDED.events,
                          fatalities=EXCLUDED.fatalities, population_exposure=EXCLUDED.population_exposure,
                          centroid_latitude=EXCLUDED.centroid_latitude, centroid_longitude=EXCLUDED.centroid_longitude,
                          source_file=EXCLUDED.source_file, last_ingested_at=now()"""
                with conn, conn.cursor() as cur:
                    execute_values(cur, sql, [tuple(v) for v in merged.values()], page_size=1000)
                upserted += len(merged)
            logger.info("%s: valid_rows=%s", path.name, len(rows))
        print(f"AGGREGATED IMPORT {'DRY RUN ' if args.dry_run else ''}DONE: valid={total} bad={bad} "
              f"upserted={upserted} weeks={sorted(weeks)} events={ev} fatalities={fa}")
        return 0 if total else 1
    except Exception as exc:
        logger.exception("Aggregated import failed")
        print(f"AGGREGATED IMPORT FAILED: {exc}", file=sys.stderr)
        return 1
    finally:
        if conn is not None:
            if locked:
                release_advisory_lock(conn, "acled_aggregated_import")
            conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
