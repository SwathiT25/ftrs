#!/usr/bin/env python3
"""Import ACLED website exports (CSV) into raw.acled_events.

Use when the API is restricted but the myACLED Data Export Tool gives you
2026 / weekly files. Same timestamp-guarded upsert as the API pipeline, so it is
idempotent: re-importing a file, or overlapping weekly files, never duplicates
rows or overwrites newer data with older data.

Usage:
  python scripts/import_csv.py --dry-run  ~/Downloads/acled_2026.csv     # validate only, no DB connection
  python scripts/import_csv.py            ~/Downloads/acled_*.csv        # import one or more files
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import sys
from datetime import datetime
from pathlib import Path

from acled_common import (
    BASE_DIR, FIELDS, connect_db, create_run, finish_run, release_advisory_lock,
    try_advisory_lock, upsert_events,
)

LOG_DIR = BASE_DIR / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s",
                    handlers=[logging.FileHandler(LOG_DIR / "csv_import.log"), logging.StreamHandler(sys.stdout)])
logger = logging.getLogger("acled_pipeline")
CHUNK = 5000  # same page size as the API batches
DATA_DIR = BASE_DIR / "data"
INT_FIELDS = ("year", "iso", "geo_precision", "fatalities", "timestamp")


def to_api_record(row: dict) -> dict:
    """Convert a CSV row to the exact JSON shape the ACLED API returns
    (ints for year/iso/geo_precision/fatalities/timestamp, lat/lon as strings,
    tags null, other empties as "")."""
    rec = {}
    for field in FIELDS:
        v = row.get(field)
        v = None if v is None else str(v).strip()
        if field in INT_FIELDS:
            rec[field] = int(float(v)) if v not in (None, "") else None
        elif field == "tags":
            rec[field] = v if v else None
        else:
            rec[field] = v if v is not None else ""
    return rec


def write_json_batch(records: list, batch_number: int) -> Path:
    """Write a batch file in the same layout as the API downloader (atomic write)."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = DATA_DIR / f"acled_csv_import_batch_{batch_number:05d}_{ts}.json"
    tmp = out.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump({"batch_number": batch_number, "cursor": None, "record_count": len(records),
                   "retrieved_at": datetime.now().isoformat(), "source": "csv_export",
                   "data": records}, f, ensure_ascii=False, indent=2)
    tmp.replace(out)
    return out
REQUIRED = {"event_id_cnty", "event_date", "timestamp"}


def read_rows(path: Path):
    """Yield (full_row_dict, line_no). Auto-detects tab/comma/semicolon delimiter (web exports
    pasted from a sheet are tab-separated); keeps ALL columns so new ACLED fields survive."""
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        first = handle.readline()
        handle.seek(0)
        delim = max(("\t", ",", ";"), key=first.count)
        reader = csv.DictReader(handle, delimiter=delim)
        header = {(h or "").strip() for h in (reader.fieldnames or [])}
        missing = REQUIRED - header
        if missing:
            raise ValueError(f"{path.name}: missing required column(s): {', '.join(sorted(missing))}. "
                             "Export must include event_id_cnty, event_date and timestamp.")
        for line_no, raw in enumerate(reader, start=2):
            yield {k.strip(): (v.strip() if isinstance(v, str) else v) for k, v in raw.items() if k}, line_no


def main() -> int:
    ap = argparse.ArgumentParser(description="Import ACLED CSV export(s)")
    ap.add_argument("files", nargs="+", type=Path)
    ap.add_argument("--dry-run", action="store_true", help="validate only; no DB connection or writes")
    ap.add_argument("--no-json", action="store_true", help="do not save JSON batch files in data/")
    args = ap.parse_args()

    conn = run_id = None
    locked = False
    total = bad = inserted = updated = skipped = 0
    batch_no = 0
    min_date, max_date = "9999", ""
    try:
        if not args.dry_run:
            conn = connect_db()
            if not try_advisory_lock(conn, "acled_csv_import"):
                raise RuntimeError("Another CSV import is already running")
            locked = True
            run_id = create_run(conn, "historical")

        for path in args.files:
            if not path.is_file():
                raise FileNotFoundError(path)
            batch, file_rows, file_bad = [], 0, 0

            def flush():
                nonlocal inserted, updated, skipped, batch_no
                if not batch or args.dry_run:
                    batch.clear(); return
                batch_no += 1
                if not args.no_json:
                    logger.info("Saved %s", write_json_batch(batch, batch_no).name)
                with conn:
                    i, u, s = upsert_events(conn, batch)
                    with conn.cursor() as cur:
                        cur.execute("""UPDATE acled_ingestion_runs SET fetched_count=fetched_count+%s,
                            inserted_count=inserted_count+%s, updated_count=updated_count+%s,
                            skipped_count=skipped_count+%s WHERE run_id=%s""",
                                    (len(batch), i, u, s, run_id))
                inserted += i; updated += u; skipped += s
                batch.clear()

            for rec, line_no in read_rows(path):
                rec = {k: (v if v not in ("", None) else None) for k, v in rec.items()}
                try:
                    if not rec["event_id_cnty"] or not rec["event_date"] or not rec["timestamp"]:
                        raise ValueError("missing event_id_cnty/event_date/timestamp")
                    int(rec["timestamp"]);
                    if rec.get("year"): int(rec["year"])
                    if rec.get("latitude"): float(rec["latitude"])
                    if rec.get("longitude"): float(rec["longitude"])
                    if rec.get("fatalities"): int(float(rec["fatalities"]))
                except (ValueError, TypeError) as exc:
                    file_bad += 1
                    logger.warning("%s line %s skipped: %s", path.name, line_no, exc)
                    continue
                if rec.get("fatalities"): rec["fatalities"] = str(int(float(rec["fatalities"])))
                file_rows += 1
                min_date, max_date = min(min_date, rec["event_date"]), max(max_date, rec["event_date"])
                batch.append(rec)
                if len(batch) >= CHUNK:
                    flush()
            flush()
            total += file_rows; bad += file_bad
            logger.info("%s: valid_rows=%s bad_rows=%s", path.name, file_rows, file_bad)

        if run_id is not None:
            finish_run(conn, run_id, "completed" if not bad else "completed", total, inserted, updated, skipped, bad)
        print(f"CSV IMPORT {'DRY RUN ' if args.dry_run else ''}DONE: files={len(args.files)} valid={total} bad={bad} "
              f"inserted={inserted} updated={updated} skipped={skipped} dates={min_date}..{max_date}")
        return 0 if total else 1
    except Exception as exc:
        logger.exception("CSV import failed")
        if run_id is not None:
            try:
                finish_run(conn, run_id, "failed", total, inserted, updated, skipped, bad + 1, str(exc))
            except Exception:
                logger.exception("Could not finalize failed run")
        print(f"CSV IMPORT FAILED: {exc}", file=sys.stderr)
        return 1
    finally:
        if conn is not None:
            if locked:
                release_advisory_lock(conn, "acled_csv_import")
            conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
