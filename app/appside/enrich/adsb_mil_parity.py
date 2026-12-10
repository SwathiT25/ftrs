"""ADS-B MIL-001/002/003 on the app side, PARITY MODE (v2 exception E3, design ADSB_APPSIDE_RULES_DESIGN.md step 4).

Runs the ADS-B team's own rule code, vendored unchanged (vendor/adsb_rules: mil_rules.py, nationality.py,
mil_airspace.py, and backfill_mil_rules_v2.py for its record builder and config loader), over the APP copy of the
flight database, i.e. over what crossed the air gap. It reads tactical_flight_history in arrival order (history is
insert-only, so the envelope's _ingest_seq is a safe cursor), keeps the per-aircraft sortie state in
appside.mil_parity_state, and writes what it would raise to appside.mil_parity_alerts. It SENDS NOTHING.

`--report` compares those alerts with the crawler's own MIL alerts (flight_anomalies, replicated from landing) per rule
and hour: the cutover gate in the design is "same alerts within one cycle, nothing extra or missing beyond 0.5 %".
Moving delivery here (and turning the ingestor's rules off) needs the owner (design steps 1-2).

  APPSIDE_ALLOWED_HOSTS=app-pg PGHOST=app-pg PGDATABASE=app_flight PGUSER=appside_adsb PGPASSWORD=... \
  python -m enrich.adsb_mil_parity [--once] [--batch 5000] | --report [--hours 24]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

VENDOR = Path(__file__).resolve().parent.parent / "vendor" / "adsb_rules"
REQUIRED_ENV = ("APPSIDE_ALLOWED_HOSTS", "PGHOST", "PGDATABASE", "PGUSER")
COLUMNS = ("hex, callsign, registration, aircraft_type, manufacturer, lat, lon, alt_baro, alt_geom, ground_speed, heading, "
           "vertical_rate, icao_type_code, timestamp")      # = backfill_mil_rules_v2's SELECT, so to_record gets the same row
STATE_SQL = """
CREATE TABLE IF NOT EXISTS appside.mil_parity_cursor (id int PRIMARY KEY DEFAULT 1 CHECK (id = 1), last_seq bigint NOT NULL);
CREATE TABLE IF NOT EXISTS appside.mil_parity_state (hex text PRIMARY KEY, state jsonb NOT NULL, updated_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS appside.mil_parity_alerts (
  id bigserial PRIMARY KEY, hex text NOT NULL, rule_code text NOT NULL, airspace text, severity text, event_key text,
  detected_at timestamptz NOT NULL, description text, rule_parameters jsonb, created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (hex, rule_code, event_key, detected_at));
"""


class Refused(SystemExit):
    pass


def check(env: dict) -> None:
    missing = [k for k in REQUIRED_ENV if not env.get(k, "").strip()]
    if missing:
        raise Refused(f"refused: set {', '.join(missing)}")
    allowed = {h.strip().lower() for h in env["APPSIDE_ALLOWED_HOSTS"].split(",") if h.strip()}
    if env["PGHOST"].strip().lower() not in allowed:
        raise Refused(f"refused: {env['PGHOST']} not in APPSIDE_ALLOWED_HOSTS")


def team_modules():
    sys.path.insert(0, str(VENDOR))
    import backfill_mil_rules_v2 as bf   # noqa: E402  (definitions only at import; main() is never called)
    import mil_rules                      # noqa: E402
    return bf, mil_rules


def _json_default(o):
    return o.isoformat() if hasattr(o, "isoformat") else str(o)


def step(conn, bf, mil_rules, cfg, mil_types, batch: int) -> tuple[int, int]:
    """One batch: -> (history rows read, alerts the rules would raise)."""
    with conn.cursor() as cur:
        cur.execute("SELECT last_seq FROM appside.mil_parity_cursor WHERE id = 1")
        row = cur.fetchone()
        last = row[0] if row else 0
        cur.execute(f"""SELECT {COLUMNS}, _ingest_seq FROM flight_tracking_adsb.tactical_flight_history
                        WHERE _ingest_seq > %s AND aircraft_category = 'Military' AND lat IS NOT NULL AND lon IS NOT NULL
                        ORDER BY _ingest_seq LIMIT %s""", (last, batch))
        rows = cur.fetchall()
        if not rows:
            # nothing military: still move the cursor past non-military rows so it does not rescan them
            cur.execute("SELECT max(_ingest_seq) FROM flight_tracking_adsb.tactical_flight_history WHERE _ingest_seq > %s", (last,))
            top = cur.fetchone()[0]
            if top:
                cur.execute("INSERT INTO appside.mil_parity_cursor (id, last_seq) VALUES (1, %s) "
                            "ON CONFLICT (id) DO UPDATE SET last_seq = EXCLUDED.last_seq", (top,))
            conn.commit()
            return 0, 0
        hexes = {(r[0] or "").lower() for r in rows}
        cur.execute("SELECT hex, state FROM appside.mil_parity_state WHERE hex = ANY(%s)", (list(hexes),))
        states = {h: (s if isinstance(s, dict) else json.loads(s)) for h, s in cur.fetchall()}
        reg = bf.registry_for(cur, {h.upper() for h in hexes})
        raised = 0
        for r in rows:
            rec = bf.to_record(r[:-1], reg, mil_types)
            alerts, _landings, st = mil_rules.evaluate(rec, states.get(rec["hex"]), cfg)
            if st is None:
                continue
            states[rec["hex"]] = st
            for a in alerts:
                cur.execute("""INSERT INTO appside.mil_parity_alerts (hex, rule_code, airspace, severity, event_key, detected_at,
                                   description, rule_parameters) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                               ON CONFLICT DO NOTHING""",
                            (rec["hex"], a["rule_code"], a.get("airspace"), a.get("severity_level"), a.get("event_key"),
                             rec["timestamp"], a.get("description"), json.dumps(a.get("rule_parameters", {}), default=_json_default)))
                raised += 1
        for h, st in states.items():
            cur.execute("""INSERT INTO appside.mil_parity_state (hex, state) VALUES (%s, %s::jsonb)
                           ON CONFLICT (hex) DO UPDATE SET state = EXCLUDED.state, updated_at = now()""",
                        (h, json.dumps(st, default=_json_default)))
        cur.execute("INSERT INTO appside.mil_parity_cursor (id, last_seq) VALUES (1, %s) "
                    "ON CONFLICT (id) DO UPDATE SET last_seq = EXCLUDED.last_seq", (rows[-1][-1],))
    conn.commit()
    return len(rows), raised


REPORT_SQL = """
WITH crawler AS (
  SELECT upper(replace(rule_triggered, 'rule_', '')) AS rule_code, date_trunc('hour', detected_at) AS hour, count(*) AS n
  FROM flight_tracking_adsb.flight_anomalies
  WHERE rule_triggered IN ('rule_mil-001', 'rule_mil-002', 'rule_mil-003') AND detected_at >= now() - make_interval(hours => %s)
  GROUP BY 1, 2),
app AS (
  SELECT rule_code, date_trunc('hour', detected_at) AS hour, count(*) AS n
  FROM appside.mil_parity_alerts WHERE detected_at >= now() - make_interval(hours => %s) GROUP BY 1, 2)
SELECT coalesce(c.rule_code, a.rule_code), coalesce(c.hour, a.hour), coalesce(c.n, 0), coalesce(a.n, 0)
FROM crawler c FULL JOIN app a ON a.rule_code = c.rule_code AND a.hour = c.hour ORDER BY 2, 1"""


def report(conn, hours: int) -> int:
    with conn.cursor() as cur:
        cur.execute(REPORT_SQL, (hours, hours))
        rows = cur.fetchall()
    tot_c = sum(r[2] for r in rows)
    tot_a = sum(r[3] for r in rows)
    print(f"MIL parity, last {hours} h: crawler raised {tot_c}, app side would raise {tot_a}")
    for code, hour, c, a in rows:
        mark = "" if c == a else "  <-- differs"
        print(f"  {hour:%d/%m %H:00} {code}  crawler {c:>4}  app {a:>4}{mark}")
    diff = abs(tot_c - tot_a)
    ok = diff <= max(0.005 * max(tot_c, tot_a), 0)
    print("PARITY OK" if ok else f"PARITY NOT MET: {diff} alert(s) differ")
    return 0 if ok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="enrich.adsb_mil_parity")
    ap.add_argument("--once", action="store_true"); ap.add_argument("--batch", type=int, default=5000)
    ap.add_argument("--interval", type=float, default=5.0)
    ap.add_argument("--report", action="store_true"); ap.add_argument("--hours", type=int, default=24)
    a = ap.parse_args(argv)
    env = dict(os.environ)
    check(env)
    import psycopg2
    conn = psycopg2.connect(host=env["PGHOST"], port=env.get("PGPORT", "5432"), dbname=env["PGDATABASE"], user=env["PGUSER"],
                            password=env.get("PGPASSWORD"), application_name="appside.adsb_mil_parity")
    if a.report:
        return report(conn, a.hours)
    with conn.cursor() as cur:
        cur.execute(STATE_SQL)
    conn.commit()
    bf, mil_rules = team_modules()
    with conn.cursor() as cur:
        cfg = bf.load_cfg(cur)
    conn.commit()
    mil_types = bf.military_typecodes()
    while True:
        n, raised = step(conn, bf, mil_rules, cfg, mil_types, a.batch)
        if n or a.once:
            print(json.dumps({"military_rows": n, "alerts": raised}), flush=True)
        if a.once and n < a.batch:
            return 0
        if not n:
            time.sleep(a.interval)


if __name__ == "__main__":
    sys.exit(main())
