import json
import os
from pathlib import Path
from datetime import datetime

import psycopg2
from acled_common import connect_db
from psycopg2.extras import Json, execute_values

BASE_DIR = Path(__file__).resolve().parent.parent
BATCH_FILE = BASE_DIR / "data/acled_historical_batch_00001_20261004_134329.json"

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

    if value == "":
        return None

    if value is None:
        return None

    if field in INTEGER_FIELDS:
        return int(value)

    if field in NUMERIC_FIELDS:
        return float(value)

    return value


def main():
    if not BATCH_FILE.is_file():
        raise FileNotFoundError(f"Batch not found: {BATCH_FILE}")

    # Parse and validate the entire file before opening a DB transaction.
    with BATCH_FILE.open("r", encoding="utf-8") as handle:
        batch = json.load(handle)

    if not isinstance(batch, dict) or not isinstance(batch.get("data"), list):
        raise ValueError("Unexpected batch format: expected an object containing a data list.")

    records = batch["data"]

    if not records:
        raise ValueError("Batch contains no records.")

    if any(not isinstance(r, dict) or not r.get("event_id_cnty") for r in records):
        raise ValueError("Batch contains a record without a valid event_id_cnty.")

    if len({r["event_id_cnty"] for r in records}) != len(records):
        raise ValueError("Duplicate event_id_cnty values within the batch; stopping safely.")

    rows = [
        tuple(normalize(record, field) for field in FIELDS)
        + (Json(record),)
        for record in records
    ]

    columns = [("source_timestamp" if field == "timestamp" else field) for field in FIELDS] + ["raw_record"]
    placeholders = "(" + ",".join(["%s"] * len(columns)) + ")"

    update_fields = [
        ("source_timestamp" if field == "timestamp" else field)
        for field in FIELDS if field != "event_id_cnty"
    ] + ["raw_record"]

    updates = ", ".join(
        f"{field} = EXCLUDED.{field}" for field in update_fields
    )

    sql = f"""
        INSERT INTO acled_events ({", ".join(columns)})
        VALUES %s
        ON CONFLICT (event_id_cnty) DO UPDATE SET
            {updates},
            last_ingested_at = NOW()
        RETURNING (xmax = 0) AS was_inserted
    """

    file_stat = BATCH_FILE.stat()
    retrieved_at = batch.get("retrieved_at")
    cursor_value = batch.get("cursor")
    batch_number = batch.get("batch_number")

    conn = connect_db()

    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT status FROM acled_imported_files WHERE file_path = %s",
                    (str(BATCH_FILE),),
                )
                existing = cur.fetchone()

                if existing and existing[0] == "completed":
                    print("This batch is already marked completed; skipping.")
                    return

                cur.execute(
                    """
                    INSERT INTO acled_imported_files
                        (file_path, batch_number, cursor_value, retrieved_at,
                         file_size_bytes, file_mtime, status, started_at)
                    VALUES (%s, %s, %s, %s, %s, %s, 'processing', NOW())
                    ON CONFLICT (file_path) DO UPDATE SET
                        status = 'processing',
                        started_at = NOW(),
                        error_message = NULL
                    """,
                    (
                        str(BATCH_FILE),
                        batch_number,
                        cursor_value,
                        retrieved_at,
                        file_stat.st_size,
                        datetime.fromtimestamp(file_stat.st_mtime),
                    ),
                )

                cur.execute("SELECT COUNT(*) FROM acled_events")
                before_count = cur.fetchone()[0]

                returned = execute_values(
                    cur,
                    sql,
                    rows,
                    template=placeholders,
                    page_size=500,
                    fetch=True,
                )

                inserted_count = sum(1 for row in returned if row[0])
                updated_count = len(returned) - inserted_count

                cur.execute("SELECT COUNT(*) FROM acled_events")
                after_count = cur.fetchone()[0]

                cur.execute(
                    """
                    UPDATE acled_imported_files
                    SET record_count = %s,
                        inserted_count = %s,
                        updated_count = %s,
                        status = 'completed',
                        completed_at = NOW()
                    WHERE file_path = %s
                    """,
                    (
                        len(records),
                        inserted_count,
                        updated_count,
                        str(BATCH_FILE),
                    ),
                )

        print(f"Batch number: {batch_number}")
        print(f"Records in JSON: {len(records)}")
        print(f"New rows reported by PostgreSQL: {inserted_count}")
        print(f"Existing rows updated: {updated_count}")
        print(f"Database rows before: {before_count}")
        print(f"Database rows after: {after_count}")
        print(f"Batch status: completed")

    finally:
        conn.close()


if __name__ == "__main__":
    main()
