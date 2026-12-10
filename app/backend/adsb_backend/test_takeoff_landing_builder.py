import asyncio
import asyncpg
import json
import os

# Ad-hoc dev script -- credential comes from the environment only.
DB_URL = os.environ["SHAKTI_DB_URL"]

COUNTRY_ISO_MAP = {
    "india": "IN", "ind": "IN",
    "united states": "US", "usa": "US", "us": "US", "america": "US",
    "china": "CN", "chn": "CN",
    "brazil": "BR", "bra": "BR",
    "japan": "JP", "jpn": "JP",
    "australia": "AU", "aus": "AU",
    "canada": "CA", "can": "CA",
    "france": "FR", "fra": "FR",
    "germany": "DE", "deu": "DE", "ger": "DE",
    "russia": "RU", "rus": "RU",
    "pakistan": "PK", "pak": "PK",
    "united kingdom": "GB", "uk": "GB", "britain": "GB",
    "united arab emirates": "AE", "uae": "AE", "dubai": "AE",
    "singapore": "SG",
    "south korea": "KR", "korea": "KR",
    "saudi arabia": "SA", "saudi": "SA",
}

async def build_country_takeoff_landing_context(message: str, conn):
    msg_lower = message.lower()
    
    # Check if prompt asks about takeoff / landing / departure / arrival / origin / destination / flights in a country
    is_takeoff = any(kw in msg_lower for kw in ["takeoff", "take-off", "taking off", "departure", "departed", "origin", "from"])
    is_landing = any(kw in msg_lower for kw in ["landing", "landed", "arrival", "arrived", "destination", "into", "to"])
    
    # Detect country
    target_country_iso = None
    target_country_name = None
    for c_name, c_iso in COUNTRY_ISO_MAP.items():
        if c_name in msg_lower:
            target_country_iso = c_iso
            target_country_name = c_name.title()
            break

    if not target_country_iso:
        # Default to India if prompt mentions takeoff/landing without specific country
        if is_takeoff or is_landing:
            target_country_iso = "IN"
            target_country_name = "India"
        else:
            return ""

    lines = [f"── FLIGHT STATISTICS: {target_country_name.upper()} TAKEOFFS & LANDINGS ──"]

    # 1. Takeoffs (Departures from country)
    takeoff_rows = await conn.fetch("""
        SELECT 
            h.hex, h.callsign, h.registration, 
            COALESCE(h.aircraft_category, 'Military') AS category,
            COALESCE(h.aircraft_subcategory, 'Transport') AS subcategory,
            h.origin_airport_icao, a1.name as origin_name,
            h.destination_airport_icao, a2.name as dest_name,
            MAX(h.timestamp) as last_seen
        FROM flight_tracking_adsb.tactical_flight_history h
        JOIN flight_tracking_adsb.master_airport_locations a1 
          ON (UPPER(a1.ident) = UPPER(h.origin_airport_icao) OR UPPER(a1.iata_code) = UPPER(h.origin_airport_icao))
        LEFT JOIN flight_tracking_adsb.master_airport_locations a2 
          ON (UPPER(a2.ident) = UPPER(h.destination_airport_icao) OR UPPER(a2.iata_code) = UPPER(h.destination_airport_icao))
        WHERE a1.iso_country = $1
        GROUP BY h.hex, h.callsign, h.registration, h.aircraft_category, h.aircraft_subcategory,
                 h.origin_airport_icao, a1.name, h.destination_airport_icao, a2.name
        ORDER BY last_seen DESC
        LIMIT 15
    """, target_country_iso)

    # Takeoff Category & Subcategory breakdown
    takeoff_cats = await conn.fetch("""
        SELECT 
            COALESCE(h.aircraft_category, 'Military') AS category,
            COALESCE(h.aircraft_subcategory, 'Transport') AS subcategory,
            COUNT(DISTINCT h.hex) as flight_count
        FROM flight_tracking_adsb.tactical_flight_history h
        JOIN flight_tracking_adsb.master_airport_locations a1 
          ON (UPPER(a1.ident) = UPPER(h.origin_airport_icao) OR UPPER(a1.iata_code) = UPPER(h.origin_airport_icao))
        WHERE a1.iso_country = $1
        GROUP BY COALESCE(h.aircraft_category, 'Military'), COALESCE(h.aircraft_subcategory, 'Transport')
        ORDER BY flight_count DESC
    """, target_country_iso)

    lines.append(f"• TAKEOFFS / DEPARTURES FROM {target_country_name.upper()}:")
    if takeoff_cats:
        cat_str_list = [f"{r['category']} ({r['subcategory']}): {r['flight_count']} flights" for r in takeoff_cats[:6]]
        lines.append(f"  Category & Subcategory Breakdown: {', '.join(cat_str_list)}")

    if takeoff_rows:
        lines.append(f"  Recent Departure Flights:")
        for r in takeoff_rows[:8]:
            call_disp = r['callsign'] or r['registration'] or r['hex']
            dest = f"{r['destination_airport_icao']} ({r['dest_name'] or 'Unknown'})" if r['destination_airport_icao'] else "Unknown"
            ts_str = r['last_seen'].strftime('%Y-%m-%d %H:%M') if r.get('last_seen') else 'N/A'
            lines.append(
                f"    - Flight {call_disp} (Hex: {r['hex']}) | Category: {r['category']}, Subcategory: {r['subcategory']} | "
                f"Origin: {r['origin_airport_icao']} ({r['origin_name'] or 'Airport'}) → Dest: {dest} | Time: {ts_str} UTC"
            )

    # 2. Landings (Arrivals in country)
    landing_rows = await conn.fetch("""
        SELECT 
            h.hex, h.callsign, h.registration, 
            COALESCE(h.aircraft_category, 'Military') AS category,
            COALESCE(h.aircraft_subcategory, 'Transport') AS subcategory,
            h.origin_airport_icao, a1.name as origin_name,
            h.destination_airport_icao, a2.name as dest_name,
            MAX(h.timestamp) as last_seen
        FROM flight_tracking_adsb.tactical_flight_history h
        JOIN flight_tracking_adsb.master_airport_locations a2 
          ON (UPPER(a2.ident) = UPPER(h.destination_airport_icao) OR UPPER(a2.iata_code) = UPPER(h.destination_airport_icao))
        LEFT JOIN flight_tracking_adsb.master_airport_locations a1 
          ON (UPPER(a1.ident) = UPPER(h.origin_airport_icao) OR UPPER(a1.iata_code) = UPPER(h.origin_airport_icao))
        WHERE a2.iso_country = $1
        GROUP BY h.hex, h.callsign, h.registration, h.aircraft_category, h.aircraft_subcategory,
                 h.origin_airport_icao, a1.name, h.destination_airport_icao, a2.name
        ORDER BY last_seen DESC
        LIMIT 15
    """, target_country_iso)

    landing_cats = await conn.fetch("""
        SELECT 
            COALESCE(h.aircraft_category, 'Military') AS category,
            COALESCE(h.aircraft_subcategory, 'Transport') AS subcategory,
            COUNT(DISTINCT h.hex) as flight_count
        FROM flight_tracking_adsb.tactical_flight_history h
        JOIN flight_tracking_adsb.master_airport_locations a2 
          ON (UPPER(a2.ident) = UPPER(h.destination_airport_icao) OR UPPER(a2.iata_code) = UPPER(h.destination_airport_icao))
        WHERE a2.iso_country = $1
        GROUP BY COALESCE(h.aircraft_category, 'Military'), COALESCE(h.aircraft_subcategory, 'Transport')
        ORDER BY flight_count DESC
    """, target_country_iso)

    lines.append(f"\n• LANDINGS / ARRIVALS IN {target_country_name.upper()}:")
    if landing_cats:
        cat_str_list = [f"{r['category']} ({r['subcategory']}): {r['flight_count']} flights" for r in landing_cats[:6]]
        lines.append(f"  Category & Subcategory Breakdown: {', '.join(cat_str_list)}")

    if landing_rows:
        lines.append(f"  Recent Arrival Flights:")
        for r in landing_rows[:8]:
            call_disp = r['callsign'] or r['registration'] or r['hex']
            orig = f"{r['origin_airport_icao']} ({r['origin_name'] or 'Unknown'})" if r['origin_airport_icao'] else "Unknown"
            ts_str = r['last_seen'].strftime('%Y-%m-%d %H:%M') if r.get('last_seen') else 'N/A'
            lines.append(
                f"    - Flight {call_disp} (Hex: {r['hex']}) | Category: {r['category']}, Subcategory: {r['subcategory']} | "
                f"Origin: {orig} → Dest: {r['destination_airport_icao']} ({r['dest_name'] or 'Airport'}) | Time: {ts_str} UTC"
            )

    return "\n".join(lines)

async def main():
    conn = await asyncpg.connect(DB_URL)
    res = await build_country_takeoff_landing_context("show takeoffs and landings in India", conn)
    print(res)
    await conn.close()

if __name__ == '__main__':
    asyncio.run(main())
