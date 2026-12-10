#!/usr/bin/env python3
"""Collect UCDP GED Candidate Events (free API, needs a token) into raw.ucdp_events.

Needs UCDP_TOKEN in .env (request a free token from UCDP). Written against UCDP's
documented API shape but NOT yet tested with a live token - run --dry-run first.

  python scripts/run_ucdp_ingestion.py --dry-run          # fetch + validate, no DB writes
  python scripts/run_ucdp_ingestion.py                    # from (latest stored date - 45d) to today
  python scripts/run_ucdp_ingestion.py --from 2026-01-01  # explicit start (use once for 2026 backfill)

Idempotent upsert on UCDP event id; safe to re-run. Candidate data is revised
by UCDP, so each run re-reads the last 45 days.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone

from dotenv import load_dotenv
from psycopg2.extras import Json, execute_values

from acled_common import BASE_DIR, build_session, connect_db, release_advisory_lock, try_advisory_lock

API = "https://ucdpapi.pcr.uu.se/api/gedevents/{version}"
LOG_DIR = BASE_DIR / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s",
                    handlers=[logging.FileHandler(LOG_DIR / "ucdp_ingestion.log"), logging.StreamHandler(sys.stdout)])
logger = logging.getLogger("ucdp_pipeline")
LOCK = "ucdp_ingestion"
PAGE = 1000

DDL = """
CREATE TABLE IF NOT EXISTS raw.ucdp_events (
    id                bigint PRIMARY KEY,
    relid             text,
    year              integer,
    type_of_violence  integer,
    conflict_name     text,
    dyad_name         text,
    side_a            text,
    side_b            text,
    country           text,
    region            text,
    adm_1             text,
    adm_2             text,
    where_description text,
    latitude          numeric(10,6),
    longitude         numeric(10,6),
    date_start        date,
    date_end          date,
    best              integer,
    high              integer,
    low               integer,
    deaths_civilians  integer,
    source_headline   text,
    source_article    text,
    api_version       text,
    raw_record        jsonb NOT NULL,
    first_ingested_at timestamptz NOT NULL DEFAULT now(),
    last_ingested_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_ucdp_events_date    ON raw.ucdp_events (date_start);
CREATE INDEX IF NOT EXISTS idx_ucdp_events_country ON raw.ucdp_events (country);
"""
COLS = ["id", "relid", "year", "type_of_violence", "conflict_name", "dyad_name", "side_a", "side_b",
        "country", "region", "adm_1", "adm_2", "where_description", "latitude", "longitude",
        "date_start", "date_end", "best", "high", "low", "deaths_civilians",
        "source_headline", "source_article"]
INTS = {"id", "year", "type_of_violence", "best", "high", "low", "deaths_civilians"}
FLOATS = {"latitude", "longitude"}
DATES = {"date_start", "date_end"}


def conv(rec: dict, col: str):
    v = rec.get(col)
    if v is None or v == "":
        return None
    if col in INTS:
        return int(float(v))
    if col in FLOATS:
        return float(v)
    if col in DATES:
        return str(v)[:10]
    return v


def candidate_versions(today: date) -> list[str]:
    """Candidate releases are named YY.0.M (monthly); try newest first."""
    out, y, m = [], today.year, today.month
    for _ in range(4):
        out.append(f"{y % 100}.0.{m}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return out


def get(session, url, token, params):
    r = session.get(url, headers={"x-ucdp-access-token": token}, params=params, timeout=(15, 90))
    if r.status_code == 401:
        raise RuntimeError("UCDP rejected the token (401). Check UCDP_TOKEN in .env")
    return r


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="start")
    ap.add_argument("--to", dest="end")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    load_dotenv(BASE_DIR / ".env")
    token = os.getenv("UCDP_TOKEN")
    if not token:
        print("UCDP FAILED: UCDP_TOKEN is not set in .env (request a free token from UCDP, then add UCDP_TOKEN=...)",
              file=sys.stderr)
        return 2

    today = datetime.now(timezone.utc).date()
    end = date.fromisoformat(args.end) if args.end else today
    conn = connect_db()
    session = build_session()
    locked = False
    fetched = upserted = pages = 0
    try:
        if not try_advisory_lock(conn, LOCK):
            raise RuntimeError("Another UCDP run is already active")
        locked = True
        if not args.dry_run:
            with conn, conn.cursor() as cur:
                cur.execute(DDL)
        if args.start:
            start = date.fromisoformat(args.start)
        else:
            with conn.cursor() as cur:
                try:
                    cur.execute("SELECT max(date_start) FROM raw.ucdp_events")
                    latest = cur.fetchone()[0]
                except Exception:
                    conn.rollback(); latest = None
            conn.commit()
            start = (latest - timedelta(days=45)) if latest else date(today.year, 1, 1)
        logger.info("UCDP window %s -> %s dry_run=%s", start, end, args.dry_run)

        version = None
        for v in candidate_versions(today):
            r = get(session, API.format(version=v), token, {"pagesize": 1, "page": 0})
            if r.status_code == 200:
                version = v
                break
            logger.info("version %s -> HTTP %s", v, r.status_code)
        if not version:
            raise RuntimeError("No UCDP candidate version answered; check the version/name on UCDP's API page")
        logger.info("Using UCDP candidate version %s", version)

        page = 0
        while True:
            r = get(session, API.format(version=version), token,
                    {"pagesize": PAGE, "page": page, "StartDate": start.isoformat(), "EndDate": end.isoformat()})
            r.raise_for_status()
            body = r.json()
            rows = body.get("Result")
            if not isinstance(rows, list):
                raise RuntimeError("Unexpected UCDP response (no Result list)")
            fetched += len(rows)
            pages += 1
            if rows and not args.dry_run:
                data = [tuple(conv(x, c) for c in COLS) + (version, Json(x)) for x in rows]
                sql = f"""INSERT INTO raw.ucdp_events ({', '.join(COLS)}, api_version, raw_record) VALUES %s
                          ON CONFLICT (id) DO UPDATE SET
                          {', '.join(f'{c}=EXCLUDED.{c}' for c in COLS if c != 'id')},
                          api_version=EXCLUDED.api_version, raw_record=EXCLUDED.raw_record, last_ingested_at=now()"""
                with conn, conn.cursor() as cur:
                    execute_values(cur, sql, data, page_size=500)
                upserted += len(rows)
            logger.info("UCDP page=%s fetched=%s total_pages=%s", page, len(rows), body.get("TotalPages"))
            total_pages = int(body.get("TotalPages") or 0)
            page += 1
            if not rows or page >= total_pages:
                break
            time.sleep(0.3)
        print(f"UCDP {'DRY RUN ' if args.dry_run else ''}DONE: version={version} pages={pages} fetched={fetched} upserted={upserted}")
        return 0
    except Exception as exc:
        logger.exception("UCDP ingestion failed")
        print(f"UCDP FAILED: {exc}", file=sys.stderr)
        return 1
    finally:
        if locked:
            release_advisory_lock(conn, LOCK)
        conn.close()
        session.close()


if __name__ == "__main__":
    raise SystemExit(main())
