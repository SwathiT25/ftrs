#!/usr/bin/env python3
import os
import sys
import time
import io
import psycopg2

# One-off migration script, run manually -- credentials come from the
# environment only, never hardcoded in source.
SRC_CONN_STR = os.environ.get("MIGRATE_SRC_CONN_STR")
DST_CONN_STR = os.environ.get("MIGRATE_DST_CONN_STR")
if not SRC_CONN_STR or not DST_CONN_STR:
    raise SystemExit(
        "MIGRATE_SRC_CONN_STR and MIGRATE_DST_CONN_STR must both be set, e.g. "
        "'host=... port=... dbname=... user=... password=...'"
    )

def log(msg):
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)

def migrate_remaining_predictions():
    log("Connecting to Source PostgreSQL and Destination ShaktiDB...")
    src_conn = psycopg2.connect(SRC_CONN_STR)
    dst_conn = psycopg2.connect(DST_CONN_STR)
    
    src_cur = src_conn.cursor()
    dst_cur = dst_conn.cursor()

    # Get max ID in ShaktiDB predictions table
    dst_cur.execute("SELECT MAX(id) FROM flight_tracking_adsb.tactical_flight_predictions;")
    dst_max_id = dst_cur.fetchone()[0] or 0
    start_id = dst_max_id + 1

    src_cur.execute("SELECT MAX(id), COUNT(*) FROM flight_tracking_adsb.tactical_flight_predictions;")
    src_max_id, src_total_rows = src_cur.fetchone()

    log(f"ShaktiDB max predictions ID: {dst_max_id}")
    log(f"Source predictions max ID: {src_max_id}, total source rows: {src_total_rows}")

    if start_id > src_max_id:
        log("✅ Predictions table is ALREADY fully migrated!")
        return

    log(f"Resuming predictions migration from ID {start_id} up to {src_max_id}...")

    dst_cur.execute("SET session_replication_role = 'replica';")
    dst_conn.commit()

    chunk_size = 500000
    curr_id = start_id
    batch = 0
    start_time = time.time()

    while curr_id <= src_max_id:
        end_id = curr_id + chunk_size - 1
        batch += 1
        
        csv_buf = io.StringIO()
        query_src = f"""
            COPY (
                SELECT * FROM flight_tracking_adsb.tactical_flight_predictions 
                WHERE id >= {curr_id} AND id <= {end_id}
                ORDER BY id
            ) TO STDOUT WITH (FORMAT csv, HEADER false)
        """
        src_cur.copy_expert(query_src, csv_buf)
        csv_buf.seek(0)
        
        data_len = csv_buf.seek(0, io.SEEK_END)
        csv_buf.seek(0)

        if data_len > 0:
            query_dst = "COPY flight_tracking_adsb.tactical_flight_predictions FROM STDIN WITH (FORMAT csv, HEADER false)"
            dst_cur.copy_expert(query_dst, csv_buf)
            dst_conn.commit()
            
            dst_cur.execute("SELECT COUNT(*) FROM flight_tracking_adsb.tactical_flight_predictions;")
            curr_dst_count = dst_cur.fetchone()[0]
            pct = (curr_dst_count / src_total_rows) * 100
            log(f"Batch {batch}: ID {curr_id} -> {end_id} | Total in ShaktiDB: {curr_dst_count}/{src_total_rows} ({pct:.1f}%)")
        else:
            log(f"Batch {batch}: ID {curr_id} -> {end_id} | (Empty range)")
        
        curr_id = end_id + 1

    log("Resetting sequence for tactical_flight_predictions...")
    dst_cur.execute("""
        SELECT setval('flight_tracking_adsb.tactical_flight_predictions_id_seq', 
               COALESCE((SELECT MAX(id) FROM flight_tracking_adsb.tactical_flight_predictions), 1));
    """)
    dst_conn.commit()

    elapsed = time.time() - start_time
    log(f"✅ tactical_flight_predictions migration COMPLETE in {elapsed:.1f}s ({elapsed/60:.1f}m)")

    src_conn.close()
    dst_conn.close()

if __name__ == "__main__":
    migrate_remaining_predictions()
