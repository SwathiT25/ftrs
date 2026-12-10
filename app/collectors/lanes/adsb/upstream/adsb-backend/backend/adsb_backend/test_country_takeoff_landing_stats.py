import asyncio
import asyncpg
import os

# Ad-hoc dev script -- credential comes from the environment only.
DB_URL = os.environ["SHAKTI_DB_URL"]

async def test_country_queries():
    conn = await asyncpg.connect(DB_URL)
    
    print("--- 1. Check ISO Countries in master_airport_locations ---")
    c_counts = await conn.fetch("""
        SELECT iso_country, COUNT(*) as cnt 
        FROM flight_tracking_adsb.master_airport_locations 
        GROUP BY iso_country 
        ORDER BY cnt DESC LIMIT 10
    """)
    for r in c_counts:
        print(f"Country {r['iso_country']}: {r['cnt']} airports")

    print("\n--- 2. Check Origin / Destination ICAO codes in tactical_flight_history ---")
    origs = await conn.fetch("""
        SELECT origin_airport_icao, COUNT(*) as cnt 
        FROM flight_tracking_adsb.tactical_flight_history 
        WHERE origin_airport_icao IS NOT NULL AND origin_airport_icao != '----'
        GROUP BY origin_airport_icao 
        ORDER BY cnt DESC LIMIT 10
    """)
    for r in origs:
        print(f"Origin ICAO {r['origin_airport_icao']}: {r['cnt']} observations")

    print("\n--- 3. Fast Takeoffs from India (IN) count in History ---")
    takeoff_cnt = await conn.fetchval("""
        SELECT COUNT(DISTINCT hex)
        FROM flight_tracking_adsb.tactical_flight_history h
        JOIN flight_tracking_adsb.master_airport_locations a
          ON (UPPER(a.ident) = UPPER(h.origin_airport_icao) OR UPPER(a.iata_code) = UPPER(h.origin_airport_icao))
        WHERE a.iso_country = 'IN'
    """)
    print(f"Total unique aircraft taking off from India (IN): {takeoff_cnt}")

    print("\n--- 4. Fast Landings in India (IN) count in History ---")
    landing_cnt = await conn.fetchval("""
        SELECT COUNT(DISTINCT hex)
        FROM flight_tracking_adsb.tactical_flight_history h
        JOIN flight_tracking_adsb.master_airport_locations a
          ON (UPPER(a.ident) = UPPER(h.destination_airport_icao) OR UPPER(a.iata_code) = UPPER(h.destination_airport_icao))
        WHERE a.iso_country = 'IN'
    """)
    print(f"Total unique aircraft landing in India (IN): {landing_cnt}")

    await conn.close()

if __name__ == '__main__':
    asyncio.run(test_country_queries())
