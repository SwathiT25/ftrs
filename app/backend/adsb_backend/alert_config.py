"""Per-user alert configuration: which rules a user is told about, on which channels, and to which addresses.

Rules of the game
  * Identity is the platform account (`app_users`); everything here is keyed by its id.
  * A user's own settings concern that user only. Admin-made things (core rule settings, shared custom rules) reach everyone and
    are marked as set by the admin. Admins can see and change every user's settings.
  * Every rule starts ON for everyone. A user's change is a *request*: it takes effect only after an admin approves it.
    An admin's own change (for themselves or for another user) takes effect at once.
  * Extra e-mail addresses: the address owner confirms by link, then an admin approves, then alerts are sent there.
  * Private alerts (a user's own custom rule, zone alert, private watchlist entry) go to that user only; admins see them in the app.

The resolver (`resolve_recipients`) is pure; the rest talks to the ADS-B database with a psycopg2 cursor.
"""
import hashlib
import json
import os
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

import psycopg2.errors
import psycopg2.extras

SCHEMA = "flight_tracking_adsb"
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]{1,255}\.[A-Za-z]{2,24}$")
MAX_EXTRA_EMAILS = 25
VERIFY_HOURS = 48
PSEUDO_PREFIXES = ("WATCHLIST", "ZONE-", "VIP")        # alerts of a user's own watch / zone rule or the VIP fleet: no per-rule switch

_PLAT = {"t": -1e9, "users": {}}
_PLAT_LOCK = threading.Lock()


def norm_email(e):
    return str(e or "").strip().lower()


def valid_email(e):
    return bool(EMAIL_RE.match(str(e or "").strip()))


def email_default_on():
    return os.environ.get("ADSB_ALERT_EMAIL_DEFAULT", "false").strip().lower() in ("1", "true", "yes")


# ── platform users (app_users in shaktidb_news, with flight_tracking_adsb mirror for isolated consumer) ───────────
MIRROR_TABLE_SQL = f"""
CREATE TABLE IF NOT EXISTS {SCHEMA}.platform_users_mirror (
    id TEXT PRIMARY KEY,
    email TEXT,
    username TEXT,
    name TEXT,
    role TEXT DEFAULT 'user',
    active BOOLEAN DEFAULT TRUE,
    phone TEXT DEFAULT '',
    synced_at TIMESTAMPTZ DEFAULT NOW()
);
"""


def _read_mirror_users():
    dsn = os.environ.get("ADSB_DATABASE_URL") or os.environ.get("SHAKTI_DB_URL") or os.environ.get("DATABASE_URL")
    if not dsn:
        return None
    import psycopg2
    c = psycopg2.connect(dsn, connect_timeout=5)
    try:
        c.set_session(readonly=True)
        with c.cursor() as cur:
            cur.execute(
                f"SELECT id, COALESCE(email,''), COALESCE(username,''), COALESCE(name,''), "
                f"COALESCE(role,'user'), COALESCE(active, TRUE), COALESCE(phone,'') "
                f"FROM {SCHEMA}.platform_users_mirror"
            )
            rows = cur.fetchall()
    finally:
        c.close()
    out = {}
    for r in rows:
        uid = int(r[0]) if str(r[0]).lstrip("-").isdigit() else r[0]
        out[uid] = {
            "id": uid,
            "email": norm_email(r[1]),
            "username": r[2],
            "name": r[3] or r[2],
            "role": r[4] or "user",
            "active": bool(r[5]),
            "phone": str(r[6]).strip(),
        }
    return out


def fetch_platform_users_direct():
    """Read all accounts directly from the unified auth user table (NEWS_PG.app_users)."""
    from auth.user_store import NEWS_PG
    kw = dict(NEWS_PG.as_dsn_kwargs())
    kw["connect_timeout"] = 5
    import psycopg2
    c = psycopg2.connect(**kw)
    try:
        c.set_session(readonly=True)
        with c.cursor() as cur:
            cur.execute("SELECT id, COALESCE(email,''), username, COALESCE(full_name,''), role, is_active, COALESCE(phone,'') FROM app_users")
            rows = cur.fetchall()
    finally:
        c.close()
    return {
        r[0]: {
            "id": r[0],
            "email": norm_email(r[1]),
            "username": r[2],
            "name": r[3] or r[2],
            "role": r[4] or "user",
            "active": bool(r[5]),
            "phone": str(r[6]).strip(),
        }
        for r in rows
    }


def platform_users(force=False):
    """{id: {id, email, username, name, role, active, phone}} — never raises (returns the last good copy on failure)."""
    with _PLAT_LOCK:
        if not force and time.monotonic() - _PLAT["t"] < 60 and _PLAT["users"]:
            return _PLAT["users"]
        try:
            _PLAT["users"] = fetch_platform_users_direct()
            _PLAT["t"] = time.monotonic()
        except Exception as exc:
            try:
                mirrored = _read_mirror_users()
                if mirrored is not None:
                    _PLAT["users"] = mirrored
                    _PLAT["t"] = time.monotonic()
                    return _PLAT["users"]
            except Exception:
                pass
            print(f"[alert_config] platform user lookup failed (keeping previous list): {exc}", flush=True)
            _PLAT["t"] = time.monotonic() - 45          # retry in ~15 s
        return _PLAT["users"]


# ── pure helpers ─────────────────────────────────────────────────────────────────────────────────────────────────────
_RULE_ALIASES = {"SQUAWK-EMERGENCY": "RULE-001", "EMERGENCY-SQUAWK": "RULE-001", "UNAUTHORIZED-BOUNDARY-CROSSING": "RULE-005",
                 "VIP-LIVE-RULE": "VIP"}


def rule_code_of(rule_triggered, anomaly_type=None, params=None):
    """The rule an alert row belongs to, whatever spelling the writer used (rule_mil-003, rule_custom_001, SQUAWK-EMERGENCY ...)."""
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except Exception:
            params = {}
    params = params if isinstance(params, dict) else {}
    code = str(params.get("rule_code") or "").strip().upper()
    if code:
        return _RULE_ALIASES.get(code, code)
    rt = str(rule_triggered or "").strip()
    if rt.lower().startswith("rule_"):
        rt = rt[5:]
    u = rt.upper().replace("_", "-")
    if u:
        return _RULE_ALIASES.get(u, u)
    at = str(anomaly_type or "").lower()
    if "squawk" in at:
        return "RULE-001"
    return at.upper().replace("_", "-") or "UNKNOWN"


def audience_of(params):
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except Exception:
            params = {}
    params = params if isinstance(params, dict) else {}
    aud = "private" if params.get("audience") == "private" else "shared"
    return aud, norm_email(params.get("owner"))


def is_pseudo(rule_code):
    return str(rule_code or "").upper().startswith(PSEUDO_PREFIXES)


def resolve_recipients(rule_code, audience, owner_email, users, disabled, chans, extras, default_email_on=False):
    """Who gets this alert.

    users:    {id: {email, phone, active}}
    disabled: {(user_id, rule_code)} the user has switched off (effective values only)
    chans:    {user_id: {"email": bool|None, "sms": bool|None}}
    extras:   {user_id: [approved extra e-mails]} (sent whatever the account-address switch says; the per-rule switches still apply)
    returns   {"emails": {address: user_id}, "sms": {phone: user_id}}
    """
    out = {"emails": {}, "sms": {}}
    code = str(rule_code or "").upper()
    for uid, u in users.items():
        if not u.get("active", True):
            continue
        if audience == "private":
            if not owner_email or norm_email(u.get("email")) != norm_email(owner_email):
                continue                                   # private: owner only (admins read it in the app)
        elif not is_pseudo(code) and (uid, code) in disabled:
            continue
        ch = chans.get(uid) or {}
        email_on = ch.get("email") if ch.get("email") is not None else default_email_on
        sms_on = bool(ch.get("sms")) if ch.get("sms") is not None else False
        if email_on and valid_email(u.get("email")):
            out["emails"].setdefault(norm_email(u["email"]), uid)
        for x in extras.get(uid, []):        # approved extra addresses are the user's own choice: they do not depend on the account-address switch
            out["emails"].setdefault(norm_email(x), uid)
        if sms_on and u.get("phone"):
            out["sms"].setdefault(u["phone"], uid)
    return out


# ── per-user rule choices (rule_overrides.py): which stream a user wants and which channels, per rule ─────────────────
def load_rule_prefs(cur):
    """({(user_id, RULE-CODE): {"mode", "channels"}}, {(owner e-mail, hex, RULE-CODE)} of recent personal-version alerts). Plain cursor."""
    cur.execute(f"SELECT owner_user_id, rule_code, mode, channels FROM {SCHEMA}.user_rule_overrides")
    prefs = {}
    for uid, code, mode, channels in cur.fetchall():
        if isinstance(channels, str):
            channels = json.loads(channels)
        prefs[(uid, str(code).upper())] = {"mode": mode, "channels": channels or {}}
    cur.execute(f"""SELECT LOWER(hex), UPPER(rule_parameters->>'rule_code'), LOWER(rule_parameters->>'owner') FROM {SCHEMA}.flight_anomalies
                     WHERE rule_parameters->>'variant' = 'true' AND detected_at > NOW() - INTERVAL '3 hours'""")
    return prefs, {(o, h, c) for h, c, o in cur.fetchall()}


def apply_rule_prefs(rcpt, code, audience, hex_, prefs, siblings, users):
    """Adjust the recipients of one alert to each user's own choices for this rule.

    - a shared (original) alert is not sent to a user who chose "my version" only, nor, when they chose "both", to a user whose own
      version raised the same alert for this aircraft (they get the one marked "your version")
    - per-rule channel switches: false removes that channel for the user, true adds their account e-mail / phone even when the
      account-wide switch is off, null follows the default
    """
    code = str(code or "").upper()
    hx = str(hex_ or "").lower()
    emails, sms = dict(rcpt["emails"]), dict(rcpt["sms"])
    for uid, u in users.items():
        pref = prefs.get((uid, code))
        if not pref:
            continue
        if audience != "private":
            if pref["mode"] == "edited" or (pref["mode"] == "both" and (norm_email(u.get("email")), hx, code) in siblings):
                emails = {a: i for a, i in emails.items() if i != uid}
                sms = {a: i for a, i in sms.items() if i != uid}
                continue
        ch = pref["channels"] or {}
        if ch.get("email") is False:
            emails = {a: i for a, i in emails.items() if i != uid}
        elif ch.get("email") is True and valid_email(u.get("email")) and u.get("active", True):
            emails.setdefault(norm_email(u["email"]), uid)
        if ch.get("sms") is False:
            sms = {a: i for a, i in sms.items() if i != uid}
        elif ch.get("sms") is True and u.get("phone") and u.get("active", True):
            sms.setdefault(u["phone"], uid)
    return {"emails": emails, "sms": sms}


# ── database helpers ─────────────────────────────────────────────────────────────────────────────────────────────────
def _audit(cur, actor, user_id, action, detail):
    cur.execute(f"INSERT INTO {SCHEMA}.alert_config_audit (actor_id, actor_email, user_id, action, detail) VALUES (%s, %s, %s, %s, %s)",
                (actor.get("id"), actor.get("email"), user_id, action, json.dumps(detail, default=str)))


def is_admin(user):
    return bool(user) and user.get("role") == "admin"


def catalog(cur, viewer, target_user_id=None, viewer_is_admin=None):
    """Rules the viewer may see: every core rule, shared custom rules, their own private custom rules (admins: all)."""
    adm = is_admin(viewer) if viewer_is_admin is None else viewer_is_admin
    me = norm_email(viewer.get("email"))
    cur.execute(f"""SELECT rule_code, name, category, severity_level, enabled, send_email, description
                    FROM {SCHEMA}.rules_config WHERE rule_code NOT LIKE 'CUSTOM-%%' ORDER BY category, rule_code""")
    rules = [{"rule_code": r[0], "name": r[1], "category": r[2], "severity": r[3], "globally_enabled": bool(r[4]), "send_email": bool(r[5]),
              "description": r[6] or "", "kind": "core", "set_by_admin": True, "owner": None} for r in cur.fetchall()]
    cur.execute(f"""SELECT rule_code, name, category, severity_level, enabled, send_email, description, owner_email, audience, created_by
                    FROM {SCHEMA}.custom_user_rules ORDER BY created_at""")
    for r in cur.fetchall():
        audience, owner = r[8] or "shared", norm_email(r[7])
        if audience == "private" and not adm and owner != me:
            continue
        kind = "admin_custom" if audience == "shared" else ("my_custom" if owner == me else "user_custom")
        rules.append({"rule_code": r[0], "name": r[1], "category": r[2] or "Custom rule", "severity": r[3], "globally_enabled": bool(r[4]),
                      "send_email": bool(r[5]), "description": r[6] or "", "kind": kind, "set_by_admin": audience == "shared",
                      "owner": owner or r[9]})
    return rules


def _subs(cur, user_id):
    cur.execute(f"SELECT rule_code, enabled, pending_enabled, set_by FROM {SCHEMA}.alert_subscriptions WHERE user_id = %s", (user_id,))
    return {r[0]: {"enabled": bool(r[1]), "pending": r[2], "set_by": r[3]} for r in cur.fetchall()}


def _chan(cur, user_id):
    cur.execute(f"SELECT email_enabled, sms_enabled, pending_email, pending_sms FROM {SCHEMA}.alert_channel_prefs WHERE user_id = %s", (user_id,))
    r = cur.fetchone()
    return {"email_enabled": r[0] if r else None, "sms_enabled": r[1] if r else None, "pending_email": r[2] if r else None,
            "pending_sms": r[3] if r else None}


def _extras(cur, user_id):
    cur.execute(f"SELECT id, email, status, created_at, verified_at, decided_by FROM {SCHEMA}.alert_extra_emails "
                f"WHERE user_id = %s AND status <> 'removed' ORDER BY id", (user_id,))
    return [{"id": r[0], "email": r[1], "status": r[2], "created_at": r[3].isoformat() if r[3] else None,
             "verified_at": r[4].isoformat() if r[4] else None, "decided_by": r[5]} for r in cur.fetchall()]


def user_state(cur, viewer, target):
    """Full alert configuration of `target` (a platform user dict) as seen by `viewer`."""
    subs = _subs(cur, target["id"])
    rules = []
    for r in catalog(cur, viewer):
        # another user's private custom rules are not part of this user's subscription list
        if r["kind"] == "user_custom" and norm_email(r["owner"]) != norm_email(target.get("email")):
            continue
        if r["kind"] == "my_custom" and norm_email(r["owner"]) != norm_email(target.get("email")):
            continue
        s = subs.get(r["rule_code"])
        r = dict(r)
        r["enabled"] = s["enabled"] if s else True
        r["pending_enabled"] = s["pending"] if s else None
        r["set_by"] = (s["set_by"] if s else "default")
        rules.append(r)
    ch = _chan(cur, target["id"])
    dflt = email_default_on()
    channels = {"email_enabled": ch["email_enabled"] if ch["email_enabled"] is not None else dflt,
                "sms_enabled": bool(ch["sms_enabled"]), "pending_email": ch["pending_email"], "pending_sms": ch["pending_sms"],
                "email_address": target.get("email") or "", "phone": target.get("phone") or ""}
    return {"user": {"id": target["id"], "email": target.get("email"), "name": target.get("name"), "role": target.get("role")},
            "rules": rules, "channels": channels, "extra_emails": _extras(cur, target["id"])}


def apply_changes(cur, actor, target_id, changes=None, channels=None, immediate=False):
    """changes: [{rule_code, enabled}], channels: {email, sms}. immediate=True (admin) writes the effective value; otherwise a pending request.
    Returns {"changed": n, "pending": n}."""
    changes = changes or []
    valid = {r["rule_code"]: r for r in catalog(cur, actor, viewer_is_admin=immediate or is_admin(actor))}
    current = _subs(cur, target_id)
    set_by = "admin" if is_admin(actor) else "user"
    done = pending = 0
    log = []
    for ch in changes:
        code, want = str(ch.get("rule_code") or "").upper(), ch.get("enabled")
        if code not in valid or not isinstance(want, bool):
            raise ValueError(f"Unknown rule or value: {code}")
        cur_row = current.get(code)
        eff = cur_row["enabled"] if cur_row else True
        if immediate:
            cur.execute(f"""INSERT INTO {SCHEMA}.alert_subscriptions (user_id, rule_code, enabled, pending_enabled, set_by, decided_by, decided_at, updated_at)
                            VALUES (%s, %s, %s, NULL, %s, %s, NOW(), NOW())
                            ON CONFLICT (user_id, rule_code) DO UPDATE SET enabled = EXCLUDED.enabled, pending_enabled = NULL,
                              set_by = EXCLUDED.set_by, decided_by = EXCLUDED.decided_by, decided_at = NOW(), updated_at = NOW()""",
                        (target_id, code, want, set_by, actor.get("email")))
            done += 1
        elif want == eff:
            if cur_row and cur_row["pending"] is not None:
                cur.execute(f"UPDATE {SCHEMA}.alert_subscriptions SET pending_enabled = NULL, updated_at = NOW() WHERE user_id = %s AND rule_code = %s",
                            (target_id, code))
        else:
            cur.execute(f"""INSERT INTO {SCHEMA}.alert_subscriptions (user_id, rule_code, enabled, pending_enabled, set_by, requested_at, updated_at)
                            VALUES (%s, %s, TRUE, %s, 'default', NOW(), NOW())
                            ON CONFLICT (user_id, rule_code) DO UPDATE SET pending_enabled = EXCLUDED.pending_enabled, requested_at = NOW(), updated_at = NOW()""",
                        (target_id, code, want))
            pending += 1
        log.append({"rule": code, "to": want})
    if channels:
        cr = _chan(cur, target_id)
        for key, col, pcol in (("email", "email_enabled", "pending_email"), ("sms", "sms_enabled", "pending_sms")):
            if key not in channels or not isinstance(channels[key], bool):
                continue
            want = channels[key]
            eff = cr[col] if cr[col] is not None else (email_default_on() if key == "email" else False)
            if immediate:
                cur.execute(f"""INSERT INTO {SCHEMA}.alert_channel_prefs (user_id, {col}, decided_by, decided_at) VALUES (%s, %s, %s, NOW())
                                ON CONFLICT (user_id) DO UPDATE SET {col} = EXCLUDED.{col}, {pcol} = NULL, decided_by = EXCLUDED.decided_by, decided_at = NOW(), updated_at = NOW()""",
                            (target_id, want, actor.get("email")))
                done += 1
            elif want != eff:
                cur.execute(f"""INSERT INTO {SCHEMA}.alert_channel_prefs (user_id, {pcol}, requested_at) VALUES (%s, %s, NOW())
                                ON CONFLICT (user_id) DO UPDATE SET {pcol} = EXCLUDED.{pcol}, requested_at = NOW(), updated_at = NOW()""", (target_id, want))
                pending += 1
            else:
                cur.execute(f"UPDATE {SCHEMA}.alert_channel_prefs SET {pcol} = NULL, updated_at = NOW() WHERE user_id = %s", (target_id,))
            log.append({"channel": key, "to": want})
    _audit(cur, actor, target_id, "set" if immediate else "request", {"changes": log})
    return {"changed": done, "pending": pending}


def decide(cur, admin, user_id, approve, rule_codes=None, channels=False):
    """Approve or reject a user's pending subscription changes (all, or the listed rules) and, if channels, their channel request."""
    n = 0
    sel = "AND rule_code = ANY(%s)" if rule_codes else ""
    args = [user_id] + ([list(rule_codes)] if rule_codes else [])
    if approve:
        cur.execute(f"""UPDATE {SCHEMA}.alert_subscriptions SET enabled = pending_enabled, pending_enabled = NULL, set_by = 'user',
                        decided_by = %s, decided_at = NOW(), updated_at = NOW() WHERE user_id = %s AND pending_enabled IS NOT NULL {sel}""",
                    [admin.get("email")] + args)
    else:
        cur.execute(f"""UPDATE {SCHEMA}.alert_subscriptions SET pending_enabled = NULL, decided_by = %s, decided_at = NOW(), updated_at = NOW()
                        WHERE user_id = %s AND pending_enabled IS NOT NULL {sel}""", [admin.get("email")] + args)
    n += cur.rowcount
    if channels:
        for col, pcol in (("email_enabled", "pending_email"), ("sms_enabled", "pending_sms")):
            if approve:
                cur.execute(f"UPDATE {SCHEMA}.alert_channel_prefs SET {col} = {pcol}, {pcol} = NULL, decided_by = %s, decided_at = NOW(), updated_at = NOW() "
                            f"WHERE user_id = %s AND {pcol} IS NOT NULL", (admin.get("email"), user_id))
            else:
                cur.execute(f"UPDATE {SCHEMA}.alert_channel_prefs SET {pcol} = NULL, decided_by = %s, decided_at = NOW(), updated_at = NOW() "
                            f"WHERE user_id = %s AND {pcol} IS NOT NULL", (admin.get("email"), user_id))
            n += cur.rowcount
    _audit(cur, admin, user_id, "approve" if approve else "reject", {"rules": rule_codes or "all", "channels": channels, "count": n})
    return n


def pending_queue(cur, plat=None):
    """Everything waiting for an admin, grouped by user."""
    plat = plat if plat is not None else platform_users()
    out = {}

    def slot(uid):
        u = plat.get(uid) or {}
        return out.setdefault(uid, {"user_id": uid, "name": u.get("name") or f"user {uid}", "email": u.get("email") or "",
                                    "subscriptions": [], "channels": None, "emails": []})
    names = {r["rule_code"]: r["name"] for r in catalog(cur, {"role": "admin"}, viewer_is_admin=True)}
    cur.execute(f"SELECT user_id, rule_code, enabled, pending_enabled, requested_at FROM {SCHEMA}.alert_subscriptions WHERE pending_enabled IS NOT NULL ORDER BY requested_at")
    for uid, code, en, pen, at in cur.fetchall():
        slot(uid)["subscriptions"].append({"rule_code": code, "name": names.get(code, code), "from": bool(en), "to": bool(pen),
                                           "requested_at": at.isoformat() if at else None})
    cur.execute(f"SELECT user_id, pending_email, pending_sms FROM {SCHEMA}.alert_channel_prefs WHERE pending_email IS NOT NULL OR pending_sms IS NOT NULL")
    for uid, pe, ps in cur.fetchall():
        slot(uid)["channels"] = {"email": pe, "sms": ps}
    cur.execute(f"SELECT id, user_id, email, created_at, status FROM {SCHEMA}.alert_extra_emails WHERE status IN ('pending_approval', 'pending_verify') ORDER BY id")
    for i, uid, em, at, st in cur.fetchall():
        slot(uid)["emails"].append({"id": i, "email": em, "requested_at": at.isoformat() if at else None, "verified": st == "pending_approval"})
    return sorted(out.values(), key=lambda x: x["name"].lower())


def users_overview(cur, plat=None):
    """One line per platform user for the admin view."""
    plat = plat if plat is not None else platform_users()
    cur.execute(f"SELECT user_id, count(*) FILTER (WHERE NOT enabled), count(*) FILTER (WHERE pending_enabled IS NOT NULL) FROM {SCHEMA}.alert_subscriptions GROUP BY 1")
    subs = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
    cur.execute(f"SELECT user_id, count(*) FILTER (WHERE status = 'approved'), count(*) FILTER (WHERE status = 'pending_approval') FROM {SCHEMA}.alert_extra_emails GROUP BY 1")
    ex = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
    cur.execute(f"SELECT lower(owner_email), count(*) FROM {SCHEMA}.custom_user_rules WHERE audience = 'private' GROUP BY 1")
    cust = {r[0]: r[1] for r in cur.fetchall()}
    cur.execute(f"SELECT user_id, email_enabled, sms_enabled FROM {SCHEMA}.alert_channel_prefs")
    ch = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
    rows = []
    for uid, u in sorted(plat.items(), key=lambda kv: (kv[1].get("name") or "").lower()):
        d, p = subs.get(uid, (0, 0))
        e = ch.get(uid, (None, None))
        rows.append({"user_id": uid, "name": u.get("name"), "email": u.get("email"), "role": u.get("role"), "active": u.get("active"),
                     "rules_off": d, "pending_changes": p, "extra_emails": ex.get(uid, (0, 0))[0], "pending_emails": ex.get(uid, (0, 0))[1],
                     "private_rules": cust.get(u.get("email"), 0),
                     "email_enabled": e[0] if e[0] is not None else email_default_on(), "sms_enabled": bool(e[1])})
    return rows


# ── extra e-mail addresses ───────────────────────────────────────────────────────────────────────────────────────────
def add_extra_email(cur, user, email):
    """Returns (row_id, plain token). The caller mails the token link to the address."""
    email = str(email or "").strip()
    if not valid_email(email):
        raise ValueError("That does not look like a valid e-mail address.")
    if norm_email(email) == norm_email(user.get("email")):
        raise ValueError("That is already your account address.")
    cur.execute(f"SELECT count(*) FROM {SCHEMA}.alert_extra_emails WHERE user_id = %s AND status NOT IN ('removed', 'rejected')", (user["id"],))
    if cur.fetchone()[0] >= MAX_EXTRA_EMAILS:
        raise ValueError(f"You can add up to {MAX_EXTRA_EMAILS} extra addresses.")
    token = secrets.token_urlsafe(32)
    try:
        cur.execute(f"""INSERT INTO {SCHEMA}.alert_extra_emails (user_id, email, status, verify_token_hash, verify_expires)
                        VALUES (%s, %s, 'pending_verify', %s, NOW() + make_interval(hours => %s)) RETURNING id""",
                    (user["id"], email, hashlib.sha256(token.encode()).hexdigest(), VERIFY_HOURS))
    except psycopg2.errors.UniqueViolation:
        raise ValueError("That address is already on your list.")
    rid = cur.fetchone()[0]
    _audit(cur, user, user["id"], "extra_email_added", {"email": email})
    return rid, token


def verify_extra_email(cur, token):
    """Link click. Returns (ok, message)."""
    h = hashlib.sha256(str(token or "").encode()).hexdigest()
    cur.execute(f"""UPDATE {SCHEMA}.alert_extra_emails SET status = 'pending_approval', verified_at = NOW(), verify_token_hash = NULL
                    WHERE verify_token_hash = %s AND status = 'pending_verify' AND verify_expires > NOW() RETURNING user_id, email""", (h,))
    r = cur.fetchone()
    if not r:
        return False, "This confirmation link is invalid or has expired."
    _audit(cur, {"id": None, "email": r[1]}, r[0], "extra_email_verified", {"email": r[1]})
    return True, r[1]


def decide_email(cur, admin, email_id, approve, override=False):
    """Approve/reject an extra address. override=True lets an admin approve one whose owner has not confirmed the link (recorded in the audit)."""
    cur.execute(f"SELECT status FROM {SCHEMA}.alert_extra_emails WHERE id = %s", (email_id,))
    row = cur.fetchone()
    unconfirmed = bool(row) and row[0] == "pending_verify"
    if unconfirmed and not override:
        raise ValueError("The address owner has not confirmed the link yet. Use the admin override to approve it anyway.")
    cur.execute(f"""UPDATE {SCHEMA}.alert_extra_emails SET status = %s, decided_by = %s, decided_at = NOW(),
                    verified_at = COALESCE(verified_at, CASE WHEN %s THEN NOW() END), verify_token_hash = NULL
                    WHERE id = %s AND status IN ('pending_approval', 'pending_verify') RETURNING user_id, email""",
                ("approved" if approve else "rejected", admin.get("email"), bool(unconfirmed and approve), email_id))
    r = cur.fetchone()
    if not r:
        raise ValueError("Nothing to decide: the address is not waiting for approval.")
    action = ("extra_email_approved_without_owner_confirmation" if unconfirmed and approve else
              "extra_email_approved" if approve else "extra_email_rejected")
    _audit(cur, admin, r[0], action, {"email": r[1]})
    return r[0]


def remove_extra_email(cur, actor, email_id):
    cur.execute(f"SELECT user_id, email FROM {SCHEMA}.alert_extra_emails WHERE id = %s AND status <> 'removed'", (email_id,))
    r = cur.fetchone()
    if not r or not (is_admin(actor) or r[0] == actor.get("id")):
        raise ValueError("Address not found.")
    cur.execute(f"UPDATE {SCHEMA}.alert_extra_emails SET status = 'removed', decided_by = %s, decided_at = NOW() WHERE id = %s", (actor.get("email"), email_id))
    _audit(cur, actor, r[0], "extra_email_removed", {"email": r[1]})


def load_delivery_state(cur):
    """What the delivery loop needs, in three small queries: disabled pairs, channel switches, approved extra addresses."""
    cur.execute(f"SELECT user_id, rule_code FROM {SCHEMA}.alert_subscriptions WHERE NOT enabled")
    disabled = {(r[0], r[1].upper()) for r in cur.fetchall()}
    cur.execute(f"SELECT user_id, email_enabled, sms_enabled FROM {SCHEMA}.alert_channel_prefs")
    chans = {r[0]: {"email": r[1], "sms": r[2]} for r in cur.fetchall()}
    cur.execute(f"SELECT user_id, email FROM {SCHEMA}.alert_extra_emails WHERE status = 'approved'")
    extras = {}
    for uid, em in cur.fetchall():
        extras.setdefault(uid, []).append(em)
    return disabled, chans, extras


def audit_log(cur, user_id=None, limit=200):
    if user_id:
        cur.execute(f"SELECT at, actor_email, user_id, action, detail FROM {SCHEMA}.alert_config_audit WHERE user_id = %s ORDER BY at DESC LIMIT %s", (user_id, limit))
    else:
        cur.execute(f"SELECT at, actor_email, user_id, action, detail FROM {SCHEMA}.alert_config_audit ORDER BY at DESC LIMIT %s", (limit,))
    return [{"at": r[0].isoformat(), "actor": r[1], "user_id": r[2], "action": r[3], "detail": r[4]} for r in cur.fetchall()]


def delivery_report(cur, plat=None, hours=24, limit=200):
    """For admins: who is configured to receive alerts right now, and what was actually sent recently."""
    plat = plat if plat is not None else platform_users()
    disabled, chans, extras = load_delivery_state(cur)
    cur.execute(f"SELECT user_id, count(*) FILTER (WHERE NOT enabled) FROM {SCHEMA}.alert_subscriptions GROUP BY 1")
    off = {r[0]: r[1] for r in cur.fetchall()}
    dflt = email_default_on()
    recipients = []
    for uid, u in sorted(plat.items(), key=lambda kv: (kv[1].get("name") or "").lower()):
        ch = chans.get(uid) or {}
        email_on = ch.get("email") if ch.get("email") is not None else dflt
        ex = extras.get(uid, [])
        if not (u.get("active") and ((email_on and valid_email(u.get("email"))) or ex or (ch.get("sms") and u.get("phone")))):
            continue
        recipients.append({"user_id": uid, "name": u.get("name"), "account_email": u.get("email") if email_on else None, "extra_emails": ex,
                           "sms": u.get("phone") if ch.get("sms") else None, "rules_off": off.get(uid, 0)})
    cur.execute(f"""SELECT sent_at, channel, recipient_address, status, subject, anomaly_id, platform_user_id
                    FROM {SCHEMA}.sent_alerts_log WHERE sent_at > NOW() - make_interval(hours => %s) ORDER BY id DESC LIMIT %s""", (hours, limit))
    sent = [{"at": r[0].isoformat(), "channel": r[1], "to": r[2], "status": r[3], "subject": r[4], "anomaly_id": r[5],
             "source": "new delivery" if (r[6] is not None or r[5] is not None) else "old system (fallback recipients)"} for r in cur.fetchall()]
    return {"recipients": recipients, "sent": sent, "hours": hours}
