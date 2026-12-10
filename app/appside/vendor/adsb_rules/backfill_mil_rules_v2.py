"""Replay MIL-001/002/003 (v2 rules) over tactical_flight_history.

Replaces backfill_full_history_military_alerts.py (old rules, heuristic country/category, fixed
15-minute dedupe, hard-coded credentials).

  python backfill_mil_rules_v2.py --days 14                 # DRY RUN: read-only, prints what v2 would raise
  python backfill_mil_rules_v2.py --days 14 --apply         # backup old MIL alerts, delete them, insert v2 alerts,
                                                            # seed mil_track_state so the live ingestor carries on

History rows carry no provenance tags, so the replay applies the live path's hardened stage 1:
  military : real 6-digit ICAO address AND (operator-verified Military, a military ICAO type code, or a
             registry Military confirmed by the feed/an operator). A bare legacy 'Military' is NOT enough.
  country  : operator-verified (a verified 'Unknown' = not known), or the registry country when the ICAO
             hex-block allocation agrees with it. The history row's own reg_country / is_country_predicted
             is NOT trusted (the column defaulted to FALSE for rows written before it existed).
Alerts are written with their historical detected_at and alert_notified = TRUE (no e-mails).

Connection: ADSB_DATABASE_URL from the environment, else from backend/.env. Nothing is hard-coded.
"""
import argparse
import ast
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import psycopg2
import psycopg2.extras

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import mil_rules  # noqa: E402
from nationality import MIL_TRUST_TYPES, registry_country_corroborated, valid_icao_hex  # noqa: E402

BACKUP_TABLE = "flight_anomalies_mil_backup_20261011"
RULE_TRIGGERS = ("rule_mil-001", "rule_mil-002", "rule_mil-003")
UNKNOWN = {"", "unknown", "foreign", "----", "n/a", "none", "null", "unknown country"}


def db_url() -> str:
    url = os.getenv("ADSB_DATABASE_URL")
    if url:
        return url
    env = os.path.join(HERE, "..", ".env")
    for line in open(env, encoding="utf-8"):
        line = line.strip()
        if line.startswith("ADSB_DATABASE_URL="):
            return line.split("=", 1)[1].strip().strip("\"'")
    sys.exit("ADSB_DATABASE_URL not set (environment or backend/.env)")


def military_typecodes() -> set:
    """ICAO type codes trusted as military evidence (dual-use types excluded; see nationality.MIL_TRUST_TYPES)."""
    return set(MIL_TRUST_TYPES)


def load_cfg(cur):
    cur.execute("SELECT rule_code, enabled, severity_level, thresholds, monitored_countries "
                "FROM flight_tracking_adsb.rules_config WHERE rule_code IN ('MIL-001','MIL-002','MIL-003')")
    rows = {r[0]: {"rule_code": r[0], "enabled": r[1], "severity_level": r[2], "thresholds": r[3] or {},
                   "monitored_countries": [c.lower() for c in (r[4] or [])]} for r in cur.fetchall()}
    default = set(mil_rules.DEFAULT_MONITORED)
    for code, row in rows.items():
        if not default <= set(row["monitored_countries"]):
            print(f"  note: {code} monitored list in rules_config lacks {sorted(default - set(row['monitored_countries']))};"
                  " using the built-in list (apply DB/migrations/2026-10-11_mil_rules_v2.sql)")
            row["monitored_countries"] = list(default)
    return lambda code: rows.get(code)


def registry_for(cur, hexes):
    out = {}
    hexes = list(hexes)
    for i in range(0, len(hexes), 5000):
        cur.execute("SELECT upper(icao24), category, country, is_user_verified, typecode, category_source "
                    "FROM flight_tracking_adsb.classification_master_aircraft_registry "
                    "WHERE upper(icao24) = ANY(%s)", (hexes[i:i + 5000],))
        for h, cat, country, ver, typecode, csrc in cur.fetchall():
            old = out.get(h)
            new = (cat, country, bool(ver), typecode, csrc)
            # case-variant duplicates exist: keep the operator-verified / richer row
            if old is None or (new[2], bool(new[4]), sum(1 for v in new if v)) > (old[2], bool(old[4]), sum(1 for v in old if v)):
                out[h] = new
    return out


def to_record(row, reg, mil_types):
    """Same trust model as the live ingestor (see nationality.py / ingest_shakti._apply_*_provenance)."""
    (hex_, callsign, registration, atype, manufacturer, lat, lon, alt_baro, alt_geom, gs, hdg, vr,
     icao_type, ts) = row
    hex_u = (hex_ or "").upper()
    info = reg.get(hex_u)
    reg_cat, reg_country, verified, reg_type, reg_csrc = info if info else (None, None, False, None, None)
    real_hex = valid_icao_hex(hex_u)
    # military: a military ICAO type code (feed/import), or a registry Military backed by feed/operator
    mil_type = (icao_type or "").upper() in mil_types or (reg_type or "").upper() in mil_types
    military, cat_src = False, "inferred"
    if real_hex and verified and str(reg_cat or "").lower() == "military":
        military, cat_src = True, "user_verified"
    elif real_hex and mil_type:
        military, cat_src = True, "registry"
    elif real_hex and str(reg_cat or "").lower() == "military" and reg_csrc in ("feed", "user"):
        military, cat_src = True, "registry"
    # country: operator-verified, or a registry country the ICAO hex-block allocation confirms
    country, country_src = None, "predicted"
    c = str(reg_country or "").strip()
    if verified:
        country, country_src = (c if c.lower() not in UNKNOWN else "Unknown"), "user_verified"
    elif c.lower() not in UNKNOWN and registry_country_corroborated(hex_u, c):
        country, country_src = c, "registry"
    return {
        "hex": (hex_ or "").lower(), "callsign": callsign, "registration": registration, "aircraft_type": atype,
        "manufacturer": manufacturer, "lat": lat, "lon": lon, "alt_baro": alt_baro, "alt_geom": alt_geom,
        "ground_speed": gs, "heading": hdg, "vertical_rate": vr, "timestamp": ts,
        "aircraft_category": "Military" if military else "", "category_source": cat_src,
        "reg_country": country or "", "country_source": country_src,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--since", help="ISO date (UTC); overrides --days")
    ap.add_argument("--apply", action="store_true", help="write (default: dry run)")
    args = ap.parse_args()

    end = datetime.now(timezone.utc)
    start = datetime.fromisoformat(args.since).replace(tzinfo=timezone.utc) if args.since else end - timedelta(days=args.days)
    start = start.replace(hour=0, minute=0, second=0, microsecond=0)

    conn = psycopg2.connect(db_url(), connect_timeout=10)
    conn.set_session(readonly=True)
    cur = conn.cursor()
    cur.execute("SET statement_timeout = '180s'")
    cfg = load_cfg(cur)
    mil_types = military_typecodes()
    print(f"{'APPLY' if args.apply else 'DRY RUN'}: replaying {start:%Y-%m-%d} .. {end:%Y-%m-%d %H:%M} UTC")

    states, alerts, scanned = {}, [], 0
    day = start
    while day < end:
        nxt = day + timedelta(days=1)
        t0 = time.time()
        cur.execute("""
            SELECT hex, callsign, registration, aircraft_type, manufacturer, lat, lon, alt_baro, alt_geom,
                   ground_speed, heading, vertical_rate, icao_type_code, timestamp
              FROM flight_tracking_adsb.tactical_flight_history
             WHERE timestamp >= %s AND timestamp < %s AND aircraft_category = 'Military'
               AND lat IS NOT NULL AND lon IS NOT NULL
             ORDER BY hex, timestamp
        """, (day, min(nxt, end)))
        rows = cur.fetchall()
        reg = registry_for(cur, {(r[0] or "").upper() for r in rows})
        new = 0
        for row in rows:
            scanned += 1
            rec = to_record(row, reg, mil_types)
            a_list, l_list, st = mil_rules.evaluate(rec, states.get(rec["hex"]), cfg)
            if st is None:
                continue
            for a in a_list:
                st["alerted"][a["event_key"]]["row_id"] = len(alerts)
                alerts.append({"a": a, "rec": rec})
                new += 1
            for l in l_list:
                idx = l.get("row_id")
                if idx is not None and 0 <= idx < len(alerts):
                    when = mil_rules._fmt(mil_rules._aware(l["landed_at"]))
                    alerts[idx]["a"]["description"] += f" LANDED in {l['airspace']} at {when}."
                    alerts[idx]["a"]["landed"] = True
                    alerts[idx]["a"]["rule_parameters"].update(landed=True, landed_at=l["landed_at"], landed_airspace=l["airspace"])
            states[rec["hex"]] = st
        print(f"  {day:%Y-%m-%d}: {len(rows):>8,} military rows -> {new:>5,} alerts  ({time.time() - t0:.0f}s)", flush=True)
        day = nxt
        time.sleep(1)   # be gentle with the shared pool

    by_rule, by_air = {}, {}
    for x in alerts:
        by_rule[x["a"]["rule_code"]] = by_rule.get(x["a"]["rule_code"], 0) + 1
        k = (x["a"]["rule_code"], x["a"]["airspace"])
        by_air[k] = by_air.get(k, 0) + 1
    print(f"\nscanned {scanned:,} rows, v2 would raise {len(alerts):,} alerts: {by_rule}")
    for (code, air), n in sorted(by_air.items(), key=lambda kv: -kv[1])[:25]:
        print(f"  {code}  {air:<24} {n:>5,}")
    cur.execute("SELECT rule_triggered, count(*) FROM flight_tracking_adsb.flight_anomalies "
                "WHERE rule_triggered = ANY(%s) GROUP BY 1", (list(RULE_TRIGGERS),))
    print("existing (old-rule) MIL alerts that --apply would back up and replace:", dict(cur.fetchall()))
    conn.close()
    if not args.apply:
        print("\n(dry run: nothing written)")
        return

    w = psycopg2.connect(db_url(), connect_timeout=10)
    wc = w.cursor()
    wc.execute(f"CREATE TABLE IF NOT EXISTS flight_tracking_adsb.{BACKUP_TABLE} AS "
               "SELECT * FROM flight_tracking_adsb.flight_anomalies WHERE false")
    # Only alerts up to the replay's end: anything the live ingestor raised while this ran is kept.
    wc.execute(f"INSERT INTO flight_tracking_adsb.{BACKUP_TABLE} "
               "SELECT * FROM flight_tracking_adsb.flight_anomalies WHERE rule_triggered = ANY(%s) AND detected_at <= %s "
               f"AND id NOT IN (SELECT id FROM flight_tracking_adsb.{BACKUP_TABLE})", (list(RULE_TRIGGERS), end))
    wc.execute("DELETE FROM flight_tracking_adsb.flight_anomalies WHERE rule_triggered = ANY(%s) AND detected_at <= %s",
               (list(RULE_TRIGGERS), end))
    print(f"backed up and removed {wc.rowcount:,} old-rule alerts (table {BACKUP_TABLE})")
    ids = {}
    for i in range(0, len(alerts), 2000):
        chunk = alerts[i:i + 2000]
        vals = []
        for x in chunk:
            a, r = x["a"], x["rec"]
            vals.append((r["hex"], r["callsign"], r["registration"], r["aircraft_type"], r["manufacturer"], r["reg_country"],
                         a["anomaly_type"], a["severity_level"], a["description"], r["lat"], r["lon"],
                         a["airspace"].lower() == "india", r["heading"] or 0, r["ground_speed"] or 0, r["vertical_rate"] or 0,
                         r["alt_geom"] or 0, f"rule_{a['rule_code'].lower()}",
                         json.dumps({**a["rule_parameters"], "backfilled": True}), "history_backfill_v2", True, r["timestamp"]))
        psycopg2.extras.execute_values(wc, """
            INSERT INTO flight_tracking_adsb.flight_anomalies (
                hex, callsign, registration, aircraft_type, manufacturer, reg_country, anomaly_type, severity_level,
                description, detected_lat, detected_lon, in_india_airspace, heading, ground_speed, vertical_rate,
                altitude_ft, rule_triggered, rule_parameters, source_api, alert_notified, detected_at)
            VALUES %s RETURNING id""", vals, page_size=2000)
        for j, (rid,) in enumerate(wc.fetchall()):
            ids[i + j] = rid
    # states from earlier runs reference alerts that were just removed; states the live engine wrote since stay
    wc.execute("DELETE FROM flight_tracking_adsb.mil_track_state WHERE updated_at <= %s", (end,))
    # seed the live engine's state so the ingestor continues each sortie instead of re-alerting
    cutoff = end - timedelta(minutes=60)
    seeded = []
    for h, st in states.items():
        if mil_rules._aware(st["last_ts"]) < cutoff:
            continue
        for v in st["alerted"].values():
            v["row_id"] = ids.get(v.get("row_id"))
        seeded.append((h, psycopg2.extras.Json(st)))
    if seeded:
        psycopg2.extras.execute_values(wc, """
            INSERT INTO flight_tracking_adsb.mil_track_state (hex, state, updated_at) VALUES %s
            ON CONFLICT (hex) DO NOTHING""",
            seeded, template="(%s, %s, NOW())")
    w.commit()
    print(f"inserted {len(alerts):,} alerts, seeded {len(seeded):,} live sortie states. Done.")


if __name__ == "__main__":
    main()
