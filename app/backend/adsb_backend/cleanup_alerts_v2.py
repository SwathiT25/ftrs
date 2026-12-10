"""One-shot cleanup of flight_anomalies after the 2026-10-11 rule-engine rework.

  python cleanup_alerts_v2.py            # dry run: counts per reason, nothing written
  python cleanup_alerts_v2.py --apply    # back up to flight_anomalies_cleanup_backup_20261011, then delete

Removes (MIL-001/002/003 are rebuilt separately by backfill_mil_rules_v2.py):
  legacy     FOREIGN_MILITARY_GEOGRAPHIC_ALERT rows (heuristic military in monitored airspace; rule removed)
  untrusted  identity-dependent alerts (boundary_violation, border_recon, repeat_incursion, bomber_transit,
             iff_deactivation, proxy_corridor) whose aircraft fails the trust gate the live rules now apply
             (trusted military and/or trusted non-Indian country: data source, hardened stage-1 registry, operator)
  duplicate  repeats of the same aircraft + alert type inside the dedupe window (60 min for squawks, 6 h otherwise)
and the notification-log rows (sent_alerts_log) that quote the text of the legacy / untrusted alerts.
"""
import argparse
import os
import sys
from collections import Counter
from datetime import timedelta

import psycopg2

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from backfill_mil_rules_v2 import db_url, military_typecodes, registry_for, to_record  # noqa: E402
from nationality import trusted_country, trusted_military  # noqa: E402

BACKUP = "flight_anomalies_cleanup_backup_20261011"
LEGACY_TYPES = ("foreign_military_geographical_alert", "foreign_military_takeoff_landing")
NEEDS_MILITARY = {"boundary_violation", "iff_deactivation", "bomber_transit", "proxy_corridor"}
NEEDS_FOREIGN = NEEDS_MILITARY | {"border_recon", "repeat_incursion"}
WINDOWS = {"emergency_squawk": timedelta(minutes=60), "emergency_squawk_7500": timedelta(minutes=60)}
DEFAULT_WINDOW = timedelta(hours=6)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    conn = psycopg2.connect(db_url(), connect_timeout=10)
    cur = conn.cursor()
    cur.execute("SELECT id, hex, anomaly_type, rule_triggered, detected_at, description, callsign, registration, aircraft_type, "
                "detected_lat, detected_lon FROM flight_tracking_adsb.flight_anomalies "
                "WHERE coalesce(rule_triggered,'') NOT ILIKE 'rule_mil-%' ORDER BY detected_at")
    rows = cur.fetchall()
    mil_types = military_typecodes()
    reg = registry_for(cur, {(r[1] or "").upper() for r in rows})
    delete, why, texts = {}, Counter(), []
    for (id_, hex_, atype, rtrig, ts, desc, cs, regn, actype, lat, lon) in rows:
        if atype in LEGACY_TYPES or rtrig == "FOREIGN_MILITARY_GEOGRAPHIC_ALERT":
            delete[id_] = "legacy"
        elif atype in NEEDS_FOREIGN:
            rec = to_record((hex_, cs, regn, actype, None, lat, lon, None, None, None, None, None, None, ts), reg, mil_types)
            ok = trusted_country(rec) not in (None, "India") and (atype not in NEEDS_MILITARY or trusted_military(rec))
            if not ok:
                delete[id_] = "untrusted"
        if id_ in delete:
            why[delete[id_]] += 1
            if desc:
                texts.append(desc)
    # duplicates among what survives
    last_kept = {}
    for (id_, hex_, atype, rtrig, ts, desc, *_rest) in rows:
        if id_ in delete:
            continue
        key = ((hex_ or "").lower(), atype)
        if key in last_kept and ts - last_kept[key] < WINDOWS.get(atype, DEFAULT_WINDOW):
            delete[id_] = "duplicate"
            why["duplicate"] += 1
        else:
            last_kept[key] = ts
    by_type = Counter((delete[r[0]], r[2]) for r in rows if r[0] in delete)
    print("rows evaluated (non-MIL):", len(rows))
    print("to delete:", dict(why))
    for (reason, atype), n in sorted(by_type.items(), key=lambda kv: -kv[1]):
        print(f"  {reason:<10} {atype:<40} {n:>5}")
    notif = 0
    if texts:
        cur.execute("SELECT count(*) FROM flight_tracking_adsb.sent_alerts_log l WHERE EXISTS "
                    "(SELECT 1 FROM unnest(%s::text[]) t WHERE position(t in l.message) > 0)", (sorted(set(texts)),))
        notif = cur.fetchone()[0]
    print("notification-log rows quoting legacy/untrusted alerts:", notif)
    if not args.apply:
        print("(dry run: nothing written)")
        return
    ids = list(delete)
    w = psycopg2.connect(db_url(), connect_timeout=10)
    wc = w.cursor()
    wc.execute(f"CREATE TABLE IF NOT EXISTS flight_tracking_adsb.{BACKUP} AS SELECT * FROM flight_tracking_adsb.flight_anomalies WHERE false")
    for i in range(0, len(ids), 5000):
        chunk = ids[i:i + 5000]
        wc.execute(f"INSERT INTO flight_tracking_adsb.{BACKUP} SELECT * FROM flight_tracking_adsb.flight_anomalies "
                   f"WHERE id = ANY(%s) AND id NOT IN (SELECT id FROM flight_tracking_adsb.{BACKUP})", (chunk,))
    for i in range(0, len(ids), 5000):
        wc.execute("DELETE FROM flight_tracking_adsb.flight_anomalies WHERE id = ANY(%s)", (ids[i:i + 5000],))
    print("deleted alerts:", len(ids), "(backup table", BACKUP + ")")
    wc.execute("CREATE TABLE IF NOT EXISTS flight_tracking_adsb.sent_alerts_log_cleanup_backup_20261011 AS "
               "SELECT * FROM flight_tracking_adsb.sent_alerts_log WHERE false")
    legacy_texts = sorted({t for t in texts if t})
    removed = 0
    for i in range(0, len(legacy_texts), 500):
        chunk = legacy_texts[i:i + 500]
        wc.execute("INSERT INTO flight_tracking_adsb.sent_alerts_log_cleanup_backup_20261011 "
                   "SELECT l.* FROM flight_tracking_adsb.sent_alerts_log l WHERE EXISTS "
                   "(SELECT 1 FROM unnest(%s::text[]) t WHERE position(t in l.message) > 0) "
                   "AND l.id NOT IN (SELECT id FROM flight_tracking_adsb.sent_alerts_log_cleanup_backup_20261011)", (chunk,))
        wc.execute("DELETE FROM flight_tracking_adsb.sent_alerts_log l WHERE EXISTS "
                   "(SELECT 1 FROM unnest(%s::text[]) t WHERE position(t in l.message) > 0)", (chunk,))
        removed += wc.rowcount
    w.commit()
    print("deleted notification-log rows:", removed)


if __name__ == "__main__":
    main()
