"""Email notifications for critical pipeline/source health transitions.

Configuration is provided only through environment variables. No SMTP credentials
are stored in source control. Repeated alerts are suppressed until status changes.
"""
import logging
import os
import smtplib
import threading
import time
from email.message import EmailMessage
from datetime import datetime, timezone

logger = logging.getLogger(__name__)
CRITICAL = {"CRITICAL", "STOPPED", "NOT_REPORTING"}


def _env_bool(name, default=False):
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def _recipients():
    return [x.strip() for x in os.getenv("ALERT_EMAIL_TO", "").replace(";", ",").split(",") if x.strip()]


def _send(subject, body):
    host = os.getenv("SMTP_HOST", "").strip()
    recipients = _recipients()
    sender = os.getenv("SMTP_FROM", os.getenv("SMTP_USERNAME", "")).strip()
    if not host or not recipients or not sender:
        logger.warning("Email alert not sent: configure SMTP_HOST, SMTP_FROM and ALERT_EMAIL_TO")
        return False
    port = int(os.getenv("SMTP_PORT", "587"))
    username = os.getenv("SMTP_USERNAME", "").strip()
    password = os.getenv("SMTP_PASSWORD", "")
    timeout = int(os.getenv("SMTP_TIMEOUT_SECONDS", "15"))
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)
    msg.set_content(body)
    try:
        with smtplib.SMTP(host, port, timeout=timeout) as server:
            if _env_bool("SMTP_STARTTLS", True):
                server.starttls()
            if username:
                server.login(username, password)
            server.send_message(msg)
        logger.info("Email alert sent: %s to %s", subject, ", ".join(recipients))
        return True
    except Exception:
        logger.exception("Email alert delivery failed")
        return False


def _incidents(board):
    found = {}
    for row in board.get("pipelines", []) or []:
        status = str(row.get("status") or "UNKNOWN").upper()
        if status in CRITICAL:
            key = f"pipeline:{row.get('source_name') or row.get('source_key')}:{row.get('key') or row.get('label')}"
            found[key] = {
                "name": f"{row.get('source_name') or row.get('source_key')} — {row.get('label') or row.get('key')}",
                "status": status,
                "reason": row.get("reason") or row.get("latest_issue") or "No reason was supplied by the health API.",
                "last_activity": row.get("last_activity") or "Unknown",
                "link": row.get("link") or "Open the Monitoring UI for details.",
            }
    for source in board.get("sources", []) or []:
        status = str(source.get("status") or "UNKNOWN").upper()
        if status in CRITICAL:
            key = f"source:{source.get('key') or source.get('name')}"
            found[key] = {
                "name": f"{source.get('name') or source.get('key')} (source summary)",
                "status": status,
                "reason": source.get("note") or source.get("reason") or "Source summary is in a critical state.",
                "last_activity": "See source pipeline rows",
                "link": "Open the Monitoring UI for details.",
            }
    return found


def _format_body(kind, item):
    now = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    if kind == "RECOVERY":
        headline = "RECOVERY: monitored item is no longer in a critical state"
    else:
        headline = "CRITICAL ALERT: monitored item needs attention"
    return (
        f"{headline}\n\n"
        f"Item: {item['name']}\nStatus: {item['status']}\n"
        f"Reason: {item['reason']}\nLast activity: {item['last_activity']}\n"
        f"Detected at: {now}\n\n"
        "This alert is generated from the News-Media Monitoring UI health-board data. "
        "Verify the source Overview and Logs before taking action.\n"
    )


def monitor_loop(get_health_board):
    """Poll health board; alert once per critical transition and once on recovery."""
    poll_seconds = max(30, int(os.getenv("ALERT_POLL_SECONDS", "60")))
    previous = {}
    logger.info("Email alert monitor started (poll=%ss)", poll_seconds)
    while True:
        try:
            if _env_bool("ALERT_EMAIL_ENABLED", False):
                board = get_health_board()
                current = _incidents(board)
                for key, item in current.items():
                    old = previous.get(key)
                    if old != item.get("status"):
                        subject = f"[Monitoring UI][{item['status']}] {item['name']}"
                        if _send(subject, _format_body("ALERT", item)):
                            previous[key] = item["status"]
                for key, old_status in list(previous.items()):
                    if key not in current:
                        item = {"name": key.split(":", 1)[-1], "status": "RECOVERED", "reason": f"Previously critical status: {old_status}. Current status is no longer CRITICAL/STOPPED/NOT_REPORTING.", "last_activity": "See dashboard", "link": "Open the Monitoring UI for details."}
                        if _send(f"[Monitoring UI][RECOVERY] {item['name']}", _format_body("RECOVERY", item)):
                            previous.pop(key, None)
        except Exception:
            logger.exception("Email alert monitor poll failed")
        time.sleep(poll_seconds)


def start_alert_monitor(get_health_board):
    if not _env_bool("ALERT_EMAIL_ENABLED", False):
        logger.info("Email alerts disabled; set ALERT_EMAIL_ENABLED=1 and SMTP settings to enable")
        return
    thread = threading.Thread(target=monitor_loop, args=(get_health_board,), name="email-alert-monitor", daemon=True)
    thread.start()
