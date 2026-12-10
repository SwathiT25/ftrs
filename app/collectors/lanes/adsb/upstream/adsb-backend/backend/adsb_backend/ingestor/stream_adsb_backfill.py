"""
ADS-B Historical Stream Ingestor & Backfill Tool
Directly backfills data into ShaktiDB for the outage:
- 2026-10-29 (05:37:35 UTC to 23:59:59 UTC)
- 2026-10-30 (00:00:00 UTC to 23:59:59 UTC)
- 2026-10-31 (00:00:00 UTC to 05:19:56 UTC)

Streams daily archives from adsblol/globe_history_2026 releases:
- Evaluates rules & alerts (emergency squawks, border zones, military rules, VIP watchlist)
- Logs and writes all detected anomalies to flight_tracking_adsb.flight_anomalies
- Stores sampled flight observations into flight_tracking_adsb.tactical_flight_history
- Rebuilds daily rollups (daily_ingest_stats and flight_day_summary)
"""

import os
import sys
import time
import json
import gzip
import tarfile
import logging
import subprocess
from datetime import datetime, timezone, timedelta
from typing import List, Dict, Tuple, Optional

# Add paths for imports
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
    _severity_for,
    _rule_on,
    is_relevant_target_flight,
    VIP_HEX_SET,
    VIP_REG_SET,
)

try:
    import mil_rules
except ImportError:
    mil_rules = None

try:
    import tracking_scope
except ImportError:
    tracking_scope = None

from flight_summary import build_daily_stats, build_day, load_airport_countries

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("stream_adsb_backfill")

# Regional bounding box (India + neighbors)
MIN_LAT, MAX_LAT = 6.0, 38.0
MIN_LON, MAX_LON = 65.0, 100.0

SAMPLE_CADENCE_SEC = 15.0  # 15s sampling cadence matching standard ingestor
BATCH_INSERT_SIZE = 1000

india_feature = load_india_boundary()
_mil_states = {}  # In-memory sortie state for backfill


def insert_batch(conn, records: List[Dict], anomalies: List[Dict]):
    """Insert records into tactical_flight_history and flight_anomalies."""
    if not records and not anomalies:
        return

    with conn.cursor() as cur:
        if records:
            for r in records:
                if "is_country_predicted" not in r:
                    r["is_country_predicted"] = True
            history_tuples = [_history_tuple(r) for r in records]
            psycopg2.extras.execute_values(cur, _INSERT_HISTORY_SQL, history_tuples)

        if anomalies:
            anomaly_tuples = []
            for a in anomalies:
                ts = a.get("detected_at")
                if not isinstance(ts, datetime):
                    ts = datetime.now(timezone.utc)
                anomaly_tuples.append((
                    a.get("hex"), a.get("callsign"), a.get("registration"), a.get("aircraft_type"),
                    a.get("manufacturer"), a.get("reg_country"), a.get("anomaly_type"),
                    a.get("severity_level"), a.get("description"), a.get("detected_lat"),
                    a.get("detected_lon"), a.get("in_india_airspace", False), a.get("heading"),
                    a.get("ground_speed"), a.get("vertical_rate"), a.get("altitude_ft"),
                    a.get("rule_triggered"), json.dumps(a.get("rule_parameters", {})),
                    a.get("source_api", "adsb.lol"), ts
                ))
                logger.info("🚨 ANOMALY STORED [%s - %s]: %s (Hex: %s, Callsign: %s)",
                            a.get("severity_level", "medium").upper(),
                            a.get("anomaly_type", "anomaly"),
                            a.get("description", ""),
                            a.get("hex"), a.get("callsign"))

            psycopg2.extras.execute_values(cur, _INSERT_ANOMALIES_SQL, anomaly_tuples)

    conn.commit()


def process_aircraft_trace(
    aircraft_data: Dict,
    start_dt: datetime,
    end_dt: datetime,
) -> Tuple[List[Dict], List[Dict]]:
    """
    Process an aircraft's readsb trace, sample every 15s within [start_dt, end_dt],
    and evaluate rules and anomalies.
    """
    global _mil_states
    hex_code = (aircraft_data.get("icao") or "").strip().upper()
    if not hex_code:
        return [], []

    reg = aircraft_data.get("r")
    t_code = aircraft_data.get("t")
    model = aircraft_data.get("desc")
    owner = aircraft_data.get("ownOp")
    db_flags = aircraft_data.get("dbFlags", 0)
    base_ts = aircraft_data.get("timestamp", 0.0)

    trace = aircraft_data.get("trace", [])
    if not trace:
        return [], []

    sampled_records = []
    last_sampled_time = -1e9

    for pt in trace:
        if len(pt) < 3:
            continue
        offset = pt[0]
        lat = pt[1]
        lon = pt[2]

        if lat is None or lon is None:
            continue

        # Exact time check
        pt_epoch = base_ts + offset
        pt_dt = datetime.fromtimestamp(pt_epoch, tz=timezone.utc)
        if not (start_dt <= pt_dt <= end_dt):
            continue

        # Fast scope check: exclude Europe (except Turkey), North America, South America
        # unless it is a military aircraft of a listed neighbour
        if tracking_scope and tracking_scope.enabled():
            region = tracking_scope.excluded_region(lat, lon)
            if region is not None:
                is_mil = (t_code == "military" or db_flags == 1)
                if not (is_mil and tracking_scope.neighbour_nationality({"hex": hex_code, "registration": reg})):
                    continue

        # Sample every 15 seconds
        if pt_epoch - last_sampled_time < SAMPLE_CADENCE_SEC:
            continue
        last_sampled_time = pt_epoch

        alt_baro = pt[3] if len(pt) > 3 else None
        if alt_baro == "ground" or alt_baro == "GND":
            alt_baro = 0

        gs = pt[4] if len(pt) > 4 else None
        track = pt[5] if len(pt) > 5 else None
        geom_rate = pt[6] if len(pt) > 6 else 0
        alt_geom = pt[7] if len(pt) > 7 else None

        extra = pt[8] if len(pt) > 8 and isinstance(pt[8], dict) else {}
        callsign = (extra.get("flight") or "").strip() or None
        squawk = extra.get("squawk")
        emergency = extra.get("emergency")

        raw_ac = {
            "hex": hex_code,
            "callsign": callsign,
            "registration": reg,
            "aircraft_type": t_code,
            "aircraft_model": model,
            "registered_owner": owner,
            "lat": lat,
            "lon": lon,
            "alt_baro": alt_baro,
            "alt_geom": alt_geom,
            "ground_speed": gs or 0,
            "heading": track or 0,
            "vertical_rate": geom_rate or 0,
            "squawk": squawk,
            "emergency": emergency,
            "db_flags": db_flags,
            "timestamp": pt_dt.isoformat(),
            "last_seen_source": "adsb.lol",
        }

        try:
            rec = build_record(raw_ac, "adsb.lol", india_feature)
            if rec:
                # Exclude commercial flights per live ingestor rules
                if rec.get("aircraft_subcategory") == "Commercial Airliner":
                    continue
                # Full customer scope filter: Asia, Middle East & rest of world tracked;
                # Europe/North America/South America dropped except neighbour military
                if tracking_scope and tracking_scope.enabled():
                    keep, _ = tracking_scope.decide(rec)
                    if not keep:
                        continue
                sampled_records.append(rec)
        except Exception:
            pass

    if not sampled_records:
        return [], []

    # Run anomaly detection & rule engine
    anomalies = []
    prev_state = None
    for rec in sampled_records:
        obs_dt = datetime.fromisoformat(rec["timestamp"].replace("Z", "+00:00"))

        # 1. Standard rules (Squawk, unauthorized boundary, parallel, circling)
        try:
            anoms = detect_anomalies(rec, prev_state)
            if anoms:
                for a in anoms:
                    a["detected_at"] = obs_dt
                    anomalies.append(a)
            prev_state = rec
        except Exception:
            pass

        # 2. Military Boundary Rules (MIL-001 / MIL-002 / MIL-003)
        if mil_rules and rec.get("aircraft_category") == "Military":
            try:
                h_low = hex_code.lower()
                st = _mil_states.get(h_low)
                m_alerts, m_landings, new_st = mil_rules.evaluate(rec, st)
                if new_st:
                    _mil_states[h_low] = new_st
                for ma in m_alerts:
                    anomalies.append({
                        "hex": h_low,
                        "callsign": rec.get("callsign"),
                        "registration": rec.get("registration"),
                        "aircraft_type": rec.get("aircraft_type") or "Military",
                        "manufacturer": rec.get("manufacturer"),
                        "reg_country": rec.get("reg_country"),
                        "anomaly_type": ma.get("anomaly_type"),
                        "severity_level": ma.get("severity_level"),
                        "description": ma.get("description"),
                        "detected_lat": rec.get("lat"),
                        "detected_lon": rec.get("lon"),
                        "in_india_airspace": (ma.get("airspace") or "").lower() == "india",
                        "heading": rec.get("heading", 0),
                        "ground_speed": rec.get("ground_speed", 0),
                        "vertical_rate": rec.get("vertical_rate", 0),
                        "altitude_ft": rec.get("alt_geom", 0),
                        "rule_triggered": f"rule_{ma.get('rule_code', '').lower()}",
                        "rule_parameters": ma.get("rule_parameters", {}),
                        "source_api": "adsb.lol",
                        "detected_at": obs_dt,
                    })
            except Exception as e:
                logger.debug("MIL evaluation error for %s: %s", hex_code, e)

        # 3. VIP Aircraft Check
        h_code = hex_code.lower()
        reg_code = (rec.get("registration") or "").strip().upper()
        if h_code in VIP_HEX_SET or reg_code in VIP_REG_SET or any(vr in reg_code for vr in VIP_REG_SET):
            vip_sev = _severity_for("vip_aircraft_detected", "RULE-VIP-001", default="critical")
            desc = f"👑 VIP AIRCRAFT DETECTED: {reg_code or h_code} ({rec.get('aircraft_model', 'VIP Fleet')}) active at {rec.get('lat')}, {rec.get('lon')}."
            anomalies.append({
                "hex": h_code,
                "callsign": rec.get("callsign"),
                "registration": reg_code,
                "aircraft_type": rec.get("aircraft_type") or "VIP",
                "manufacturer": rec.get("manufacturer"),
                "reg_country": rec.get("reg_country") or "China",
                "anomaly_type": "vip_aircraft_detected",
                "severity_level": vip_sev,
                "description": desc,
                "detected_lat": rec.get("lat"),
                "detected_lon": rec.get("lon"),
                "in_india_airspace": rec.get("in_inner_zone", False),
                "heading": rec.get("heading", 0),
                "ground_speed": rec.get("ground_speed", 0),
                "vertical_rate": rec.get("vertical_rate", 0),
                "altitude_ft": rec.get("alt_geom", 0),
                "rule_triggered": "vip_live_rule",
                "rule_parameters": {"vip_reg": reg_code, "hex": h_code},
                "source_api": "adsb.lol",
                "detected_at": obs_dt,
            })

    return sampled_records, anomalies


def backfill_from_tar_stream(stream, start_dt: datetime, end_dt: datetime, conn) -> Tuple[int, int]:
    """Parse tar stream and ingest matching records."""
    total_recs = 0
    total_anoms = 0
    pending_recs = []
    pending_anoms = []

    try:
        with tarfile.open(fileobj=stream, mode="r|*") as tar:
            count = 0
            regional_aircraft_count = 0
            for member in tar:
                if not (member.name.endswith(".json") and "trace_full_" in member.name):
                    continue
                count += 1
                f = tar.extractfile(member)
                if not f:
                    continue
                data = f.read()
                try:
                    content = gzip.decompress(data).decode("utf-8")
                except Exception:
                    content = data.decode("utf-8")

                try:
                    aircraft_data = json.loads(content)
                except Exception:
                    continue

                recs, anoms = process_aircraft_trace(aircraft_data, start_dt, end_dt)
                if recs:
                    regional_aircraft_count += 1
                    pending_recs.extend(recs)
                if anoms:
                    pending_anoms.extend(anoms)

                if len(pending_recs) >= BATCH_INSERT_SIZE:
                    insert_batch(conn, pending_recs, pending_anoms)
                    total_recs += len(pending_recs)
                    total_anoms += len(pending_anoms)
                    logger.info("  Scanned %d aircraft (Regional matched: %d) | Ingested: %d records, %d anomalies",
                                count, regional_aircraft_count, total_recs, total_anoms)
                    pending_recs.clear()
                    pending_anoms.clear()

            # Flush remaining
            if pending_recs or pending_anoms:
                insert_batch(conn, pending_recs, pending_anoms)
                total_recs += len(pending_recs)
                total_anoms += len(pending_anoms)

    except Exception as e:
        logger.exception("Error reading tar stream: %s", e)

    return total_recs, total_anoms


def run_day_backfill(day_str: str, start_iso: str, end_iso: str):
    """
    Download and backfill a specific date release.
    Example: day_str = '2026.10.30'
    """
    tag = f"v{day_str}-planes-readsb-prod-0"
    url_base = f"https://github.com/adsblol/globe_history_2026/releases/download/{tag}"
    url_aa = f"{url_base}/{tag}.tar.aa"
    url_ab = f"{url_base}/{tag}.tar.ab"

    start_dt = datetime.fromisoformat(start_iso).replace(tzinfo=timezone.utc)
    end_dt = datetime.fromisoformat(end_iso).replace(tzinfo=timezone.utc)

    logger.info("================================================================================")
    logger.info("Processing Day: %s (%s to %s)", day_str, start_iso, end_iso)
    logger.info("Downloading and streaming from %s", tag)
    logger.info("================================================================================")

    # Use curl pipe into python stream
    cmd = f"curl -sL {url_aa} {url_ab}"
    proc = subprocess.Popen(cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=256*1024)

    conn = get_conn()
    try:
        with conn.cursor() as cur:
            logger.info("Cleaning previous adsb.lol records for %s window to avoid duplication...", day_str)
            cur.execute("""
                DELETE FROM flight_tracking_adsb.tactical_flight_history
                WHERE last_seen_source = 'adsb.lol' AND timestamp >= %s AND timestamp <= %s;
            """, (start_dt, end_dt))
            cur.execute("""
                DELETE FROM flight_tracking_adsb.flight_anomalies
                WHERE source_api = 'adsb.lol' AND detected_at >= %s AND detected_at <= %s;
            """, (start_dt, end_dt))
        conn.commit()

        t0 = time.time()
        recs, anoms = backfill_from_tar_stream(proc.stdout, start_dt, end_dt, conn)
        try:
            proc.stdout.close()
            if proc.poll() is None:
                proc.terminate()
        except Exception:
            pass

        elapsed = time.time() - t0
        logger.info("Day %s completed in %.1f minutes! Ingested %d records, %d anomalies.",
                    day_str, elapsed / 60.0, recs, anoms)

        # Rebuild daily stats and flight summaries
        day_date = datetime.strptime(day_str, "%Y.%m.%d").date()
        logger.info("Rebuilding daily_ingest_stats and flight_day_summary for %s...", day_date)
        if conn.closed:
            conn = get_conn()
        airports = load_airport_countries(conn)
        build_daily_stats(conn, day_date)
        build_day(conn, day_date, airports)
        logger.info("Rollups for %s updated successfully!", day_date)

    finally:
        conn.close()
        if proc.poll() is None:
            proc.kill()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Backfill ADS-B Outage directly to ShaktiDB")
    parser.add_argument("--day", choices=["29", "30", "31", "all"], default="30",
                        help="Which day to backfill (29, 30, 31, or all)")
    args = parser.parse_args()

    days_config = {
        "29": ("2026.10.29", "2026-10-29T05:37:35", "2026-10-29T23:59:59"),
        "30": ("2026.10.30", "2026-10-30T00:00:00", "2026-10-30T23:59:59"),
        "31": ("2026.10.31", "2026-10-31T00:00:00", "2026-10-31T05:19:56"),
    }

    if args.day == "all":
        for d in ["29", "30", "31"]:
            day_str, s_iso, e_iso = days_config[d]
            run_day_backfill(day_str, s_iso, e_iso)
    else:
        day_str, s_iso, e_iso = days_config[args.day]
        run_day_backfill(day_str, s_iso, e_iso)
