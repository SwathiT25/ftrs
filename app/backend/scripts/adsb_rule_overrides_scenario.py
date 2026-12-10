"""Personal rule versions end to end through the delivery cycle: who is e-mailed for the shared alert and for each user's own version.
Fake users, stubbed mail, cleaned up afterwards.  Run from backend/:  ADSB_DATABASE_URL=... python -m scripts.adsb_rule_overrides_scenario"""
import os, json, psycopg2
os.environ["ADSB_ALERT_EMAIL_DEFAULT"] = "false"
from adsb_backend import alert_delivery as ad, alert_config as ac
from adsb_backend import alert_config_schema as sch, user_areas_schema as uas
S = "flight_tracking_adsb"
sent = []
ad.send_mail = lambda cfg, to, subj, h, p: (sent.append((to, subj, p)) or "sent"); ad.time.sleep = lambda *_: None
EM = {900001: "a.user@test.invalid", 900002: "b.user@test.invalid", 900003: "c.user@test.invalid", 900004: "d.user@test.invalid"}
FAKE = {i: {"id": i, "email": e, "name": e[0].upper(), "role": "user", "active": True, "phone": ""} for i, e in EM.items()}
ac.platform_users = lambda force=False: FAKE
c = psycopg2.connect(os.environ["ADSB_DATABASE_URL"]); cur = c.cursor(); ids = []
sch.apply_sync(cur); uas.apply_sync(cur); c.commit()
try:
    cur.execute(f"INSERT INTO {S}.alert_channel_prefs (user_id,email_enabled) VALUES (900001,TRUE),(900002,TRUE),(900003,TRUE),(900004,TRUE)")
    # A: own version only; B: both (own version raised the same alert); C: never customised; D: AIR-001 untouched, e-mail off for RULE-009 only
    cur.execute(f"""INSERT INTO {S}.user_rule_overrides (owner_user_id, rule_code, owner_email, mode, add_airports) VALUES
                    (900001,'AIR-001','a.user@test.invalid','edited','["VABB"]'), (900002,'AIR-001','b.user@test.invalid','both','["VABB"]')""")
    cur.execute(f"INSERT INTO {S}.user_rule_overrides (owner_user_id, rule_code, owner_email, channels) VALUES (900004,'RULE-009','d.user@test.invalid','{{\"email\": false}}')")
    ins = f"""INSERT INTO {S}.flight_anomalies (hex,callsign,anomaly_type,severity_level,description,detected_lat,detected_lon,rule_triggered,rule_parameters,alert_notified,detected_at)
              VALUES (%s,%s,%s,'high',%s,10,20,%s,%s,FALSE,NOW()) RETURNING id"""
    def alert(h, cs, atype, desc, rt, params):
        cur.execute(ins, (h, cs, atype, desc, rt, json.dumps(params))); ids.append(cur.fetchone()[0])
    alert("zzr001", "SHAREDAIR", "priority_airbase_alert", "scenario shared AIR-001", "AIR-001", {"rule_code": "AIR-001", "geotag": True})
    alert("zzr001", "OWNAIRA", "priority_airbase_alert", "scenario A's own AIR-001", "AIR-001", {"rule_code": "AIR-001", "audience": "private", "owner": "a.user@test.invalid", "variant": True})
    alert("zzr001", "OWNAIRB", "priority_airbase_alert", "scenario B's own AIR-001", "AIR-001", {"rule_code": "AIR-001", "audience": "private", "owner": "b.user@test.invalid", "variant": True})
    alert("zzr002", "SHAREDCIRC", "circling_pattern", "scenario shared RULE-009", "RULE-009", {"live_path_rule": True})
    c.commit()
    ad.run_cycle(c, hex_like="zzr%")
    got = {}
    for to, subj, p in sent:
        got.setdefault(to, set()).update(k for k in ("SHAREDAIR", "OWNAIRA", "OWNAIRB", "SHAREDCIRC") if k in p)
    mine = {to: [s for t, s, _ in sent if t == to] for to in EM.values()}
    want = {"a.user@test.invalid": {"OWNAIRA", "SHAREDCIRC"},                       # own version only for AIR-001; everything else as before
            "b.user@test.invalid": {"OWNAIRB", "SHAREDCIRC"},                       # shared AIR-001 copy replaced by their own version
            "c.user@test.invalid": {"SHAREDAIR", "SHAREDCIRC"},                     # never customised: exactly as before
            "d.user@test.invalid": {"SHAREDAIR"}}                                   # e-mail off for RULE-009
    ok = True
    for to, w in want.items():
        g = got.get(to, set()); flag = g == w; ok &= flag
        print(f"{to:22s} got {sorted(g)}  expected {sorted(w)}  {'OK' if flag else 'MISMATCH'}")
    flagged = any("(your version)" in p for _, _, p in sent)
    print("subject marks the personal version:", flagged); ok &= flagged
    print("RESULT:", "PASS" if ok else "FAIL")
finally:
    c.rollback(); cur = c.cursor()
    cur.execute(f"DELETE FROM {S}.sent_alerts_log WHERE anomaly_id = ANY(%s)", (ids,)); cur.execute(f"DELETE FROM {S}.alert_delivered WHERE anomaly_id = ANY(%s)", (ids,))
    cur.execute(f"DELETE FROM {S}.flight_anomalies WHERE id = ANY(%s)", (ids,))
    cur.execute(f"DELETE FROM {S}.user_rule_overrides WHERE owner_user_id BETWEEN 900001 AND 900004")
    cur.execute(f"DELETE FROM {S}.alert_channel_prefs WHERE user_id BETWEEN 900001 AND 900004")
    c.commit(); print("cleaned up")
