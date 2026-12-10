"""
FlightRadar24 Official API Historical Track Ingestor
===================================================
Fetches targeted historical flights and detailed track waypoints for specified aircraft
(e.g., S3-VHQ, S3-VHR, S3-VHT) on specific dates (e.g., 2026-10-25, 2026-10-26, 2026-10-29)
using an official FlightRadar24 API Bearer Token, and ingests them directly into Fortress
(flight_tracking_adsb.tactical_flight_history & flight_day_summary).

Usage:
    export FR24_API_TOKEN="your_token_here"
    python ingest_fr24_historical_tracks.py \
        --registrations S3-VHQ,S3-VHR,S3-VHT \
        --dates 2026-10-25,2026-10-26,2026-10-29
"""

import argparse
import asyncio
import os
import sys
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional
import aiohttp
import asyncpg

# Standard database connection URL (optional when --spool-dir is used)
DB_DSN = os.getenv("ADSB_DATABASE_URL", "")

# Known airframe mappings for Bangladesh Navy Dornier Do-228 fleet
HEX_REG_MAP = {
    "S3-VHQ": {"hex": "702C30", "alt_hex": "702C32", "type": "D228", "operator": "Bangladesh Navy", "country": "Bangladesh"},
    "S3-VHR": {"hex": "702C31", "alt_hex": None, "type": "D228", "operator": "Bangladesh Navy", "country": "Bangladesh"},
    "S3-VHT": {"hex": "702C33", "alt_hex": None, "type": "D228", "operator": "Bangladesh Navy", "country": "Bangladesh"},
}

FR24_BASE_URL = "https://fr24api.flightradar24.com/api"


async def fetch_flight_summaries(session: aiohttp.ClientSession, token: str, reg: str, date_str: str) -> List[Dict]:
    """Fetch flight summaries for a specific registration on a specific date (UTC)."""
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "Accept-Version": "v1"
    }
    
    t_start = f"{date_str}T00:00:00Z"
    t_end = f"{date_str}T23:59:59Z"
    
    url = f"{FR24_BASE_URL}/flight-summary/light"
    params = {
        "registrations": reg,
        "flight_datetime_from": t_start,
        "flight_datetime_to": t_end
    }
    
    print(f"[*] Querying FR24 API for {reg} on {date_str}...")
    try:
        async with session.get(url, headers=headers, params=params, timeout=aiohttp.ClientTimeout(total=20)) as resp:
            if resp.status == 200:
                body = await resp.json()
                data = body.get("data", [])
                print(f"    -> Found {len(data)} flight(s) for {reg} on {date_str}")
                return data
            elif resp.status == 401:
                print(f"    [!] Error 401: Unauthorized. Please check your FR24_API_TOKEN.")
                return []
            elif resp.status == 404:
                print(f"    -> No flights found for {reg} on {date_str}")
                return []
            else:
                text = await resp.text()
                print(f"    [!] API status {resp.status}: {text[:200]}")
                return []
    except Exception as e:
        print(f"    [!] Request error: {e}")
        return []


async def fetch_flight_track(session: aiohttp.ClientSession, token: str, flight_id: str) -> List[Dict]:
    """Fetch all track waypoints for a specific flight_id."""
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "Accept-Version": "v1"
    }
    
    url = f"{FR24_BASE_URL}/flight-tracks"
    params = {"flight_id": flight_id}
    
    print(f"    [*] Fetching full track waypoints for flight_id={flight_id}...")
    try:
        async with session.get(url, headers=headers, params=params, timeout=aiohttp.ClientTimeout(total=30)) as resp:
            if resp.status == 200:
                body = await resp.json()
                if isinstance(body, list) and len(body) > 0:
                    track = body[0].get("tracks", [])
                elif isinstance(body, dict):
                    track = body.get("data", {}).get("track") or body.get("track") or body.get("data") or []
                else:
                    track = []
                print(f"        -> Retrieved {len(track)} track points")
                return track
            else:
                text = await resp.text()
                print(f"        [!] Failed to get track for {flight_id} (Status {resp.status}): {text[:200]}")
                return []
    except Exception as e:
        print(f"        [!] Error getting track for {flight_id}: {e}")
        return []


async def insert_track_points(conn: asyncpg.Connection, reg: str, meta: Dict, track_points: List[Dict], flight_id: str, flight_hex: Optional[str] = None):
    """Insert waypoint coordinates into tactical_flight_history."""
    if not track_points:
        return 0

    hex_code = flight_hex or meta.get("hex")
    ac_type = meta.get("type", "D228")
    operator = meta.get("operator", "Bangladesh Navy")
    country = meta.get("country", "Bangladesh")

    records = []
    for pt in track_points:
        # Standard FR24 API waypoint fields
        ts_val = pt.get("timestamp") or pt.get("datetime")
        if isinstance(ts_val, (int, float)):
            dt = datetime.fromtimestamp(ts_val, tz=timezone.utc)
        elif isinstance(ts_val, str):
            dt = datetime.fromisoformat(ts_val.replace("Z", "+00:00"))
        else:
            continue

        lat = pt.get("latitude") if pt.get("latitude") is not None else pt.get("lat")
        lon = pt.get("longitude") if pt.get("longitude") is not None else (pt.get("lon") if pt.get("lon") is not None else pt.get("lng"))
        if lat is None or lon is None:
            continue

        alt_baro = pt.get("altitude") if pt.get("altitude") is not None else pt.get("alt")
        alt_geom = int(alt_baro) if alt_baro is not None else None
        speed = pt.get("ground_speed") if pt.get("ground_speed") is not None else pt.get("gspeed")
        if speed is None:
            speed = pt.get("speed")
        heading = pt.get("track") if pt.get("track") is not None else pt.get("heading")
        vert_rate = pt.get("vertical_speed") if pt.get("vertical_speed") is not None else pt.get("vspeed")
        squawk = str(pt.get("squawk") or "")

        records.append((
            hex_code,
            reg,              # callsign
            reg,              # registration
            ac_type,
            float(lat),
            float(lon),
            str(alt_baro) if alt_baro is not None else None,
            alt_geom,
            float(speed) if speed is not None else None,
            int(heading) if heading is not None else None,
            int(vert_rate) if vert_rate is not None else None,
            squawk,
            "Military",       # category
            "Military",       # aircraft_category
            "Maritime Patrol",# aircraft_subcategory
            operator,         # registered_owner
            country,          # reg_country
            dt,               # timestamp
            "FR24",           # last_seen_source
            flight_id         # fr24_id
        ))

    if not records:
        return 0

    insert_sql = """
        INSERT INTO flight_tracking_adsb.tactical_flight_history (
            hex, callsign, registration, aircraft_type,
            lat, lon, alt_baro, alt_geom,
            ground_speed, heading, vertical_rate, squawk,
            category, aircraft_category, aircraft_subcategory,
            registered_owner, reg_country, timestamp,
            last_seen_source, fr24_id
        ) VALUES (
            $1, $2, $3, $4,
            $5, $6, $7, $8,
            $9, $10, $11, $12,
            $13, $14, $15,
            $16, $17, $18,
            $19, $20
        )
    """
    await conn.executemany(insert_sql, records)
    print(f"        -> Inserted {len(records)} observations into tactical_flight_history")
    return len(records)


async def fix_existing_registrations(conn: asyncpg.Connection):
    """Link existing unlabelled observations in DB to their known registrations."""
    print("[*] Updating existing unlabelled historical records with correct registrations...")
    for reg, meta in HEX_REG_MAP.items():
        hexes_to_update = [meta["hex"]]
        if meta.get("alt_hex"):
            hexes_to_update.append(meta["alt_hex"])
        for hx in hexes_to_update:
            # Update history using indexed `hex = $4`
            res_hist = await conn.execute("""
                UPDATE flight_tracking_adsb.tactical_flight_history
                SET registration = $1, aircraft_type = $2, aircraft_category = 'Military', reg_country = $3
                WHERE hex = $4 AND (registration IS NULL OR registration = '')
            """, reg, meta["type"], meta["country"], hx)
            
            # Update summary
            res_sum = await conn.execute("""
                UPDATE flight_tracking_adsb.flight_day_summary
                SET registration = $1, aircraft_type = $2, aircraft_category = 'Military', reg_country = $3
                WHERE hex = $4 AND (registration IS NULL OR registration = '')
            """, reg, meta["type"], meta["country"], hx)
            
            print(f"    -> Hex {hx} ({reg}): History updated ({res_hist}), Day summary updated ({res_sum})")


async def rebuild_summaries_for_dates(conn: asyncpg.Connection, dates: List[str]):
    """Rebuild or upsert flight_day_summary rows for the affected dates."""
    print("[*] Rebuilding flight_day_summary for affected dates...")
    for d_str in dates:
        d = datetime.strptime(d_str, "%Y-%m-%d").date()
        for reg, meta in HEX_REG_MAP.items():
            hx = meta["hex"]
            row = await conn.fetchrow("""
                SELECT 
                    count(*) as obs_count,
                    min(timestamp) as first_ts,
                    max(timestamp) as last_ts,
                    (array_agg(lat ORDER BY timestamp ASC))[1] as first_lat,
                    (array_agg(lon ORDER BY timestamp ASC))[1] as first_lon,
                    (array_agg(lat ORDER BY timestamp DESC))[1] as last_lat,
                    (array_agg(lon ORDER BY timestamp DESC))[1] as last_lon,
                    (array_agg(alt_geom ORDER BY timestamp DESC))[1] as last_alt,
                    (array_agg(ground_speed ORDER BY timestamp DESC))[1] as last_speed,
                    (array_agg(heading ORDER BY timestamp DESC))[1] as last_heading,
                    (array_agg(squawk ORDER BY timestamp DESC))[1] as last_squawk
                FROM flight_tracking_adsb.tactical_flight_history
                WHERE hex = $1 AND timestamp >= $2 AND timestamp < $3
            """, hx, datetime(d.year, d.month, d.day, tzinfo=timezone.utc),
                   datetime(d.year, d.month, d.day, tzinfo=timezone.utc) + timedelta(days=1))
            
            if row and row["obs_count"] > 0:
                await conn.execute("""
                    INSERT INTO flight_tracking_adsb.flight_day_summary (
                        day, hex, callsign, registration, aircraft_type,
                        aircraft_category, aircraft_subcategory, reg_country,
                        first_ts, last_ts, first_lat, first_lon,
                        last_lat, last_lon, last_alt, last_speed, last_heading,
                        last_squawk, source, obs_count, built_at
                    ) VALUES (
                        $1, $2, $3, $4, $5,
                        'Military', 'Maritime Patrol', $6,
                        $7, $8, $9, $10,
                        $11, $12, $13, $14, $15,
                        $16, 'FR24', $17, NOW()
                    )
                    ON CONFLICT (day, hex) DO UPDATE SET
                        callsign = EXCLUDED.callsign,
                        registration = EXCLUDED.registration,
                        obs_count = EXCLUDED.obs_count,
                        first_ts = EXCLUDED.first_ts,
                        last_ts = EXCLUDED.last_ts,
                        first_lat = EXCLUDED.first_lat,
                        first_lon = EXCLUDED.first_lon,
                        last_lat = EXCLUDED.last_lat,
                        last_lon = EXCLUDED.last_lon,
                        last_alt = EXCLUDED.last_alt,
                        last_speed = EXCLUDED.last_speed,
                        last_heading = EXCLUDED.last_heading,
                        built_at = NOW()
                """, d, hx, reg, reg, meta["type"], meta["country"],
                   row["first_ts"], row["last_ts"], row["first_lat"], row["first_lon"],
                   row["last_lat"], row["last_lon"], float(row["last_alt"] or 0),
                   float(row["last_speed"] or 0), float(row["last_heading"] or 0),
                   row["last_squawk"] or "", row["obs_count"])
                print(f"    -> Summary updated for {reg} ({hx}) on {d_str}: {row['obs_count']} points")


async def main():
    parser = argparse.ArgumentParser(description="Ingest historical flights from Flightradar24 API into Fortress")
    parser.add_argument("--token", default=os.getenv("FR24_API_TOKEN"), help="FlightRadar24 API Bearer Token")
    parser.add_argument("--registrations", default="S3-VHQ,S3-VHR,S3-VHT", help="Comma-separated aircraft registrations")
    parser.add_argument("--dates", default="2026-10-25,2026-10-26,2026-10-29", help="Comma-separated dates (YYYY-MM-DD)")
    parser.add_argument("--skip-api", action="store_true", help="Only fix database registrations without calling API")
    parser.add_argument("--spool-dir", default="", help="Write diode recovery_tracks batches to this spool dir instead of connecting to DB")
    args = parser.parse_args()

    if args.spool_dir:
        sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
        from ingestor.diode_collector import DiodeCollector
        from ingestor.diode_spool import DiodeSpool

        token = (args.token or "").strip()
        if token.startswith("token-"):
            token = token[len("token-"):].strip()
        if not token:
            raise SystemExit("FR24_API_TOKEN (or --token) is required with --spool-dir")

        collector = DiodeCollector(spool=DiodeSpool(args.spool_dir))
        reg_list = [r.strip().upper() for r in args.registrations.split(",") if r.strip()]
        date_list = [d.strip() for d in args.dates.split(",") if d.strip()]
        total_spooled = 0
        async with aiohttp.ClientSession(trust_env=True) as session:
            for d in date_list:
                for reg in reg_list:
                    meta = HEX_REG_MAP.get(reg, {"hex": reg, "type": "D228", "operator": "Military", "country": "Unknown"})
                    summaries = await fetch_flight_summaries(session, token, reg, d)
                    for f in summaries:
                        f_id = f.get("fr24_id") or f.get("id") or f.get("flight_id")
                        f_hex = f.get("hex") or meta.get("hex")
                        if not f_id:
                            continue
                        track = await fetch_flight_track(session, token, f_id)
                        batch_recs = []
                        for pt in track:
                            ts_val = pt.get("timestamp") or pt.get("datetime")
                            if isinstance(ts_val, (int, float)):
                                dt = datetime.fromtimestamp(ts_val, tz=timezone.utc).isoformat()
                            elif isinstance(ts_val, str):
                                dt = ts_val
                            else:
                                continue
                            lat = pt.get("latitude") if pt.get("latitude") is not None else pt.get("lat")
                            lon = pt.get("longitude") if pt.get("longitude") is not None else (pt.get("lon") if pt.get("lon") is not None else pt.get("lng"))
                            if lat is None or lon is None:
                                continue
                            alt = pt.get("altitude") if pt.get("altitude") is not None else pt.get("alt")
                            spd = pt.get("ground_speed") if pt.get("ground_speed") is not None else (pt.get("gspeed") if pt.get("gspeed") is not None else pt.get("speed"))
                            hd = pt.get("track") if pt.get("track") is not None else pt.get("heading")
                            vr = pt.get("vertical_speed") if pt.get("vertical_speed") is not None else pt.get("vspeed")
                            batch_recs.append({
                                "hex": f_hex,
                                "callsign": reg,
                                "registration": reg,
                                "aircraft_type": meta.get("type", "D228"),
                                "lat": float(lat),
                                "lon": float(lon),
                                "alt_baro": str(alt) if alt is not None else None,
                                "alt_geom": int(alt) if alt is not None else None,
                                "ground_speed": float(spd) if spd is not None else None,
                                "heading": int(hd) if hd is not None else None,
                                "vertical_rate": int(vr) if vr is not None else None,
                                "squawk": str(pt.get("squawk") or ""),
                                "category": "Military",
                                "aircraft_category": "Military",
                                "aircraft_subcategory": "Maritime Patrol",
                                "registered_owner": meta.get("operator", "Bangladesh Navy"),
                                "reg_country": meta.get("country", "Bangladesh"),
                                "timestamp": dt,
                                "last_seen_source": "FR24",
                                "fr24_id": f_id,
                            })
                        if batch_recs:
                            out_path = collector.collect_recovery_tracks(batch_recs, metadata={"registration": reg, "flight_id": f_id, "date": d})
                            total_spooled += len(batch_recs)
                            print(f"    -> Spooled {len(batch_recs)} pts to {out_path}")
        print(f"[+] Spooled {total_spooled} recovery track points via diode spool {args.spool_dir}")
        return

    if not DB_DSN:
        raise SystemExit("ADSB_DATABASE_URL must be set unless --spool-dir is passed (G-54)")
    conn = await asyncpg.connect(DB_DSN)
    try:
        # Step 1: Always fix existing unlabelled records in DB
        await fix_existing_registrations(conn)

        if args.skip_api:
            print("[+] Database registration linking complete (skipped API).")
            return

        token = (args.token or "").strip()
        if token.startswith("token-"):
            token = token[len("token-"):].strip()

        if not token:
            print("\n[!] WARNING: No --token provided and FR24_API_TOKEN environment variable is not set.")
            print("[!] Please provide your Flightradar24 API token to fetch missing historical tracks from FR24.")
            print("[!] Example: python ingest_fr24_historical_tracks.py --token YOUR_TOKEN\n")
            return

        reg_list = [r.strip().upper() for r in args.registrations.split(",") if r.strip()]
        date_list = [d.strip() for d in args.dates.split(",") if d.strip()]

        total_ingested = 0
        async with aiohttp.ClientSession() as session:
            for d in date_list:
                for reg in reg_list:
                    meta = HEX_REG_MAP.get(reg, {"hex": reg, "type": "D228", "operator": "Military", "country": "Unknown"})
                    summaries = await fetch_flight_summaries(session, token, reg, d)
                    for f in summaries:
                        f_id = f.get("fr24_id") or f.get("id") or f.get("flight_id")
                        f_hex = f.get("hex")
                        if not f_id:
                            continue
                        track = await fetch_flight_track(session, token, f_id)
                        count = await insert_track_points(conn, reg, meta, track, f_id, flight_hex=f_hex)
                        total_ingested += count

        # Step 2: Rebuild day summaries so they immediately appear in the UI
        await rebuild_summaries_for_dates(conn, date_list)

        print(f"\n[+] Success! Fully ingested {total_ingested} track waypoints from Flightradar24.")
        print("[+] All flights are now searchable by Registration (S3-VHQ, S3-VHR, S3-VHT) on ADS-B History & Map.")

    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
