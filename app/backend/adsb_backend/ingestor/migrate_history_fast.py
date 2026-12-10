#!/usr/bin/env python3
import os
import sys
import time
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

def migrate_history():
    log("Connecting to Source PostgreSQL and Destination ShaktiDB...")
    src_conn = psycopg2.connect(SRC_CONN_STR)
    dst_conn = psycopg2.connect(DST_CONN_STR)
    
    src_cur = src_conn.cursor()
    dst_cur = dst_conn.cursor()
    
    # Get ID range
    log("Fetching ID bounds from source tactical_flight_history...")
    src_cur.execute("SELECT MIN(id), MAX(id), COUNT(*) FROM flight_tracking_adsb.tactical_flight_history;")
    min_id, max_id, total_rows = src_cur.fetchone()
    log(f"Source history bounds: MIN={min_id}, MAX={max_id}, TOTAL={total_rows}")
    
    if not min_id or not max_id:
        log("No data in source table!")
        return

    # Disable indexes/triggers check if needed, set replica mode
    dst_cur.execute("SET session_replication_role = 'replica';")
    dst_conn.commit()

    chunk_size = 500000
    curr_id = min_id
    batch = 0
    copied_total = 0

    log("Starting chunked migration of tactical_flight_history...")
    start_time = time.time()

    import io

    while curr_id <= max_id:
        end_id = curr_id + chunk_size - 1
        batch += 1
        
        # Read from source into memory buffer using CSV format
        csv_buf = io.StringIO()
        query_src = f"""
            COPY (
                SELECT * FROM flight_tracking_adsb.tactical_flight_history 
                WHERE id >= {curr_id} AND id <= {end_id}
                ORDER BY id
            ) TO STDOUT WITH (FORMAT csv, HEADER false)
        """
        src_cur.copy_expert(query_src, csv_buf)
        csv_buf.seek(0)
        
        data_len = csv_buf.seek(0, io.SEEK_END)
        csv_buf.seek(0)

        if data_len > 0:
            query_dst = "COPY flight_tracking_adsb.tactical_flight_history FROM STDIN WITH (FORMAT csv, HEADER false)"
            dst_cur.copy_expert(query_dst, csv_buf)
            dst_conn.commit()
            
            # Count transferred
            copied_total += dst_cur.rowcount if dst_cur.rowcount > 0 else 0
            pct = (copied_total / total_rows) * 100 if total_rows else 0
            log(f"Batch {batch}: ID {curr_id} -> {end_id} | Copied so far: {copied_total}/{total_rows} ({pct:.1f}%)")
        else:
            log(f"Batch {batch}: ID {curr_id} -> {end_id} | (Empty range)")
        
        curr_id = end_id + 1

    # Reset sequence
    log("Resetting sequence for tactical_flight_history...")
    dst_cur.execute("""
        SELECT setval('flight_tracking_adsb.tactical_flight_history_id_seq', 
               COALESCE((SELECT MAX(id) FROM flight_tracking_adsb.tactical_flight_history), 1));
    """)
    dst_conn.commit()

    elapsed = time.time() - start_time
    log(f"✅ tactical_flight_history migration COMPLETE in {elapsed:.1f}s ({elapsed/60:.1f}m)")

    src_conn.close()
    dst_conn.close()

if __name__ == "__main__":
    migrate_history()
