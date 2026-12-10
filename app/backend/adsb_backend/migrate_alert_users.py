"""One-shot migration: ADS-B's own user data -> the platform's users (app_users), keyed by platform id.

    python -m adsb_backend.migrate_alert_users              # dry run: prints the plan, writes nothing
    python -m adsb_backend.migrate_alert_users --apply      # backs the old tables up, then migrates
    ... --map 8=12 --map 9=15                               # ADS-B user id -> platform user id for people with no matching e-mail

What moves
  * ADS-B `users` are matched to `app_users` by e-mail (case-insensitive) or by --map. Unmatched users are listed, never created.
  * `user_alert_preferences`: e-mail / SMS approvals become `alert_channel_prefs` for the matched platform user. The old group selection
    (`selected_alerts`) never influenced delivery, so rules start ON for everyone (the old selection is kept in the audit trail).
    Rows already keyed by a platform id (written by the old platform bridge) win over a local row mapped to the same user.
  * `sent_alerts_log`: `platform_user_id` is back-filled (by mapped user id, else by recipient address); the old column is untouched.
  * `custom_user_rules`: stay shared (they were all admin-made); the creator's platform id is recorded when the e-mail matches.
Backups: legacy_users_backup_<date>, legacy_user_alert_preferences_backup_<date> (plus sessions / menus) in the same schema. Nothing is dropped.
"""
import argparse
import json
import os
import sys
from datetime import date

import psycopg2

SCHEMA = "flight_tracking_adsb"
TAG = date.today().strftime("%Y%m%d")


def _env():
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, os.path.dirname(here))
    try:
        from dotenv import load_dotenv
        load_dotenv(os.path.join(os.path.dirname(here), ".env"))
    except Exception:
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--map", action="append", default=[], help="ADSB_USER_ID=PLATFORM_USER_ID")
    args = ap.parse_args()
    _env()
    from auth.user_store import NEWS_PG
    from adsb_backend import alert_config_schema
    manual = {}
    for m in args.map:
        a, b = m.split("=")
        manual[int(a)] = int(b)

    pc = psycopg2.connect(**NEWS_PG.as_dsn_kwargs())
    pc.set_session(readonly=True)
    with pc.cursor() as cur:
        cur.execute("SELECT id, lower(COALESCE(email,'')), username, role, is_active FROM app_users")
        plat = {r[0]: r for r in cur.fetchall()}
    by_email = {}
    for r in plat.values():
        if r[1]:
            by_email.setdefault(r[1], []).append(r)

    wc = psycopg2.connect(os.environ.get("ADSB_DATABASE_URL") or os.environ["DATABASE_URL"])
    cur = wc.cursor()
    cur.execute(f"SELECT id, lower(email), full_name, role, COALESCE(is_active, TRUE) FROM {SCHEMA}.users ORDER BY id")
    local = cur.fetchall()

    idmap, unmatched, notes = {}, [], []
    for lid, email, name, role, active in local:
        if lid in manual:
            idmap[lid] = manual[lid]
            continue
        cand = by_email.get(email or "", [])
        if not cand:
            unmatched.append({"adsb_id": lid, "email_or_username": email, "name": name, "role": role, "active": active})
        else:
            # several platform accounts can share an e-mail; prefer one with the same role, then the lowest id
            cand = sorted(cand, key=lambda r: (r[3] != role, r[0]))
            idmap[lid] = cand[0][0]
            if len(cand) > 1:
                notes.append(f"ADS-B user {lid} ({email}) matches {len(cand)} platform accounts {[c[0] for c in cand]}; used {cand[0][0]}")

    cur.execute(f"SELECT user_id, selected_alerts, email_alerts_approved, sms_alerts_approved FROM {SCHEMA}.user_alert_preferences ORDER BY user_id")
    prefs = cur.fetchall()
    local_ids = {r[0] for r in local}
    channel_rows, skipped_prefs = {}, []
    for uid, sel, em, sm in prefs:
        if uid in local_ids:                       # a local ADS-B id
            target = idmap.get(uid)
            if target is None:
                skipped_prefs.append(uid)
                continue
            channel_rows.setdefault(target, (bool(em), bool(sm), "local"))
        else:                                      # already a platform id
            if uid in plat:
                channel_rows[uid] = (bool(em), bool(sm), "platform")   # overrides a local row mapped to the same user
            else:
                skipped_prefs.append(uid)

    plan = {"adsb_users": len(local), "matched": len(idmap), "id_map": idmap, "unmatched_users": unmatched, "notes": notes,
            "channel_rows_to_write": {str(k): {"email": v[0], "sms": v[1], "from": v[2]} for k, v in channel_rows.items()},
            "preferences_skipped": skipped_prefs}
    cur.execute(f"SELECT count(*), count(*) FILTER (WHERE user_id IS NOT NULL) FROM {SCHEMA}.sent_alerts_log")
    plan["sent_alerts_log_rows"], plan["with_local_user"] = cur.fetchone()
    print(json.dumps(plan, indent=2, default=str))
    if unmatched:
        print(f"\n{len(unmatched)} ADS-B user(s) have no platform account and are NOT migrated. Re-run with --map ADSB_ID=PLATFORM_ID, or create the accounts first.")
    if not args.apply:
        print("\nDry run: nothing written. Add --apply to migrate.")
        return

    alert_config_schema.apply_sync(cur)
    for src, name in (("users", "users"), ("user_alert_preferences", "user_alert_preferences"), ("user_sessions", "user_sessions"),
                      ("role_menu_permissions", "role_menu_permissions"), ("sent_alerts_log", "sent_alerts_log"), ("custom_user_rules", "custom_user_rules")):
        cur.execute(f"CREATE TABLE IF NOT EXISTS {SCHEMA}.legacy_{name}_backup_{TAG} AS SELECT * FROM {SCHEMA}.{src}")
    for target, (em, sm, origin) in channel_rows.items():
        cur.execute(f"""INSERT INTO {SCHEMA}.alert_channel_prefs (user_id, email_enabled, sms_enabled, decided_by, decided_at)
                        VALUES (%s, %s, %s, 'migration', NOW()) ON CONFLICT (user_id) DO NOTHING""", (target, em, sm))
    for uid, sel, em, sm in prefs:
        target = idmap.get(uid) if uid in local_ids else (uid if uid in plat else None)
        if target:
            cur.execute(f"INSERT INTO {SCHEMA}.alert_config_audit (actor_email, user_id, action, detail) VALUES ('migration', %s, 'migrated_preferences', %s)",
                        (target, json.dumps({"legacy_user_id": uid, "legacy_selected_alerts": sel, "email": em, "sms": sm})))
    if idmap:
        vals = ",".join(cur.mogrify("(%s,%s)", kv).decode() for kv in idmap.items())
        cur.execute(f"UPDATE {SCHEMA}.sent_alerts_log l SET platform_user_id = m.pid FROM (VALUES {vals}) AS m(lid, pid) "
                    f"WHERE l.user_id = m.lid AND l.platform_user_id IS NULL")
        n1 = cur.rowcount
    else:
        n1 = 0
    n2 = 0
    for email, rows in by_email.items():
        cur.execute(f"UPDATE {SCHEMA}.sent_alerts_log SET platform_user_id = %s WHERE platform_user_id IS NULL AND lower(recipient_address) = %s",
                    (sorted(rows, key=lambda r: r[0])[0][0], email))
        n2 += cur.rowcount
    cur.execute(f"SELECT rule_code, lower(created_by) FROM {SCHEMA}.custom_user_rules WHERE owner_user_id IS NULL")
    for code, creator in cur.fetchall():
        rows = by_email.get(creator or "")
        if rows:
            cur.execute(f"UPDATE {SCHEMA}.custom_user_rules SET owner_user_id = %s, owner_email = %s WHERE rule_code = %s", (rows[0][0], creator, code))
    wc.commit()
    print(f"\nApplied. Backups legacy_*_backup_{TAG}. Channel rows: {len(channel_rows)}. sent_alerts_log back-filled: {n1} by user, {n2} by address.")


if __name__ == "__main__":
    main()
