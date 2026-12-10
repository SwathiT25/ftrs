import asyncio
import asyncpg
import json
import os

# Ad-hoc dev script -- credential comes from the environment only.
DB_URL = os.environ["SHAKTI_DB_URL"]

async def test_country_takeoffs_landings():
    conn = await asyncpg.connect(DB_URL)
    
    # 1. Inspect master_airport_locations schema and sample countries
    print("--- Airport Master Sample ---")
    sample_airports = await conn.fetch("""
        SELECT ident, iata_code, iso_country, municipality, name 
        FROM flight_tracking_adsb.master_airport_locations 
        LIMIT 5
    """)
    for a in sample_airports:
        print(dict(a))
        
    # 2. Test Takeoffs from India (origin) in history
    print("\n--- Sample Takeoffs from India (Origin IN) ---")
    takeoffs_in = await conn.fetch("""
        SELECT 
            h.hex, h.callsign, h.registration, h.aircraft_category, h.aircraft_subcategory,
            h.origin_airport_icao, a1.name as origin_airport_name, a1.iso_country as orig_country,
            h.destination_airport_icao, a2.name as dest_airport_name, a2.iso_country as dest_country,
            MIN(h.timestamp) as departure_time
        FROM flight_tracking_adsb.tactical_flight_history h
        JOIN flight_tracking_adsb.master_airport_locations a1 
          ON (UPPER(a1.ident) = UPPER(h.origin_airport_icao) OR UPPER(a1.iata_code) = UPPER(h.origin_airport_icao))
        LEFT JOIN flight_tracking_adsb.master_airport_locations a2 
          ON (UPPER(a2.ident) = UPPER(h.destination_airport_icao) OR UPPER(a2.iata_code) = UPPER(h.destination_airport_icao))
        WHERE a1.iso_country = 'IN'
        GROUP BY h.hex, h.callsign, h.registration, h.aircraft_category, h.aircraft_subcategory,
                 h.origin_airport_icao, a1.name, a1.iso_country,
                 h.destination_airport_icao, a2.name, a2.iso_country
        ORDER BY departure_time DESC
        LIMIT 5
    """)
    for r in takeoffs_in:
        print(dict(r))

    # 3. Test Landings in India (destination) in history
    print("\n--- Sample Landings in India (Destination IN) ---")
    landings_in = await conn.fetch("""
        SELECT 
            h.hex, h.callsign, h.registration, h.aircraft_category, h.aircraft_subcategory,
            h.origin_airport_icao, a1.name as origin_airport_name, a1.iso_country as orig_country,
            h.destination_airport_icao, a2.name as dest_airport_name, a2.iso_country as dest_country,
            MAX(h.timestamp) as arrival_time
        FROM flight_tracking_adsb.tactical_flight_history h
        JOIN flight_tracking_adsb.master_airport_locations a2 
          ON (UPPER(a2.ident) = UPPER(h.destination_airport_icao) OR UPPER(a2.iata_code) = UPPER(h.destination_airport_icao))
        LEFT JOIN flight_tracking_adsb.master_airport_locations a1 
          ON (UPPER(a1.ident) = UPPER(h.origin_airport_icao) OR UPPER(a1.iata_code) = UPPER(h.origin_airport_icao))
        WHERE a2.iso_country = 'IN'
        GROUP BY h.hex, h.callsign, h.registration, h.aircraft_category, h.aircraft_subcategory,
                 h.origin_airport_icao, a1.name, a1.iso_country,
                 h.destination_airport_icao, a2.name, a2.iso_country
        ORDER BY arrival_time DESC
        LIMIT 5
    """)
    for r in landings_in:
        print(dict(r))

    await conn.close()

if __name__ == '__main__':
    asyncio.run(test_country_takeoffs_landings())
