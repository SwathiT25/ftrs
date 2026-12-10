"""
Backfill Outage Tool for ShaktiDB ADSB
Backfills historical flight observations and anomalies for the outage window:
From: 2026-10-29 05:37:35 UTC
To:   2026-10-31 05:19:56 UTC

Features:
1. Collects from OpenSky Historical API (requires OPENSKY_USERNAME and OPENSKY_PASSWORD).
2. Collects from local adsb.lol / readsb trace dumps if provided.
3. Passes every record through:
   - Aircraft enrichment (HexDB / Master Aircraft Registry)
   - Indian airspace / border zone classification
   - Anomaly detection (detect_anomalies)
   - Military rules (_process_military_rules)
   - VIP detection & watchlist checks
4. Stores observations into flight_tracking_adsb.tactical_flight_history with exact timestamps.
5. Stores detected anomalies into flight_tracking_adsb.flight_anomalies with matched timestamps and logs them.
6. Rebuilds daily rollups (flight_day_summary and daily_ingest_stats) for 29/10, 30/10, and 31/10.
"""

import os
import sys
import time
import json
import logging
from datetime import datetime, timezone, timedelta
from typing import List, Dict, Optional, Tuple

# Add backend and ingestor to PYTHONPATH
_CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
_BACKEND_DIR = os.path.abspath(os.path.join(_CURRENT_DIR, "..", ".."))
for p in [_BACKEND_DIR, os.path.join(_BACKEND_DIR, "adsb_backend"), _CURRENT_DIR]:
    if p not in sys.path:
        sys.path.insert(0, p)

import requests
import psycopg2
import psycopg2.extras

from ingest_shakti import (
    get_conn,
    load_india_boundary,
    build_record,
    enrich_records_proximity,
    detect_anomalies,
    _history_tuple,
    _anomaly_tuple,
    _INSERT_HISTORY_SQL,
    _INSERT_ANOMALIES_SQL,
    _process_military_rules,
    _severity_for,
    _rule_on,
    is_relevant_target_flight,
    VIP_HEX_SET,
    VIP_REG_SET,
    OPENSKY_BBOX,
)

from flight_summary import build_daily_stats, build_day

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("backfill_outage")

india_feature = load_india_boundary()
OPENSKY_URL = "https://opensky-network.org/api/states/all"


def fetch_opensky_historical_states(
    unix_time: int,
    username: str = "",
    password: str = "",
    bbox: List[float] = OPENSKY_BBOX,
    session: Optional[requests.Session] = None,
) -> List[Tuple[Dict, str]]:
    """
    Fetch historical state vectors from OpenSky for a given UTC timestamp.
    OpenSky requires authentication for historical queries.
    """
    s = session or requests.Session()
    params = {
        "time": unix_time,
        "lamin": bbox[0],
        "lamax": bbox[1],
        "lomin": bbox[2],
        "lomax": bbox[3],
    }
    auth = (username, password) if username and password else None
    headers = {"User-Agent": "ADSB-Backfill-Agent/1.0"}

    try:
        resp = s.get(OPENSKY_URL, params=params, auth=auth, headers=headers, timeout=20)
        if resp.status_code == 401 or "Authenticate to get historical data" in resp.text:
            logger.error("OpenSky 401: Authentication required for historical queries. Please supply valid OPENSKY_USERNAME and OPENSKY_PASSWORD.")
            return []
        if resp.status_code == 429:
            retry_after = int(resp.headers.get("X-Rate-Limit-Retry-After-Seconds", 60))
            logger.warning("OpenSky rate limited (429). Sleeping for %d seconds...", retry_after)
            time.sleep(retry_after)
            return []
        resp.raise_for_status()

        data = resp.json()
        states = data.get("states", []) or []
        records = []
        for state in states:
            if not state or len(state) < 11:
                continue
            icao24, callsign, origin_country, time_pos, last_contact, lon, lat, \
            baro_altitude, on_ground, velocity, true_track = state[:11]

            if lat is None or lon is None or not icao24:
                continue

            alt_baro_ft = baro_altitude * 3.28084 if baro_altitude is not None else None
            geo_alt_m   = state[13] if len(state) > 13 else None
            alt_geom_ft = geo_alt_m * 3.28084 if geo_alt_m is not None else None

            # Actual observation time
            obs_ts = time_pos or last_contact or unix_time
            dt_obs = datetime.fromtimestamp(obs_ts, tz=timezone.utc)

            ac = {
                "hex": icao24.upper(),
                "callsign": (callsign or "").strip() or None,
                "lat": lat,
                "lon": lon,
                "alt_baro": alt_baro_ft,
                "alt_geom": alt_geom_ft,
                "ground_speed": velocity * 1.94384 if velocity is not None else 0,
                "heading": true_track if true_track is not None else 0,
                "vertical_rate": (state[11] * 196.85 if len(state) > 11 and state[11] is not None else 0),
                "on_ground": on_ground,
                "origin_country": origin_country,
                "squawk": state[14] if len(state) > 14 else None,
                "category": state[17] if len(state) > 17 else None,
                "timestamp": dt_obs.isoformat(),
            }
            records.append((ac, "opensky"))
        return records

    except Exception as e:
        logger.error("Failed fetching OpenSky time=%s: %s", unix_time, e)
        return []


def process_and_ingest_batch(conn, raw_ac_list: List[Tuple[Dict, str]]) -> Tuple[int, int]:
    """
    Process raw flights through the complete enrichment and anomaly rule pipeline
    and persist into ShaktiDB.
    Returns: (history_count, anomaly_count)
    """
    if not raw_ac_list:
        return 0, 0

    records = []
    for ac, source in raw_ac_list:
        try:
            rec = build_record(ac, source, india_feature)
            if rec and is_relevant_target_flight(rec):
                records.append(rec)
        except Exception as e:
            logger.debug("Error building record: %s", e)

    if not records:
        return 0, 0

    enrich_records_proximity(records)

    # 1. Run rule engine & anomaly detection
    anomalies = []
    for rec in records:
        try:
            anoms = detect_anomalies(rec, previous_state=None)
            anomalies.extend(anoms)
        except Exception as e:
            logger.debug("Anomaly detection error for %s: %s", rec.get("hex"), e)

    # 2. Check VIP detection
    for r in records:
        h_code = (r.get("hex") or "").strip().lower()
        reg_code = (r.get("registration") or "").strip().upper()
        if h_code in VIP_HEX_SET or reg_code in VIP_REG_SET or any(vr in reg_code for vr in VIP_REG_SET):
            obs_dt = datetime.fromisoformat(r["timestamp"].replace("Z", "+00:00"))
            vip_sev = _severity_for("vip_aircraft_detected", "RULE-VIP-001", default="critical")
            desc = f"👑 LIVE VIP AIRCRAFT DETECTED: PLAAF VIP Aircraft {reg_code or h_code} ({r.get('aircraft_model', 'VIP Fleet')}) active on radar feed."
            anomalies.append({
                "hex": h_code,
                "callsign": r.get("callsign"),
                "registration": reg_code,
                "aircraft_type": r.get("aircraft_type") or "VIP",
                "manufacturer": r.get("manufacturer"),
                "reg_country": r.get("reg_country") or "China",
                "anomaly_type": "vip_aircraft_detected",
                "severity_level": vip_sev,
                "description": desc,
                "detected_lat": r.get("lat"),
                "detected_lon": r.get("lon"),
                "in_india_airspace": False,
                "heading": r.get("heading", 0),
                "ground_speed": r.get("ground_speed", 0),
                "vertical_rate": r.get("vertical_rate", 0),
                "altitude_ft": r.get("alt_geom", 0),
                "rule_triggered": "vip_live_rule",
                "rule_parameters": {"vip_reg": reg_code, "hex": h_code},
                "source_api": r.get("last_seen_source", "unknown"),
                "detected_at": obs_dt,
            })

    # 3. Write to Database
    with conn.cursor() as cur:
        # Military rules check
        try:
            _process_military_rules(cur, records)
        except Exception as ex_mil:
            logger.debug("Military rules processing note: %s", ex_mil)

        # Insert history
        history_tuples = [_history_tuple(r) for r in records]
        psycopg2.extras.execute_values(cur, _INSERT_HISTORY_SQL, history_tuples)

        # Insert anomalies
        if anomalies:
            anomaly_tuples = []
            for a in anomalies:
                detected_ts = a.get("detected_at")
                if not isinstance(detected_ts, datetime):
                    detected_ts = datetime.now(timezone.utc)
                anomaly_tuples.append((
                    a.get("hex"), a.get("callsign"), a.get("registration"), a.get("aircraft_type"),
                    a.get("manufacturer"), a.get("reg_country"), a.get("anomaly_type"),
                    a.get("severity_level"), a.get("description"), a.get("detected_lat"),
                    a.get("detected_lon"), a.get("in_india_airspace", False), a.get("heading"),
                    a.get("ground_speed"), a.get("vertical_rate"), a.get("altitude_ft"),
                    a.get("rule_triggered"), json.dumps(a.get("rule_parameters", {})),
                    a.get("source_api", "unknown"), detected_ts
                ))
            psycopg2.extras.execute_values(cur, _INSERT_ANOMALIES_SQL, anomaly_tuples)

    conn.commit()

    if anomalies:
        for a in anomalies:
            logger.info("🚨 ANOMALY LOGGED [%s - %s]: %s (Hex: %s, Callsign: %s)",
                        a.get("severity_level"), a.get("anomaly_type"), a.get("description"),
                        a.get("hex"), a.get("callsign"))

    return len(records), len(anomalies)


def parse_and_ingest_adsb_json_file(conn, file_path: str, start_dt: datetime, end_dt: datetime) -> Tuple[int, int]:
    """
    Parse local adsb.lol / readsb JSON trace or snapshot file and ingest records
    falling within the outage window [start_dt, end_dt].
    """
    logger.info("Parsing ADS-B archive file: %s", file_path)
    if not os.path.isfile(file_path):
        logger.error("File not found: %s", file_path)
        return 0, 0

    try:
        with open(file_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        logger.error("Error reading JSON file %s: %s", file_path, e)
        return 0, 0

    raw_ac_list = []

    # Case 1: readsb traces format {"icao": "...", "timestamp": ..., "trace": [[offset, lat, lon, alt, gs, track, ...]]}
    if "trace" in data and "icao" in data:
        hex_code = data["icao"].upper()
        base_ts = data.get("timestamp", 0)
        flight = data.get("flight", "").strip() or None
        t_code = data.get("t")
        r_code = data.get("r")
        for pt in data.get("trace", []):
            if len(pt) < 6:
                continue
            offset, lat, lon, alt_baro, gs, track = pt[:6]
            if lat is None or lon is None:
                continue
            pt_ts = base_ts + offset if base_ts else offset
            dt_obs = datetime.fromtimestamp(pt_ts, tz=timezone.utc)
            if start_dt <= dt_obs <= end_dt:
                raw_ac_list.append(({
                    "hex": hex_code,
                    "callsign": flight,
                    "lat": lat,
                    "lon": lon,
                    "alt_baro": alt_baro,
                    "ground_speed": gs,
                    "heading": track,
                    "aircraft_type": t_code,
                    "registration": r_code,
                    "timestamp": dt_obs.isoformat(),
                }, "adsb.lol"))

    # Case 2: standard readsb / airplanes.live / adsb.lol aircraft list {"ac": [...], "now": ...}
    elif "ac" in data:
        base_now = data.get("now", time.time())
        dt_obs = datetime.fromtimestamp(base_now, tz=timezone.utc)
        if start_dt <= dt_obs <= end_dt:
            for item in data.get("ac", []):
                hex_c = (item.get("hex") or "").upper()
                lat = item.get("lat")
                lon = item.get("lon")
                if hex_c and lat is not None and lon is not None:
                    item["timestamp"] = dt_obs.isoformat()
                    raw_ac_list.append((item, "adsb.lol"))

    if raw_ac_list:
        return process_and_ingest_batch(conn, raw_ac_list)
    return 0, 0


def backfill_outage_range(
    start_dt: datetime,
    end_dt: datetime,
    step_seconds: int = 60,
    username: str = "",
    password: str = "",
    adsb_path: str = "",
):
    """Backfill range from start_dt to end_dt using OpenSky API or local ADS-B archives."""
    logger.info("Starting backfill from %s to %s", start_dt, end_dt)
    conn = get_conn()
    total_records = 0
    total_anomalies = 0

    try:
        # Mode 1: Local ADS-B archives if provided
        if adsb_path:
            if os.path.isdir(adsb_path):
                files = [os.path.join(adsb_path, f) for f in sorted(os.listdir(adsb_path)) if f.endswith(".json")]
                logger.info("Found %d JSON files in %s", len(files), adsb_path)
                for f in files:
                    recs, anoms = parse_and_ingest_adsb_json_file(conn, f, start_dt, end_dt)
                    total_records += recs
                    total_anomalies += anoms
            elif os.path.isfile(adsb_path):
                recs, anoms = parse_and_ingest_adsb_json_file(conn, adsb_path, start_dt, end_dt)
                total_records += recs
                total_anomalies += anoms

        # Mode 2: OpenSky Historical API
        if username and password:
            session = requests.Session()
            current_ts = int(start_dt.timestamp())
            end_ts = int(end_dt.timestamp())
            batch_count = 0
            while current_ts < end_ts:
                dt_cur = datetime.fromtimestamp(current_ts, tz=timezone.utc)
                raw_ac = fetch_opensky_historical_states(current_ts, username, password, session=session)
                if raw_ac:
                    recs, anoms = process_and_ingest_batch(conn, raw_ac)
                    total_records += recs
                    total_anomalies += anoms
                    batch_count += 1
                    if batch_count % 10 == 0:
                        logger.info("OpenSky Progress: %s | Ingested %d records, %d anomalies",
                                    dt_cur.strftime("%Y-%m-%d %H:%M:%S UTC"), total_records, total_anomalies)
                current_ts += step_seconds
                time.sleep(1.0)
        elif not adsb_path:
            logger.warning("No OpenSky credentials and no --adsb-path provided. Provide OPENSKY_USERNAME / OPENSKY_PASSWORD or --adsb-path.")

        logger.info("Data ingestion phase complete! Total records: %d, anomalies: %d", total_records, total_anomalies)

        # Rebuild daily stats and flight summaries for affected days
        logger.info("Rebuilding daily_ingest_stats and flight_day_summary for 29, 30, and 31 Oct...")
        days_to_rebuild = [
            datetime(2026, 10, 29, tzinfo=timezone.utc).date(),
            datetime(2026, 10, 30, tzinfo=timezone.utc).date(),
            datetime(2026, 10, 31, tzinfo=timezone.utc).date(),
        ]
        for d in days_to_rebuild:
            logger.info("Rebuilding rollups for %s...", d)
            build_daily_stats(conn, d)
            build_day(conn, d)

        logger.info("All rollups successfully rebuilt!")

    finally:
        conn.close()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Backfill ADSB Outage directly into ShaktiDB")
    parser.add_argument("--start", default="2026-10-29T05:37:35", help="Start UTC timestamp (ISO)")
    parser.add_argument("--end", default="2026-10-31T05:19:56", help="End UTC timestamp (ISO)")
    parser.add_argument("--step", type=int, default=60, help="Interval in seconds between historical samples")
    parser.add_argument("--opensky-user", default=os.getenv("OPENSKY_USERNAME", ""), help="OpenSky username")
    parser.add_argument("--opensky-pass", default=os.getenv("OPENSKY_PASSWORD", ""), help="OpenSky password")
    parser.add_argument("--adsb-path", default="", help="Path to adsb.lol / readsb JSON file or directory")

    args = parser.parse_args()
    start_dt = datetime.fromisoformat(args.start).replace(tzinfo=timezone.utc)
    end_dt = datetime.fromisoformat(args.end).replace(tzinfo=timezone.utc)

    backfill_outage_range(
        start_dt=start_dt,
        end_dt=end_dt,
        step_seconds=args.step,
        username=args.opensky_user,
        password=args.opensky_pass,
        adsb_path=args.adsb_path,
    )
