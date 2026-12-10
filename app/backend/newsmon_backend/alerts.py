"""Email alerts for pipeline health.

A background thread looks at the same pipeline rows as the dashboard's health board every
ALERT_INTERVAL_SECONDS. When a pipeline enters one of ALERT_STATUSES (default CRITICAL, STOPPED,
NOT_REPORTING) and stays there for ALERT_CONFIRM_CHECKS checks in a row, ONE email is sent. The same
pipeline is not mailed again until ALERT_REPEAT_HOURS have passed (0 = never repeat). When it
recovers, a recovery email is sent (ALERT_SEND_RECOVERY=1).

Everything is configured with environment variables; nothing secret is stored in files or logs.
If email is not configured, the checker still runs and records what it WOULD have sent
(see GET /api/alerts/status), so the logic can be tested safely.
"""
import json
import logging
import os
import smtplib
import threading
import time
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

log = logging.getLogger("alerts")

DEFAULT_STATUSES = "CRITICAL,STOPPED,NOT_REPORTING"


def _env_int(name, default):
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _env_float(name, default):
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def settings():
    """Read settings fresh each time so they are always the current environment."""
    return {
        "enabled": os.getenv("ALERT_EMAIL_ENABLED", "0") == "1",
        "smtp_host": os.getenv("SMTP_HOST", "").strip(),
        "smtp_port": _env_int("SMTP_PORT", 587),
        "smtp_user": os.getenv("SMTP_USER", "").strip(),
        "smtp_password": os.getenv("SMTP_PASSWORD", ""),
        "smtp_tls": os.getenv("SMTP_TLS", "1") == "1",
        "mail_from": os.getenv("ALERT_FROM", "").strip(),
        "mail_to": [a.strip() for a in os.getenv("ALERT_TO", "").split(",") if a.strip()],
        "interval": max(30, _env_int("ALERT_INTERVAL_SECONDS", 300)),
        "initial_delay": max(0, _env_int("ALERT_INITIAL_DELAY_SECONDS", 90)),
        "confirm_checks": max(1, _env_int("ALERT_CONFIRM_CHECKS", 2)),
        "repeat_hours": max(0.0, _env_float("ALERT_REPEAT_HOURS", 6)),
        "send_recovery": os.getenv("ALERT_SEND_RECOVERY", "1") == "1",
        "statuses": {s.strip().upper() for s in os.getenv("ALERT_STATUSES", DEFAULT_STATUSES).split(",") if s.strip()},
        "dashboard_url": os.getenv("ALERT_DASHBOARD_URL", "http://10.10.180.68:5174").rstrip("/"),
        "state_file": os.getenv("ALERT_STATE_FILE") or str(Path(__file__).resolve().parent.parent / "data" / "alert_state.json"),
    }


def mail_configured(cfg=None):
    cfg = cfg or settings()
    return bool(cfg["enabled"] and cfg["smtp_host"] and cfg["mail_from"] and cfg["mail_to"])


# ---------------------------------------------------------------------------
# state (so a restart does not re-send alerts that were already sent)
# ---------------------------------------------------------------------------
_LOCK = threading.Lock()
_STATUS = {
    "running": False, "last_check_at": None, "last_check_error": None, "checks_done": 0,
    "last_email_at": None, "last_email_result": None, "emails_sent": 0, "would_have_sent": 0,
    "last_subject": None, "skipped_sources_no_log_dir": [],
}
_last_test_at = 0.0


def _now():
    return datetime.now().astimezone()


def _load_state(path):
    try:
        with open(path, "r") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(path, state):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(state, f)
        os.replace(tmp, path)
    except OSError as exc:
        log.warning("could not save alert state: %s", exc)


# ---------------------------------------------------------------------------
# email
# ---------------------------------------------------------------------------
def _send_mail(cfg, subject, body):
    """Send one plain-text email. Raises on failure."""
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg["mail_from"]
    msg["To"] = ", ".join(cfg["mail_to"])
    msg.set_content(body)
    if cfg["smtp_port"] == 465:
        server = smtplib.SMTP_SSL(cfg["smtp_host"], cfg["smtp_port"], timeout=30)
    else:
        server = smtplib.SMTP(cfg["smtp_host"], cfg["smtp_port"], timeout=30)
    try:
        server.ehlo()
        if cfg["smtp_port"] != 465 and cfg["smtp_tls"]:
            server.starttls()
            server.ehlo()
        if cfg["smtp_user"]:
            server.login(cfg["smtp_user"], cfg["smtp_password"])
        server.send_message(msg)
    finally:
        try:
            server.quit()
        except Exception:
            pass


def _deliver(cfg, subject, body):
    """Send (or, when not configured, record) an email. Never raises."""
    with _LOCK:
        _STATUS["last_subject"] = subject
    if not mail_configured(cfg):
        with _LOCK:
            _STATUS["would_have_sent"] += 1
            _STATUS["last_email_at"] = _now().isoformat()
            _STATUS["last_email_result"] = "NOT SENT: email is not configured (dry run). Subject: " + subject
        log.info("alert (dry run, email not configured): %s", subject)
        return False
    try:
        _send_mail(cfg, subject, body)
    except Exception as exc:  # report the reason, never the password
        with _LOCK:
            _STATUS["last_email_at"] = _now().isoformat()
            _STATUS["last_email_result"] = f"FAILED: {type(exc).__name__}: {exc}"
        log.error("alert email failed: %s: %s", type(exc).__name__, exc)
        return False
    with _LOCK:
        _STATUS["emails_sent"] += 1
        _STATUS["last_email_at"] = _now().isoformat()
        _STATUS["last_email_result"] = "SENT to " + ", ".join(cfg["mail_to"])
    log.info("alert email sent: %s", subject)
    return True


def _fmt_row(r):
    lines = [f"- {r.get('source_name')}: {r.get('label')}  [{r.get('status')}]"]
    if r.get("reason"):
        lines.append(f"    Why: {r['reason']}")
    if r.get("last_success"):
        lines.append(f"    Last success: {r['last_success']}")
    if r.get("last_activity"):
        lines.append(f"    Last activity: {r['last_activity']}")
    if r.get("stopped_since"):
        lines.append(f"    Stopped since: {r['stopped_since']}")
    if r.get("latest_issue"):
        lines.append(f"    Latest issue: {r['latest_issue']}")
    return "\n".join(lines)


def build_alert_email(cfg, new_rows, recovered_rows, still_down_count, test=False):
    parts = []
    if new_rows:
        names = ", ".join(f"{r['source_name']}/{r['label']}" for r in new_rows[:4])
        more = f" +{len(new_rows) - 4} more" if len(new_rows) > 4 else ""
        subject = f"[Monitoring] ALERT: {len(new_rows)} pipeline(s) need attention: {names}{more}"
    else:
        names = ", ".join(f"{r['source_name']}/{r['label']}" for r in recovered_rows[:4])
        subject = f"[Monitoring] RECOVERED: {names}"
    if test:
        subject = "[TEST] " + subject
        parts.append("THIS IS A TEST EMAIL with sample data. No real pipeline is affected.\n")
    parts.append(f"Time: {_now().strftime('%d %b %Y %H:%M %Z')}")
    if new_rows:
        parts.append("\nPIPELINES THAT NEED ATTENTION (new):\n" + "\n".join(_fmt_row(r) for r in new_rows))
    if recovered_rows:
        parts.append("\nPIPELINES THAT HAVE RECOVERED:\n" + "\n".join(_fmt_row(r) for r in recovered_rows))
    if still_down_count:
        parts.append(f"\n{still_down_count} other pipeline(s) are still down (already reported earlier).")
    parts.append(f"\nOpen the dashboard: {cfg['dashboard_url']}")
    parts.append("\nThis message was sent automatically by the News-Media Monitoring UI.")
    return subject, "\n".join(parts)


# ---------------------------------------------------------------------------
# the check
# ---------------------------------------------------------------------------
def evaluate(rows, cfg=None, send=True):
    """Compare current pipeline rows with the saved state; send/record emails. Returns a summary dict."""
    cfg = cfg or settings()
    state = _load_state(cfg["state_file"])
    now = _now()
    new_rows, recovered_rows, still_down = [], [], 0
    seen = set()

    for r in rows:
        key = f"{r.get('source_key')}/{r.get('key')}"
        seen.add(key)
        st = state.get(key) or {"down_checks": 0, "alerted_at": None, "alerted": False}
        is_down = (r.get("status") or "").upper() in cfg["statuses"]
        if is_down:
            st["down_checks"] = st.get("down_checks", 0) + 1
            if st["down_checks"] >= cfg["confirm_checks"]:
                if not st.get("alerted"):
                    new_rows.append(r)
                    st["alerted"], st["alerted_at"] = True, now.isoformat()
                else:
                    repeat = cfg["repeat_hours"]
                    last = st.get("alerted_at")
                    due = False
                    if repeat > 0 and last:
                        try:
                            due = (now - datetime.fromisoformat(last)).total_seconds() >= repeat * 3600
                        except ValueError:
                            due = True
                    if due:
                        new_rows.append(r)
                        st["alerted_at"] = now.isoformat()
                    else:
                        still_down += 1
        else:
            if st.get("alerted") and cfg["send_recovery"]:
                recovered_rows.append(r)
            st = {"down_checks": 0, "alerted_at": None, "alerted": False}
        state[key] = st

    for gone in [k for k in state if k not in seen]:
        state.pop(gone, None)

    sent = None
    if send and (new_rows or recovered_rows):
        subject, body = build_alert_email(cfg, new_rows, recovered_rows, still_down)
        sent = _deliver(cfg, subject, body)
        if not sent and mail_configured(cfg):
            # email failed: forget "alerted" for the new ones so the next check tries again
            for r in new_rows:
                k = f"{r.get('source_key')}/{r.get('key')}"
                if k in state:
                    state[k]["alerted"], state[k]["alerted_at"] = False, None
    _save_state(cfg["state_file"], state)
    return {
        "checked": len(rows), "new_alerts": [f"{r['source_name']}/{r['label']} ({r['status']})" for r in new_rows],
        "recovered": [f"{r['source_name']}/{r['label']}" for r in recovered_rows],
        "still_down_already_reported": still_down,
        "email_sent": sent, "email_configured": mail_configured(cfg),
    }


# Sources read from log folders. If the folder setting is missing, the dashboard falls back to the bundled
# SAMPLE logs, so alerting on them would send false alarms. Those sources are skipped (and reported in status).
_LOG_DIR_ENV = {"satp": "SATP_LOG_DIR", "gdelt": "GDELT_LOG_DIR"}


def _drop_sample_data_rows(rows):
    from . import db_source  # a source read from the database is real data even without a log folder
    skipped = sorted({k for k, env in _LOG_DIR_ENV.items() if not os.getenv(env, "").strip() and not db_source.enabled(k)})
    kept = [r for r in rows if r.get("source_key") not in skipped]
    return kept, skipped


def check_once(get_rows, send=True):
    try:
        rows, skipped = _drop_sample_data_rows(get_rows())
        with _LOCK:
            _STATUS["skipped_sources_no_log_dir"] = skipped
        result = evaluate(rows, send=send)
        if skipped:
            result["skipped_sources_no_log_dir"] = skipped
        with _LOCK:
            _STATUS["last_check_at"] = _now().isoformat()
            _STATUS["last_check_error"] = None
            _STATUS["checks_done"] += 1
        return result
    except Exception as exc:
        with _LOCK:
            _STATUS["last_check_at"] = _now().isoformat()
            _STATUS["last_check_error"] = f"{type(exc).__name__}: {exc}"
        log.error("alert check failed: %s: %s", type(exc).__name__, exc)
        return {"error": f"{type(exc).__name__}: {exc}"}


_thread = None


def start(get_rows):
    """Start the background checker once (safe to call several times)."""
    global _thread
    cfg = settings()
    if _thread is not None or not cfg["enabled"]:
        return False

    def loop():
        time.sleep(settings()["initial_delay"])  # let caches warm up so start-up slowness is not reported
        while True:
            check_once(get_rows)
            time.sleep(settings()["interval"])

    _thread = threading.Thread(target=loop, name="alert-checker", daemon=True)
    _thread.start()
    with _LOCK:
        _STATUS["running"] = True
    return True


def status():
    cfg = settings()
    state = _load_state(cfg["state_file"])
    with _LOCK:
        snap = dict(_STATUS)
    snap.update({
        "enabled": cfg["enabled"], "email_configured": mail_configured(cfg),
        "smtp_host": cfg["smtp_host"] or None, "smtp_port": cfg["smtp_port"],
        "mail_from": cfg["mail_from"] or None, "mail_to": cfg["mail_to"],
        "interval_seconds": cfg["interval"], "confirm_checks": cfg["confirm_checks"],
        "repeat_hours": cfg["repeat_hours"], "alert_statuses": sorted(cfg["statuses"]),
        "currently_alerted": sorted(k for k, v in state.items() if v.get("alerted")),
        "missing_settings": [n for n, ok in (("ALERT_EMAIL_ENABLED=1", cfg["enabled"]), ("SMTP_HOST", bool(cfg["smtp_host"])),
                                              ("ALERT_FROM", bool(cfg["mail_from"])), ("ALERT_TO", bool(cfg["mail_to"]))) if not ok],
    })
    return snap


def send_test():
    """Send a clearly-labelled sample alert (rate limited to one per 30 seconds)."""
    global _last_test_at
    if time.time() - _last_test_at < 30:
        return {"sent": False, "message": "Please wait 30 seconds between test emails."}
    _last_test_at = time.time()
    cfg = settings()
    sample = [{
        "source_key": "satp", "source_name": "SATP", "key": "incidents", "label": "Incidents (sample)",
        "status": "STOPPED", "reason": "Sample: no activity for more than 6 hours.",
        "last_success": "2026-10-26T08:00:00", "last_activity": "2026-10-26T08:05:00",
        "stopped_since": "2026-10-26T14:00:00", "latest_issue": "Sample issue text",
    }]
    subject, body = build_alert_email(cfg, sample, [], 0, test=True)
    ok = _deliver(cfg, subject, body)
    with _LOCK:
        result = _STATUS["last_email_result"]
    return {"sent": ok, "email_configured": mail_configured(cfg), "result": result, "subject": subject}
