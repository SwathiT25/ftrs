
import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

import psycopg2
from acled_common import connect_db
from psycopg2.extras import Json, execute_values


BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"

FIELDS = [
    "event_id_cnty", "event_date", "year", "time_precision",
    "disorder_type", "event_type", "sub_event_type", "actor1",
    "assoc_actor_1", "inter1", "actor2", "assoc_actor_2",
    "inter2", "interaction", "civilian_targeting", "iso",
    "region", "country", "admin1", "admin2", "admin3",
    "location", "latitude", "longitude", "geo_precision",
    "source", "source_scale", "notes", "fatalities", "tags",
    "timestamp",
]

INTEGER_FIELDS = {
    "year", "iso", "geo_precision", "fatalities", "timestamp"
}
NUMERIC_FIELDS = {"latitude", "longitude"}


def normalize(record, field):
    value = record.get(field)

    if value is None or value == "":
        return None

    if field in INTEGER_FIELDS:
        return int(value)

    if field in NUMERIC_FIELDS:
        return float(value)

    return value


def load_batch(path):
    with path.open("r", encoding="utf-8") as handle:
        batch = json.load(handle)

    if not isinstance(batch, dict) or not isinstance(batch.get("data"), list):
        raise ValueError("Unexpected JSON format")

    records = batch["data"]

    if not records:
        raise ValueError("Batch contains no records")

    expected_count = batch.get("record_count")
    if expected_count is not None and int(expected_count) != len(records):
        raise ValueError(
            f"record_count mismatch: expected {expected_count}, "
            f"got {len(records)}"
        )

    for record in records:
        if not isinstance(record, dict) or not record.get("event_id_cnty"):
            raise ValueError("Record missing event_id_cnty")

    ids = [record["event_id_cnty"] for record in records]

    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate event_id_cnty values within batch")

    return batch, records


def batch_number_from_name(path):
    try:
        return int(path.name.split("_")[3])
    except (IndexError, ValueError):
        return None


def import_batch(conn, path, dry_run=False):
    file_stat = path.stat()

    try:
        batch, records = load_batch(path)
    except Exception as exc:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO acled_imported_files
                        (file_path, batch_number, file_size_bytes,
                         file_mtime, record_count, status,
                         started_at, completed_at, error_message)
                    VALUES (%s, %s, %s, %s, 0, 'failed', NOW(), NOW(), %s)
                    ON CONFLICT (file_path) DO UPDATE SET
                        status = 'failed',
                        completed_at = NOW(),
                        error_message = EXCLUDED.error_message
                    WHERE acled_imported_files.status <> 'completed'
                    """,
                    (
                        str(path),
                        batch_number_from_name(path),
                        file_stat.st_size,
                        datetime.fromtimestamp(
                            file_stat.st_mtime
                        ).astimezone(),
                        str(exc)[:2000],
                    ),
                )

        print(f"FAILED {path.name}: {exc}")
        return {
            "status": "failed",
            "fetched": 0,
            "inserted": 0,
            "updated": 0,
        }

    batch_number = batch.get(
        "batch_number",
        batch_number_from_name(path),
    )

    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT status
                FROM acled_imported_files
                WHERE file_path = %s
                """,
                (str(path),),
            )
            existing = cur.fetchone()

            if existing and existing[0] == "completed":
                print(f"SKIP batch {batch_number}: already completed")
                return {
                    "status": "skipped",
                    "fetched": len(records),
                    "inserted": 0,
                    "updated": 0,
                }

            if dry_run:
                print(
                    f"DRY RUN batch {batch_number}: "
                    f"{len(records)} records validated"
                )
                return {
                    "status": "validated",
                    "fetched": len(records),
                    "inserted": 0,
                    "updated": 0,
                }

            cur.execute(
                """
                INSERT INTO acled_imported_files
                    (file_path, batch_number, cursor_value, retrieved_at,
                     file_size_bytes, file_mtime, status, started_at,
                     error_message)
                VALUES (%s, %s, %s, %s, %s, %s,
                        'processing', NOW(), NULL)
                ON CONFLICT (file_path) DO UPDATE SET
                    status = 'processing',
                    started_at = NOW(),
                    error_message = NULL
                """,
                (
                    str(path),
                    batch_number,
                    batch.get("cursor"),
                    batch.get("retrieved_at"),
                    file_stat.st_size,
                    datetime.fromtimestamp(
                        file_stat.st_mtime
                    ).astimezone(),
                ),
            )

            columns = [
                "source_timestamp" if field == "timestamp" else field
                for field in FIELDS
            ] + ["raw_record"]

            update_fields = [
                "source_timestamp" if field == "timestamp" else field
                for field in FIELDS
                if field != "event_id_cnty"
            ] + ["raw_record"]

            updates = ", ".join(
                f"{field} = EXCLUDED.{field}"
                for field in update_fields
            )

            sql = f"""
                INSERT INTO acled_events ({", ".join(columns)})
                VALUES %s
                ON CONFLICT (event_id_cnty) DO UPDATE SET
                    {updates},
                    last_ingested_at = NOW()
                RETURNING (xmax = 0) AS was_inserted
            """

            rows = [
                tuple(normalize(record, field) for field in FIELDS)
                + (Json(record),)
                for record in records
            ]

            returned = execute_values(
                cur,
                sql,
                rows,
                template="(" + ",".join(["%s"] * len(columns)) + ")",
                page_size=500,
                fetch=True,
            )

            inserted = sum(1 for row in returned if row[0])
            updated = len(returned) - inserted

            cur.execute(
                """
                UPDATE acled_imported_files
                SET record_count = %s,
                    inserted_count = %s,
                    updated_count = %s,
                    status = 'completed',
                    completed_at = NOW(),
                    error_message = NULL
                WHERE file_path = %s
                """,
                (
                    len(records),
                    inserted,
                    updated,
                    str(path),
                ),
            )

    print(
        f"COMPLETED batch {batch_number}: "
        f"fetched={len(records)}, inserted={inserted}, "
        f"updated={updated}"
    )

    return {
        "status": "completed",
        "fetched": len(records),
        "inserted": inserted,
        "updated": updated,
    }


def main():
    parser = argparse.ArgumentParser(
        description="Import historical ACLED JSON batches into PostgreSQL."
    )
    parser.add_argument("--start", type=int, default=1)
    parser.add_argument("--end", type=int, default=356)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if args.start < 1 or args.end < args.start:
        parser.error("Provide a valid batch range.")

    files = []

    for path in DATA_DIR.glob("acled_historical_batch_*.json"):
        number = batch_number_from_name(path)

        if number is not None and args.start <= number <= args.end:
            files.append((number, path))

    files.sort(key=lambda item: item[0])

    if not files:
        print("No batch files found in the requested range.")
        sys.exit(1)

    conn = connect_db()
    run_id = None

    totals = {
        "fetched": 0,
        "inserted": 0,
        "updated": 0,
        "skipped": 0,
        "failed": 0,
    }

    try:
        if not args.dry_run:
            with conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO acled_ingestion_runs
                            (pipeline_type, status, metadata)
                        VALUES ('historical', 'running', %s)
                        RETURNING run_id
                        """,
                        (
                            Json({
                                "batch_start": args.start,
                                "batch_end": args.end,
                            }),
                        ),
                    )
                    run_id = cur.fetchone()[0]

        for _, path in files:
            result = import_batch(conn, path, args.dry_run)

            totals["fetched"] += result["fetched"]

            if result["status"] == "completed":
                totals["inserted"] += result["inserted"]
                totals["updated"] += result["updated"]

            elif result["status"] == "skipped":
                totals["skipped"] += result["fetched"]

            elif result["status"] == "failed":
                totals["failed"] += 1

        print("\nImport summary")

        for key, value in totals.items():
            print(f"{key}: {value}")

        if run_id is not None:
            status = (
                "completed" if totals["failed"] == 0 else "failed"
            )

            with conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE acled_ingestion_runs
                        SET status = %s,
                            finished_at = NOW(),
                            fetched_count = %s,
                            inserted_count = %s,
                            updated_count = %s,
                            skipped_count = %s,
                            failed_count = %s,
                            error_message = %s
                        WHERE run_id = %s
                        """,
                        (
                            status,
                            totals["fetched"],
                            totals["inserted"],
                            totals["updated"],
                            totals["skipped"],
                            totals["failed"],
                            (
                                "One or more batches failed; inspect "
                                "acled_imported_files for details."
                                if totals["failed"]
                                else None
                            ),
                            run_id,
                        ),
                    )

    finally:
        conn.close()


if __name__ == "__main__":
    main()
