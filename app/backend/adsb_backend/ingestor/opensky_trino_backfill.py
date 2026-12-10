"""
OpenSky Trino Historical Backfill Tool
Backfills missing flight tracking data directly from OpenSky Network's historical Trino database
into ShaktiDB (shaktidb_flight):
- 2026-10-29 (05:37:35 UTC to 23:59:59 UTC)
- 2026-10-30 (00:00:00 UTC to 23:59:59 UTC)
- 2026-10-31 (00:00:00 UTC to 05:19:56 UTC)

Applies:
- 15-second sampling cadence
- Customer scope (Asia, Middle East, Africa, Russia, Oceania; Europe/Americas excluded except neighbour military)
- Commercial airliners filtered out
- Rules & anomaly detection (emergency squawks, military rules, VIP watchlist)
- Daily rollups rebuild (daily_ingest_stats and flight_day_summary)
"""

import os
import sys
import time
import json
import logging
from datetime import datetime, timezone, timedelta
from typing import List, Dict, Tuple, Optional

# Add paths for imports
_CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
_BACKEND_DIR = os.path.abspath(os.path.join(_CURRENT_DIR, "..", ".."))
for p in [_BACKEND_DIR, os.path.join(_BACKEND_DIR, "adsb_backend"), _CURRENT_DIR]:
    if p not in sys.path:
        sys.path.insert(0, p)

import pandas as pd
import psycopg2
import psycopg2.extras
from pyopensky.trino import Trino

from ingest_shakti import (
    get_conn,
    load_india_boundary,
    build_record,
    detect_anomalies,
    _history_tuple,
    _INSERT_HISTORY_SQL,
    _INSERT_ANOMALIES_SQL,
    _severity_for,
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
logger = logging.getLogger("opensky_trino_backfill")

BATCH_INSERT_SIZE = 1000
india_feature = load_india_boundary()
_mil_states = {}


def _safe_int(v):
    if v is None:
        return None
    try:
        if pd.isna(v):
            return None
        return int(round(float(v)))
    except (ValueError, TypeError, OverflowError):
        return None


def _safe_float(v):
    if v is None:
        return None
    try:
        if pd.isna(v):
            return None
        f = float(v)
        return None if (pd.isna(f) or f != f) else f
    except (ValueError, TypeError, OverflowError):
        return None


def insert_batch(conn, records: List[Dict], anomalies: List[Dict]):
    """Insert records into tactical_flight_history and flight_anomalies."""
    if not records and not anomalies:
        return

    try:
        with conn.cursor() as cur:
            if records:
                for r in records:
                    if "is_country_predicted" not in r:
                        r["is_country_predicted"] = True
                    r["heading"] = _safe_int(r.get("heading"))
                    r["vertical_rate"] = _safe_int(r.get("vertical_rate"))
                    r["alt_geom"] = _safe_int(r.get("alt_geom"))
                    r["ground_speed"] = _safe_float(r.get("ground_speed"))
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
                        a.get("severity_level"), a.get("description"), _safe_float(a.get("detected_lat")),
                        _safe_float(a.get("detected_lon")), a.get("in_india_airspace", False), _safe_int(a.get("heading")),
                        _safe_float(a.get("ground_speed")), _safe_int(a.get("vertical_rate")), _safe_int(a.get("altitude_ft")),
                        a.get("rule_triggered"), json.dumps(a.get("rule_parameters", {})),
                        a.get("source_api", "opensky"), ts
                    ))
                    logger.debug("🚨 [OpenSky ANOMALY] %s - %s: %s (Hex: %s, Callsign: %s)",
                                 a.get("severity_level", "medium").upper(),
                                 a.get("anomaly_type", "anomaly"),
                                 a.get("description", ""),
                                 a.get("hex"), a.get("callsign"))

                psycopg2.extras.execute_values(cur, _INSERT_ANOMALIES_SQL, anomaly_tuples)

        conn.commit()
    except Exception as e:
        logger.error("DB batch write error: %s. Rolling back...", e)
        try:
            conn.rollback()
        except Exception:
            pass
        raise


def process_opensky_dataframe(df: pd.DataFrame, conn) -> Tuple[int, int]:
    """Process a downloaded 15s-sampled OpenSky dataframe and insert into ShaktiDB."""
    global _mil_states
    if df.empty:
        return 0, 0

    # 1. Fast pre-classification per aircraft
    ac_first = df.dropna(subset=["lat", "lon"]).drop_duplicates(subset=["icao24"])
    target_hexes = set()
    for row in ac_first.itertuples():
        hx = str(row.icao24 or "").strip().upper()
        cs = str(row.callsign).strip() if pd.notna(row.callsign) and str(row.callsign).strip() else None
        raw_ac = {
            "hex": hx,
            "callsign": cs,
            "lat": float(row.lat),
            "lon": float(row.lon),
            "last_seen_source": "opensky",
            "timestamp": pd.to_datetime(row.time, unit="s", utc=True).isoformat()
        }
        rec = build_record(raw_ac, "opensky", india_feature)
        if not rec:
            continue
        if rec.get("aircraft_subcategory") == "Commercial Airliner":
            continue
        target_hexes.add(hx)

    if not target_hexes:
        return 0, 0

    df_targets = df[df["icao24"].str.upper().isin(target_hexes)].sort_values(by=["icao24", "time"])
    logger.info("  Matched %d target aircraft (%d state vectors to process)", len(target_hexes), len(df_targets))

    pending_records = []
    pending_anomalies = []
    total_recs = 0
    total_anoms = 0

    # Process observations grouped by aircraft to maintain kinematics & anomaly states
    for hx, group in df_targets.groupby("icao24"):
        hex_code = str(hx).upper()
        prev_state = None
        for row in group.itertuples():
            v = float(row.velocity) if pd.notna(row.velocity) else 0.0
            vr = float(row.vertrate) if pd.notna(row.vertrate) else 0.0
            hd = float(row.heading) if pd.notna(row.heading) else 0.0
            ab = int(row.baroaltitude * 3.28084) if pd.notna(row.baroaltitude) else None
            ag = int(row.geoaltitude * 3.28084) if pd.notna(row.geoaltitude) else None
            sq = str(row.squawk).strip() if pd.notna(row.squawk) and str(row.squawk).strip() else None
            cs = str(row.callsign).strip() if pd.notna(row.callsign) and str(row.callsign).strip() else None

            obs_dt = pd.to_datetime(row.time, unit="s", utc=True).to_pydatetime()

            raw_ac = {
                "hex": hex_code,
                "callsign": cs,
                "registration": None,
                "aircraft_type": "unknown",
                "lat": float(row.lat),
                "lon": float(row.lon),
                "ground_speed": v * 1.94384,
                "heading": hd,
                "vertical_rate": vr * 196.85,
                "alt_baro": ab,
                "alt_geom": ag,
                "squawk": sq,
                "last_seen_source": "opensky",
                "timestamp": obs_dt.isoformat()
            }

            try:
                rec = build_record(raw_ac, "opensky", india_feature)
                if not rec:
                    continue
                if rec.get("aircraft_subcategory") == "Commercial Airliner":
                    continue
                if tracking_scope and tracking_scope.enabled():
                    keep, _ = tracking_scope.decide(rec)
                    if not keep:
                        continue

                pending_records.append(rec)

                # Anomaly detection & rules
                anoms = detect_anomalies(rec, prev_state)
                if anoms:
                    for a in anoms:
                        a["detected_at"] = obs_dt
                        a["source_api"] = "opensky"
                        pending_anomalies.append(a)
                prev_state = rec

                # Military rules
                if mil_rules and rec.get("aircraft_category") == "Military":
                    try:
                        h_low = hex_code.lower()
                        st = _mil_states.get(h_low)
                        m_alerts, _, new_st = mil_rules.evaluate(rec, st)
                        if new_st:
                            _mil_states[h_low] = new_st
                        for ma in m_alerts:
                            pending_anomalies.append({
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
                                "source_api": "opensky",
                                "detected_at": obs_dt,
                            })
                    except Exception:
                        pass

                # VIP Check
                h_low = hex_code.lower()
                reg_code = (rec.get("registration") or "").strip().upper()
                if h_low in VIP_HEX_SET or reg_code in VIP_REG_SET:
                    vip_sev = _severity_for("vip_aircraft_detected", "RULE-VIP-001", default="critical")
                    pending_anomalies.append({
                        "hex": h_low,
                        "callsign": rec.get("callsign"),
                        "registration": reg_code,
                        "aircraft_type": rec.get("aircraft_type") or "VIP",
                        "manufacturer": rec.get("manufacturer"),
                        "reg_country": rec.get("reg_country") or "China",
                        "anomaly_type": "vip_aircraft_detected",
                        "severity_level": vip_sev,
                        "description": f"👑 VIP AIRCRAFT DETECTED: {reg_code or h_low} via OpenSky.",
                        "detected_lat": rec.get("lat"),
                        "detected_lon": rec.get("lon"),
                        "in_india_airspace": rec.get("in_inner_zone", False),
                        "heading": rec.get("heading", 0),
                        "ground_speed": rec.get("ground_speed", 0),
                        "vertical_rate": rec.get("vertical_rate", 0),
                        "altitude_ft": rec.get("alt_geom", 0),
                        "rule_triggered": "vip_live_rule",
                        "rule_parameters": {"vip_reg": reg_code, "hex": h_low},
                        "source_api": "opensky",
                        "detected_at": obs_dt,
                    })

            except Exception as e:
                logger.debug("Error processing row: %s", e)

            if len(pending_records) >= BATCH_INSERT_SIZE:
                try:
                    insert_batch(conn, pending_records, pending_anomalies)
                    total_recs += len(pending_records)
                    total_anoms += len(pending_anomalies)
                    if total_recs % 20000 < BATCH_INSERT_SIZE:
                        pct = (total_recs / max(1, len(df_targets))) * 100
                        logger.info("    Progress: %d records, %d anomalies inserted (approx %.0f%%)",
                                    total_recs, total_anoms, pct)
                except Exception as e:
                    logger.error("Error inserting batch at %d records: %s", total_recs, e)
                finally:
                    pending_records.clear()
                    pending_anomalies.clear()

    if pending_records or pending_anomalies:
        try:
            insert_batch(conn, pending_records, pending_anomalies)
            total_recs += len(pending_records)
            total_anoms += len(pending_anomalies)
        except Exception as e:
            logger.error("Error inserting final batch: %s", e)

    return total_recs, total_anoms


def run_opensky_backfill_day(day_date: datetime.date, start_dt: datetime, end_dt: datetime):
    """Run OpenSky Trino backfill for a given day window."""
    logger.info("================================================================================")
    logger.info("OpenSky Trino Backfill: %s (%s to %s)", day_date, start_dt.isoformat(), end_dt.isoformat())
    logger.info("================================================================================")

    tr = Trino()
    conn = get_conn()

    try:
        # Always synchronize flight_anomalies id sequence
        with conn.cursor() as cur:
            cur.execute("""
                SELECT setval('flight_tracking_adsb.flight_anomalies_id_seq', 
                              (SELECT COALESCE(MAX(id), 1) FROM flight_tracking_adsb.flight_anomalies) + 1000);
            """)
        conn.commit()

        # Iterate hour by hour
        curr_hour_start = start_dt.replace(minute=0, second=0, microsecond=0)
        day_total_recs = 0
        day_total_anoms = 0
        t_day_start = time.time()

        while curr_hour_start < end_dt:
            curr_hour_end = curr_hour_start + timedelta(hours=1)
            q_start = max(curr_hour_start, start_dt)
            q_end = min(curr_hour_end, end_dt)

            if q_start >= q_end:
                curr_hour_start += timedelta(hours=1)
                continue

            if conn.closed:
                conn = get_conn()
            else:
                try:
                    conn.rollback()
                except Exception:
                    conn = get_conn()

            with conn.cursor() as cur:
                cur.execute("""
                    DELETE FROM flight_tracking_adsb.tactical_flight_history
                    WHERE last_seen_source = 'opensky' AND timestamp >= %s AND timestamp <= %s;
                """, (q_start, q_end))
                cur.execute("""
                    DELETE FROM flight_tracking_adsb.flight_anomalies
                    WHERE source_api = 'opensky' AND detected_at >= %s AND detected_at <= %s;
                """, (q_start, q_end))
            conn.commit()

            h_epoch = int(curr_hour_start.timestamp())
            t_start_epoch = int(q_start.timestamp())
            t_end_epoch = int(q_end.timestamp())

            logger.info("Querying OpenSky Trino: %s (UTC hour: %s)...", curr_hour_start.strftime("%Y-%m-%d %H:00"), h_epoch)
            sql = f"""
            SELECT time, icao24, lat, lon, velocity, heading, vertrate, callsign, onground, squawk, baroaltitude, geoaltitude
            FROM osky.state_vectors_data4
            WHERE hour = {h_epoch}
              AND time >= {t_start_epoch} AND time <= {t_end_epoch}
              AND time % 15 = 0
              AND lat IS NOT NULL AND lon IS NOT NULL
              AND (
                  NOT (
                      (lat BETWEEN 36 AND 72 AND lon BETWEEN -15 AND 42)
                      OR (lat BETWEEN 10 AND 85 AND lon BETWEEN -170 AND -50)
                      OR (lat BETWEEN -60 AND 15 AND lon BETWEEN -90 AND -30)
                  )
                  OR (
                      icao24 LIKE '76%' OR icao24 LIKE '78%' OR icao24 LIKE '79%' 
                      OR icao24 LIKE '7a%' OR icao24 LIKE '7b%' OR icao24 LIKE '73%' 
                      OR icao24 LIKE '4b%' OR icao24 LIKE '70%' OR icao24 LIKE '77%'
                  )
              )
            """

            try:
                t_q0 = time.time()
                df = tr.query(sql, cached=True)
                q_sec = time.time() - t_q0
                logger.info("  Trino returned %d rows in %.1fs. Processing records...", len(df), q_sec)

                recs, anoms = process_opensky_dataframe(df, conn)
                day_total_recs += recs
                day_total_anoms += anoms
                logger.info("  Hour completed: Ingested %d records, %d anomalies. (Day total: %d recs, %d anoms)",
                            recs, anoms, day_total_recs, day_total_anoms)

            except Exception as e:
                logger.error("  Error querying OpenSky for hour %s: %s", curr_hour_start, e)

            curr_hour_start += timedelta(hours=1)

        elapsed_min = (time.time() - t_day_start) / 60.0
        logger.info("Day %s completed in %.1f minutes! Ingested %d OpenSky records, %d anomalies.",
                    day_date, elapsed_min, day_total_recs, day_total_anoms)

        # Rebuild daily stats and flight summaries
        logger.info("Rebuilding daily_ingest_stats and flight_day_summary for %s...", day_date)
        if conn.closed:
            conn = get_conn()
        airports = load_airport_countries(conn)
        build_daily_stats(conn, day_date)
        build_day(conn, day_date, airports)
        logger.info("Rollups for %s updated successfully!", day_date)

    finally:
        conn.close()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Backfill OpenSky Trino Outage Data to ShaktiDB")
    parser.add_argument("--day", choices=["29", "30", "31", "all"], default="30",
                        help="Which day to backfill (29, 30, 31, or all)")
    parser.add_argument("--hour", type=int, default=None,
                        help="Optional specific hour (0-23) to backfill for the specified day")
    parser.add_argument("--start-hour", type=int, default=None,
                        help="Optional hour (0-23) to start backfilling from for the specified day")
    args = parser.parse_args()

    days_config = {
        "29": (datetime(2026, 10, 29).date(),
               datetime(2026, 10, 29, 5, 37, 35, tzinfo=timezone.utc),
               datetime(2026, 10, 29, 23, 59, 59, tzinfo=timezone.utc)),
        "30": (datetime(2026, 10, 30).date(),
               datetime(2026, 10, 30, 0, 0, 0, tzinfo=timezone.utc),
               datetime(2026, 10, 30, 23, 59, 59, tzinfo=timezone.utc)),
        "31": (datetime(2026, 10, 31).date(),
               datetime(2026, 10, 31, 0, 0, 0, tzinfo=timezone.utc),
               datetime(2026, 10, 31, 5, 19, 56, tzinfo=timezone.utc)),
    }

    if args.day == "all":
        for d in ["29", "30", "31"]:
            d_date, s_dt, e_dt = days_config[d]
            if args.hour is not None:
                h_s = s_dt.replace(hour=args.hour, minute=0, second=0)
                h_e = s_dt.replace(hour=args.hour, minute=59, second=59)
                s_dt = max(s_dt, h_s)
                e_dt = min(e_dt, h_e)
            elif args.start_hour is not None:
                h_s = s_dt.replace(hour=args.start_hour, minute=0, second=0)
                s_dt = max(s_dt, h_s)
            run_opensky_backfill_day(d_date, s_dt, e_dt)
    else:
        d_date, s_dt, e_dt = days_config[args.day]
        if args.hour is not None:
            h_s = s_dt.replace(hour=args.hour, minute=0, second=0)
            h_e = s_dt.replace(hour=args.hour, minute=59, second=59)
            s_dt = max(s_dt, h_s)
            e_dt = min(e_dt, h_e)
        elif args.start_hour is not None:
            h_s = s_dt.replace(hour=args.start_hour, minute=0, second=0)
            s_dt = max(s_dt, h_s)
        run_opensky_backfill_day(d_date, s_dt, e_dt)

