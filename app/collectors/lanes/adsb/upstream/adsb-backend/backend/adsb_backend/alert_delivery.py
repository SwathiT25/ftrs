"""Alert delivery (v2): one place decides who is told about each stored alert.

Runs inside the ingestor (the one always-on process) when ADSB_ALERT_DELIVERY_V2=true. It walks new rows of
`flight_anomalies`, works out the rule and the audience of each, asks `alert_config.resolve_recipients` who should get it
(per-user rule switches, channel switches, approved extra addresses; private alerts to their owner only) and sends one
e-mail per address per cycle that lists every alert in it. Nothing else sends alert e-mail while v2 is on: the API's
notifier loop and the ingestor's direct e-mail paths step aside (see `enabled()`).
"""
import html
import json
import os
import smtplib
import ssl
import time
from datetime import datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

import psycopg2.extras

try:
    from . import alert_config as ac
    from . import alert_explain
except ImportError:
    import alert_config as ac
    import alert_explain

SCHEMA = "flight_tracking_adsb"
CYCLE_SECONDS = 10
MAX_ROWS_PER_CYCLE = 100
MAX_MAILS_PER_CYCLE = 200
MAX_ALERTS_PER_MAIL = 15
MAX_MAILS_PER_HOUR = int(os.environ.get("ADSB_ALERT_MAX_MAILS_PER_HOUR", "20"))   # per address; Gmail-style senders are capped daily
_sent_hours = {}          # address -> (hour, mails sent this hour)
_suppressed = {}          # address -> alerts not mailed because of the hourly limit (mentioned in the next mail)
BACKLOG_MINUTES = 10          # on start, anything older than this is considered already handled (no blast after downtime)


def enabled():
    return os.environ.get("ADSB_ALERT_DELIVERY_V2", "false").strip().lower() in ("1", "true", "yes")


# ── SMTP ─────────────────────────────────────────────────────────────────────────────────────────────────────────────
def smtp_settings_from_env():
    """Read SMTP settings strictly from environment variables (no hardcoded host/port defaults)."""
    mailer = (os.environ.get("MAIL_MAILER") or "").strip().lower()
    host = (
        os.environ.get("MAIL_HOST")
        or os.environ.get("ALERT_SMTP_HOST")
        or os.environ.get("SMTP_HOST")
        or ""
    ).strip()
    raw_port = (
        os.environ.get("MAIL_PORT")
        or os.environ.get("ALERT_SMTP_PORT")
        or os.environ.get("SMTP_PORT")
        or ""
    ).strip()
    try:
        port = int(raw_port) if raw_port else 0
    except ValueError:
        port = 0
    user = (
        os.environ.get("MAIL_USERNAME")
        or os.environ.get("SENDER_EMAIL")
        or os.environ.get("ALERT_SMTP_USER")
        or os.environ.get("SMTP_USER")
        or ""
    ).strip()
    pw = (
        os.environ.get("MAIL_PASSWORD")
        or os.environ.get("APP_PASSWORD")
        or os.environ.get("ALERT_SMTP_PASSWORD")
        or os.environ.get("SMTP_PASSWORD")
        or os.environ.get("SMTP_PASS")
        or ""
    )
    encryption = (os.environ.get("MAIL_ENCRYPTION") or "").strip().upper()
    return {
        "mailer": mailer,
        "host": host,
        "port": port,
        "user": user,
        "password": pw,
        "encryption": encryption,
    }


def smtp_settings(cur=None):
    """Same sources, same order as the API's mailer: alert_settings row (admin-set) over environment."""
    cfg = smtp_settings_from_env()
    if cur is not None:
        try:
            cur.execute(f"SELECT smtp_server, smtp_port, smtp_user, smtp_password FROM {SCHEMA}.alert_settings WHERE id = 1")
            r = cur.fetchone()
            if r:
                if r[0]:
                    cfg["host"] = str(r[0]).strip()
                if r[1] and (r[0] or r[2] or not cfg["port"]):
                    cfg["port"] = int(r[1])
                if r[2]:
                    cfg["user"] = str(r[2]).strip()
                if r[3] and r[3] != "●●●●●●●●":
                    cfg["password"] = r[3]
        except Exception:
            cur.connection.rollback()
    return cfg


def send_mail(cfg, to, subject, html_body, plain_body=None, *, recipients=None):
    """Returns 'sent' | 'failed' | 'skipped'."""
    mailer = (cfg.get("mailer") or "").strip().lower()
    if mailer and mailer != "smtp":
        return "skipped"
    if not cfg.get("host") or not cfg.get("port") or not cfg.get("user") or not cfg.get("password"):
        return "skipped"
    targets = list(recipients) if recipients is not None else [to]
    if not targets:
        return "skipped"
    encryption = (cfg.get("encryption") or "").strip().upper()
    msg = MIMEMultipart("alternative")
    sender_addr = cfg["user"]
    msg["From"] = f"Fortress Alert <{sender_addr}>" if ("fortress" in sender_addr.lower() or "@" in sender_addr) else sender_addr
    msg["To"] = cfg["user"] if recipients is not None else to
    msg["Subject"] = subject
    if plain_body:
        msg.attach(MIMEText(plain_body, "plain"))
    msg.attach(MIMEText(html_body, "html"))
    try:
        if encryption == "SSL" or (not encryption and int(cfg["port"]) == 465):
            with smtplib.SMTP_SSL(cfg["host"], int(cfg["port"]), context=ssl.create_default_context(), timeout=30) as s:
                s.login(cfg["user"], cfg["password"])
                s.sendmail(cfg["user"], targets, msg.as_string())
        else:
            with smtplib.SMTP(cfg["host"], int(cfg["port"]), timeout=30) as s:
                s.ehlo()
                if encryption in ("TLS", "STARTTLS", ""):
                    s.starttls(context=ssl.create_default_context())
                    s.ehlo()
                s.login(cfg["user"], cfg["password"])
                s.sendmail(cfg["user"], targets, msg.as_string())
        return "sent"
    except Exception as exc:
        print(f"[alert_delivery] mail to {targets} failed: {exc}", flush=True)
        return "failed"


# ── content ──────────────────────────────────────────────────────────────────────────────────────────────────────────
def _alert_code(anomaly_type):
    t = str(anomaly_type or "").lower()
    for key, code in (("vip", 6), ("spatial", 7), ("pol", 7), ("corridor", 7), ("squawk", 3), ("emergency", 3), ("boundary", 5), ("restricted", 5),
                      ("attack", 2), ("interception", 2), ("parallel", 2), ("lost", 4), ("communication", 4), ("signal", 4)):
        if key in t:
            return code
    return 1


def hourly_allowance(addr, now=None):
    """True if another mail may go to this address this hour (and counts it)."""
    hour = int((now or time.time()) // 3600)
    h, n = _sent_hours.get(addr, (hour, 0))
    if h != hour:
        h, n = hour, 0
    if n >= MAX_MAILS_PER_HOUR:
        return False
    _sent_hours[addr] = (h, n + 1)
    return True


IST = timezone(timedelta(hours=5, minutes=30))
BLUE, BLUE_DARK, BLUE_SOFT, LINE = "#1d4ed8", "#0f2a5c", "#eff6ff", "#dbe5f5"
SEV_STYLE = {"critical": ("#1e3a8a", "#ffffff"), "high": ("#2563eb", "#ffffff"), "medium": ("#dbeafe", "#1e40af"), "low": ("#e0f2fe", "#075985")}


def _fmt_time(ts):
    try:
        return ts.astimezone(timezone.utc).strftime("%d/%m/%Y %H:%M UTC")
    except Exception:
        return str(ts)


def _fmt_both(ts):
    try:
        return (ts.astimezone(timezone.utc).strftime("%d/%m/%Y %H:%M:%S UTC"), ts.astimezone(IST).strftime("%d/%m/%Y %H:%M:%S IST"))
    except Exception:
        return (str(ts), "")


def _num(v, unit="", digits=0):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f"{f:,.{digits}f}{unit}"


def _aircraft_facts(a):
    """[(section, [(label, value)])] — only the fields we actually have."""
    ident = [("Callsign", a.get("callsign")), ("Registration", a.get("registration")), ("ICAO hex", (a.get("hex") or "").upper()),
             ("Aircraft type", " ".join(x for x in (a.get("manufacturer"), a.get("aircraft_type")) if x)), ("Registered in", a.get("reg_country")),
             ("Data source", a.get("source"))]
    pos = None
    if isinstance(a.get("lat"), (int, float)) and isinstance(a.get("lon"), (int, float)):
        pos = f"{abs(a['lat']):.4f}\u00b0{'N' if a['lat'] >= 0 else 'S'}, {abs(a['lon']):.4f}\u00b0{'E' if a['lon'] >= 0 else 'W'}"
    motion = [("Position", pos), ("Altitude", _num(a.get("altitude_ft"), " ft")), ("Ground speed", _num(a.get("ground_speed"), " kts")),
              ("Heading", _num(a.get("heading"), "\u00b0")), ("Vertical rate", _num(a.get("vertical_rate"), " ft/min"))]
    utc, ist = _fmt_both(a["at"])
    when = [("Detected (UTC)", utc), ("Detected (IST)", ist)]
    kind = [("Alert code and type", f"{a['code']} \u00b7 {str(a.get('anomaly_type') or '').replace('_', ' ')}"), ("Severity", str(a.get("severity") or "").upper())]
    return [("Aircraft", ident), ("Position and motion", motion), ("When", when), ("Alert", kind)]


def _row(label, value):
    return (f"<tr><td style='padding:5px 12px 5px 0;color:#5b6b8c;font-size:12px;white-space:nowrap;vertical-align:top'>{html.escape(label)}</td>"
            f"<td style='padding:5px 0;color:{BLUE_DARK};font-size:13px;font-weight:600'>{html.escape(str(value))}</td></tr>")


def _alert_card(a):
    bg, fg = SEV_STYLE.get(str(a.get("severity") or "").lower(), SEV_STYLE["medium"])
    ex = a.get("explain") or {}
    sections = []
    for title, rows in _aircraft_facts(a):
        rows = [(k, v) for k, v in rows if v not in (None, "", "None")]
        if rows:
            sections.append(f"<div style='margin-top:12px'><div style='font-size:11px;letter-spacing:.08em;text-transform:uppercase;color:{BLUE};font-weight:700'>"
                            f"{html.escape(title)}</div><table style='border-collapse:collapse;margin-top:2px'>{''.join(_row(k, v) for k, v in rows)}</table></div>")
    why = []
    if ex.get("rule_description"):
        why.append(f"<p style='margin:0 0 6px'><b>The rule.</b> {html.escape(ex['rule_description'])}</p>")
    if ex.get("conditions"):
        why.append(f"<p style='margin:0 0 6px'><b>Its conditions.</b> Alert when {html.escape(ex['conditions'])}.</p>")
    if ex.get("settings"):
        why.append(f"<p style='margin:0 0 6px'><b>Current settings.</b> {html.escape('; '.join(ex['settings']))}.</p>")
    if ex.get("meaning"):
        why.append(f"<p style='margin:0 0 6px'><b>What it means.</b> {html.escape(ex['meaning'])}</p>")
    if ex.get("facts"):
        why.append("<p style='margin:0'><b>What triggered it now.</b></p><ul style='margin:4px 0 0 18px;padding:0'>" +
                   "".join(f"<li>{html.escape(k)}: <b>{html.escape(v)}</b></li>" for k, v in ex["facts"]) + "</ul>")
    return (
        f"<table role='presentation' width='100%' style='border:1px solid {LINE};border-radius:10px;margin:0 0 16px;background:#ffffff'><tr><td style='padding:16px 18px'>"
        f"<div><span style='display:inline-block;padding:2px 10px;border-radius:999px;background:{bg};color:{fg};font-size:11px;font-weight:700;letter-spacing:.06em'>"
        f"{html.escape(str(a.get('severity') or '').upper())}</span> <span style='color:#5b6b8c;font-size:12px;margin-left:6px'>{html.escape(str(a.get('code') or ''))}</span></div>"
        f"<div style='font-size:17px;font-weight:700;color:{BLUE_DARK};margin:8px 0 8px'>{html.escape(a['name'])}</div>"
        f"<div style='background:{BLUE_SOFT};border-left:4px solid {BLUE};padding:10px 12px;border-radius:6px;color:{BLUE_DARK};font-size:14px'>"
        f"{html.escape(a.get('description') or '')}</div>"
        + "".join(sections) +
        f"<div style='margin-top:14px;padding-top:12px;border-top:1px dashed {LINE};color:#334155;font-size:13px;line-height:1.5'>"
        f"<div style='font-size:11px;letter-spacing:.08em;text-transform:uppercase;color:{BLUE};font-weight:700;margin-bottom:6px'>Why this alert fired</div>"
        + "".join(why) + "</div></td></tr></table>")


def build_mail(alerts, suppressed=0):
    """alerts: [{name, code, severity, description, callsign, hex, lat, lon, at, explain, ...}] -> (subject, html, plain)."""
    first = alerts[0]
    who = first.get("callsign") or (first.get("hex") or "").upper()
    subject = (f"ADS-B alert: {first['name']} - {who}" if len(alerts) == 1 else f"ADS-B alerts ({len(alerts)}): {first['name']} and others")
    shown = alerts[:MAX_ALERTS_PER_MAIL]
    extra = max(0, len(alerts) - MAX_ALERTS_PER_MAIL) + suppressed
    base = (os.environ.get("ADSB_PUBLIC_BASE_URL") or "").rstrip("/")
    link = (f"<p style='margin:14px 0 0'><a href='{html.escape(base)}/adsb-data/' style='color:{BLUE};font-weight:600'>Open the live dashboard</a></p>" if base else "")
    now_utc, now_ist = _fmt_both(datetime.now(timezone.utc))
    html_body = (
        "<html><body style='margin:0;background:#f4f7fc;font-family:Segoe UI,Arial,sans-serif'>"
        "<table role='presentation' width='100%' style='background:#f4f7fc'><tr><td align='center' style='padding:22px 12px'>"
        "<table role='presentation' width='100%' style='max-width:660px'>"
        f"<tr><td style='background:{BLUE};border-radius:12px 12px 0 0;padding:18px 22px;color:#ffffff'>"
        "<div style='font-size:12px;letter-spacing:.12em;text-transform:uppercase;opacity:.85'>Fortress ADS-B flight tracking</div>"
        f"<div style='font-size:20px;font-weight:700;margin-top:4px'>{len(alerts) + suppressed} flight alert{'s' if len(alerts) + suppressed != 1 else ''}</div>"
        f"<div style='font-size:12px;opacity:.85;margin-top:2px'>Sent {html.escape(now_utc)} / {html.escape(now_ist)}</div></td></tr>"
        "<tr><td style='background:#f4f7fc;padding:18px 0 0'>" + "".join(_alert_card(a) for a in shown) +
        (f"<p style='color:#334155;font-size:13px'>and {extra} more alert(s) not listed here: see them in the app.</p>" if extra else "") +
        f"<p style='color:#5b6b8c;font-size:12px;line-height:1.5;margin:6px 0 0'>You receive this because of your alert settings in Fortress ADS-B "
        f"(User Preferences &rsaquo; Alert settings), or because this address was added there and approved by an administrator. "
        f"This is an automated message.</p>{link}</td></tr></table></td></tr></table></body></html>")
    lines = []
    for a in shown:
        utc, ist = _fmt_both(a["at"])
        ex = a.get("explain") or {}
        lines.append(f"[{str(a.get('severity') or '').upper()}] {a['name']} ({a['code']})\n  {a.get('description') or ''}\n  Aircraft: "
                     f"{a.get('callsign') or ''} {(a.get('hex') or '').upper()}  Detected: {utc} / {ist}")
        for title, rows in _aircraft_facts(a)[:2]:
            lines.append("  " + "; ".join(f"{k}: {v}" for k, v in rows if v not in (None, "", "None")))
        if ex.get("rule_description"):
            lines.append(f"  Rule: {ex['rule_description']}")
        if ex.get("conditions"):
            lines.append(f"  Conditions: {ex['conditions']}")
        if ex.get("settings"):
            lines.append("  Settings: " + "; ".join(ex["settings"]))
        if ex.get("meaning"):
            lines.append(f"  Meaning: {ex['meaning']}")
        for k, v in ex.get("facts") or []:
            lines.append(f"  {k}: {v}")
    if extra:
        lines.append(f"... and {extra} more in the app.")
    return subject, html_body, subject + "\n\n" + "\n".join(lines)


# ── one cycle ────────────────────────────────────────────────────────────────────────────────────────────────────────
def _rule_flags(cur):
    """code -> (enabled, send_email, name, info) where info carries the description / thresholds / conditions used to explain an alert."""
    cur.execute(f"SELECT rule_code, enabled, send_email, name, description, thresholds, category FROM {SCHEMA}.rules_config")
    flags = {}
    for r in cur.fetchall():
        th = r[5] if isinstance(r[5], dict) else (json.loads(r[5]) if r[5] else {})
        flags[r[0].upper()] = (bool(r[1]), bool(r[2]), r[3], {"description": r[4], "thresholds": th, "category": r[6], "conditions": None, "logic": None})
    try:
        cur.execute(f"SELECT rule_code, enabled, send_email, name, description, conditions, logic_operator FROM {SCHEMA}.custom_user_rules")
        for r in cur.fetchall():
            conds = r[5] if isinstance(r[5], list) else (json.loads(r[5]) if r[5] else [])
            flags[r[0].upper()] = (bool(r[1]), bool(r[2]), r[3], {"description": r[4], "thresholds": None, "category": "Custom rule", "conditions": conds, "logic": r[6]})
    except Exception:
        cur.connection.rollback()
    return flags


def run_cycle(conn, now=None, hex_like=None):
    """Handle new alert rows. Returns {"alerts": n, "mails": n}. Never raises for a bad row. `hex_like` limits the batch (tests only)."""
    stats = {"alerts": 0, "mails": 0}
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(f"""SELECT a.id, a.hex, a.callsign, a.registration, a.anomaly_type, a.severity_level, a.description, a.detected_lat, a.detected_lon,
                               a.detected_at, a.rule_triggered, a.rule_parameters, a.aircraft_type, a.manufacturer, a.reg_country, a.altitude_ft,
                               a.ground_speed, a.heading, a.vertical_rate, a.source_api
                        FROM {SCHEMA}.flight_anomalies a
                        WHERE a.detected_at > NOW() - INTERVAL '2 hours'
                          AND NOT EXISTS (SELECT 1 FROM {SCHEMA}.alert_delivered d WHERE d.anomaly_id = a.id)
                          AND (%s::text IS NULL OR a.hex LIKE %s)
                        ORDER BY a.detected_at LIMIT %s""", (hex_like, hex_like, MAX_ROWS_PER_CYCLE))
        cand = cur.fetchall()
        rows = []
        if cand:                                            # claim first: whoever inserts the id owns the delivery
            claimed = psycopg2.extras.execute_values(
                cur, f"INSERT INTO {SCHEMA}.alert_delivered (anomaly_id) VALUES %s ON CONFLICT DO NOTHING RETURNING anomaly_id",
                [(r["id"],) for r in cand], fetch=True)
            ok = {c["anomaly_id"] for c in claimed}
            rows = [r for r in cand if r["id"] in ok]
        cur.execute(f"DELETE FROM {SCHEMA}.alert_delivered WHERE delivered_at < NOW() - INTERVAL '10 days'")
        conn.commit()
        if not rows:
            return stats
    with conn.cursor() as pc:                              # plain cursor: the helpers read rows by position
        flags = _rule_flags(pc)
        disabled, chans, extras = ac.load_delivery_state(pc)
        cfg = smtp_settings(pc)
    conn.commit()
    users = ac.platform_users()
    if not users:
        print("[alert_delivery] platform users unavailable; this batch is not e-mailed", flush=True)
        return stats
    default_on = ac.email_default_on()
    per_addr, per_sms = {}, {}
    try:
        with conn.cursor() as pc3:
            prefs, siblings = ac.load_rule_prefs(pc3)
        conn.commit()
    except Exception as exc3:                              # a missing table must not stop alerts: no personal choices then
        conn.rollback()
        prefs, siblings = {}, set()
        print(f"[alert_delivery] personal rule choices unavailable ({exc3})", flush=True)
    for row in rows:
        try:
            code = ac.rule_code_of(row["rule_triggered"], row["anomaly_type"], row["rule_parameters"])
            audience, owner = ac.audience_of(row["rule_parameters"])
            en, send_email, name, info = flags.get(code, (True, True, None, {}))
            if not en:
                continue
            # an admin who turned e-mail off for a rule still lets a user who switched it on for themselves have it
            rcpt = ac.resolve_recipients(code, audience, owner, users, disabled, chans, extras, default_on) if send_email else {"emails": {}, "sms": {}}
            params = row["rule_parameters"] if isinstance(row["rule_parameters"], dict) else (json.loads(row["rule_parameters"]) if row["rule_parameters"] else {})
            rcpt = ac.apply_rule_prefs(rcpt, code, audience, row["hex"], prefs, siblings, users)
            if not send_email and not (rcpt["emails"] or rcpt["sms"]):
                continue
            if params.get("variant"):
                name = f"{name or str(row['anomaly_type'] or code).replace('_', ' ').title()} (your version)"
            if code.startswith("ZONE-") and params.get("zone_name"):
                name = name or "Zone alert"
            alert = {"name": name or str(row["anomaly_type"] or code).replace("_", " ").title(), "code": code, "severity": row["severity_level"],
                     "description": row["description"], "callsign": row["callsign"], "registration": row["registration"], "hex": row["hex"],
                     "lat": row["detected_lat"], "lon": row["detected_lon"], "at": row["detected_at"], "anomaly_type": row["anomaly_type"],
                     "aircraft_type": row["aircraft_type"], "manufacturer": row["manufacturer"], "reg_country": row["reg_country"],
                     "altitude_ft": row["altitude_ft"], "ground_speed": row["ground_speed"], "heading": row["heading"],
                     "vertical_rate": row["vertical_rate"], "source": row["source_api"], "id": row["id"],
                     "explain": alert_explain.explain(code, name, (info or {}).get("description"), (info or {}).get("thresholds"),
                                                       (info or {}).get("conditions"), (info or {}).get("logic"), params, row["anomaly_type"])}
            for addr, uid in rcpt["emails"].items():
                per_addr.setdefault(addr, (uid, []))[1].append(alert)
            for phone, uid in rcpt["sms"].items():
                per_sms.setdefault(phone, (uid, []))[1].append(alert)
            stats["alerts"] += 1
        except Exception as exc:
            print(f"[alert_delivery] could not route alert {row.get('id')}: {exc}", flush=True)
    log = []
    for addr, (uid, alerts) in list(per_addr.items())[:MAX_MAILS_PER_CYCLE]:
        if not hourly_allowance(addr):
            _suppressed[addr] = _suppressed.get(addr, 0) + len(alerts)
            print(f"[alert_delivery] hourly mail limit reached for {addr}; {len(alerts)} alert(s) left to the app", flush=True)
            continue
        subject, html_body, plain = build_mail(alerts, _suppressed.pop(addr, 0))
        status = send_mail(cfg, addr, subject, html_body, plain)
        stats["mails"] += status == "sent"
        for a in alerts:
            log.append((uid, _alert_code(a["anomaly_type"]), "email", addr, subject, plain[:4000], status, a["id"]))
        time.sleep(0.2)
    for phone, (uid, alerts) in per_sms.items():
        a = alerts[0]
        text = f"ADS-B ALERT {a['code']}: {a['name']} {a.get('callsign') or (a.get('hex') or '').upper()}" + (f" (+{len(alerts) - 1} more)" if len(alerts) > 1 else "")
        status = "skipped"
        try:
            try:
                from . import notifications
            except ImportError:
                import notifications
            ok = notifications.send_sms_alert(text, phone)
            status = "sent" if ok else "failed"
        except Exception as exc:
            print(f"[alert_delivery] sms to {phone} failed: {exc}", flush=True)
            status = "failed"
        log.append((uid, _alert_code(a["anomaly_type"]), "sms", phone, None, text, status, a["id"]))
    if log:
        with conn.cursor() as cur:
            psycopg2.extras.execute_values(
                cur, f"INSERT INTO {SCHEMA}.sent_alerts_log (user_id, platform_user_id, alert_code, channel, recipient_address, subject, message, status, anomaly_id) VALUES %s",
                [(None, uid, code, ch, rcp, subj, msg, st, aid) for uid, code, ch, rcp, subj, msg, st, aid in log])
        conn.commit()
    if stats["alerts"]:
        print(f"[alert_delivery] {stats['alerts']} alert(s) -> {stats['mails']} mail(s)", flush=True)
    return stats


def start_backlog_guard(conn):
    """First start only (nothing recorded yet): treat alerts up to the last v2 mail, and anything older than 3 hours, as handled, so enabling
    v2 never re-sends old alerts. After that, alerts missed during downtime are still delivered (within the 2-hour window)."""
    with conn.cursor() as cur:
        cur.execute(f"SELECT count(*) FROM {SCHEMA}.alert_delivered")
        if cur.fetchone()[0] == 0:
            cur.execute(f"""INSERT INTO {SCHEMA}.alert_delivered (anomaly_id)
                            SELECT id FROM {SCHEMA}.flight_anomalies
                            WHERE detected_at <= COALESCE((SELECT max(sent_at) FROM {SCHEMA}.sent_alerts_log WHERE platform_user_id IS NOT NULL), NOW())
                               OR detected_at < NOW() - INTERVAL '3 hours'
                            ON CONFLICT DO NOTHING""")
    conn.commit()


def loop(get_conn, stop_event=None):
    """Thread body. get_conn() returns a live psycopg2 connection (caller owns reconnects)."""
    try:
        start_backlog_guard(get_conn())
    except Exception as exc:
        print(f"[alert_delivery] backlog guard failed: {exc}", flush=True)
    print("[alert_delivery] v2 delivery loop started", flush=True)
    while not (stop_event and stop_event.is_set()):
        try:
            run_cycle(get_conn())
        except Exception as exc:
            print(f"[alert_delivery] cycle failed: {exc}", flush=True)
            try:
                get_conn().rollback()
            except Exception:
                pass
        time.sleep(CYCLE_SECONDS)
