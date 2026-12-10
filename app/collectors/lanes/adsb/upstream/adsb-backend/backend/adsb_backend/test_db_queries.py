import asyncio
import asyncpg
import time
import sys
import os

# Ad-hoc dev script -- credential comes from the environment only.
DB_URL = os.environ["SHAKTI_DB_URL"]

async def main():
    print("--- [STARTING DB QUERY TESTS] ---", flush=True)
    conn = await asyncpg.connect(DB_URL)
    
    print("--- Testing Case 1: Uppercase Hex Search ---", flush=True)
    t0 = time.time()
    rows = await conn.fetch("""
        SELECT hex, callsign FROM flight_tracking_adsb.tactical_flight_history 
        WHERE hex LIKE '78A012%' LIMIT 10
    """)
    t1 = time.time()
    print(f"WHERE hex LIKE '78A012%' returned {len(rows)} rows in {t1-t0:.2f}s", flush=True)

    rows_lower = await conn.fetch("""
        SELECT hex, callsign FROM flight_tracking_adsb.tactical_flight_history 
        WHERE LOWER(hex) LIKE LOWER('78A012%') LIMIT 10
    """)
    t2 = time.time()
    print(f"WHERE LOWER(hex) LIKE LOWER('78A012%') returned {len(rows_lower)} rows in {t2-t1:.2f}s", flush=True)

    print("\n--- Testing Case 2: Historical Flight older than 24h ---", flush=True)
    old_row = await conn.fetchrow("""
        SELECT hex, timestamp FROM flight_tracking_adsb.tactical_flight_history 
        WHERE timestamp < NOW() - INTERVAL '25 hours' LIMIT 1
    """)
    if old_row:
        hex_val = old_row['hex']
        r_24 = await conn.fetch("""
            SELECT hex, timestamp FROM flight_tracking_adsb.tactical_flight_history 
            WHERE LOWER(hex) = $1 AND timestamp > NOW() - INTERVAL '24 hours'
        """, hex_val)
        r_full = await conn.fetch("""
            SELECT hex, timestamp FROM flight_tracking_adsb.tactical_flight_history 
            WHERE LOWER(hex) = $1
            ORDER BY timestamp DESC LIMIT 500
        """, hex_val)
        print(f"Flight hex='{hex_val}' (recorded at {old_row['timestamp']}):", flush=True)
        print(f"  - 24h window search returned: {len(r_24)} points (DATA MISSING!)", flush=True)
        print(f"  - Full history search returned: {len(r_full)} points", flush=True)

    print("\n--- Testing Case 4: Trajectory Path query with Uppercase Hex ---", flush=True)
    rows_path_upper = await conn.fetch("""
        SELECT lat, lon FROM flight_tracking_adsb.tactical_flight_history
        WHERE hex = '78A012' LIMIT 5
    """)
    rows_path_lower = await conn.fetch("""
        SELECT lat, lon FROM flight_tracking_adsb.tactical_flight_history
        WHERE LOWER(hex) = '78a012' LIMIT 5
    """)
    print(f"Path query with exact '78A012': {len(rows_path_upper)} points", flush=True)
    print(f"Path query with LOWER(hex)='78a012': {len(rows_path_lower)} points", flush=True)

    await conn.close()
    print("--- [DB QUERY TESTS COMPLETED] ---", flush=True)

if __name__ == '__main__':
    asyncio.run(main())
