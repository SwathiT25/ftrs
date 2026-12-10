import os
import json
import smtplib
from datetime import datetime, timedelta
from email.message import EmailMessage
from dotenv import load_dotenv
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

load_dotenv(BASE_DIR.parent / ".env")


ALERT_STATE_FILE = BASE_DIR / "logs" / "alert_state.json"

ALERT_EMAIL_ENABLED = os.getenv("ALERT_EMAIL_ENABLED", "false").lower() == "true"
SMTP_HOST = os.getenv("SMTP_HOST")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD")
ALERT_FROM_EMAIL = os.getenv("ALERT_FROM_EMAIL") or SMTP_USER
ALERT_TO_EMAIL = os.getenv("ALERT_TO_EMAIL")

DEFAULT_ALERT_COOLDOWN_MINUTES = int(os.getenv("ALERT_COOLDOWN_MINUTES", "60"))

IMMEDIATE_ALERT_EVENTS = {
    "db_connection_error",
    "blocked_or_challenge",
    "needs_login",
    "no_active_avatar",
}

WARNING_ALERT_EVENTS = {
    "job_failed",
    "scheduler_overlap",
    "timeout",
    "network_error",
}

NO_EMAIL_EVENTS = {
    "success",
    "success_with_login_overlay",
    "login_overlay_data_available",
    "pin_skipped_login_overlay_no_data",
    "keyword_timeout",
    "avatar_selected",
    "avatar_released",
    "cooldown_expired",
    "stale_in_use_released",
}


def now_iso():
    return datetime.now().isoformat(timespec="seconds")


def ensure_dirs():
    os.makedirs("logs", exist_ok=True)


def load_alert_state():
    ensure_dirs()

    if not os.path.exists(ALERT_STATE_FILE):
        return {}

    try:
        with open(ALERT_STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_alert_state(state):
    ensure_dirs()

    with open(ALERT_STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def build_alert_key(event_type, avatar_id=None, platform="pinterest"):
    avatar_part = avatar_id or "no_avatar"
    return f"{platform}:{event_type}:{avatar_part}"


def should_send_alert(event_type, avatar_id=None, platform="pinterest"):
    if not ALERT_EMAIL_ENABLED:
        return False

    if event_type in NO_EMAIL_EVENTS:
        return False

    if event_type not in IMMEDIATE_ALERT_EVENTS and event_type not in WARNING_ALERT_EVENTS:
        return False

    state = load_alert_state()
    key = build_alert_key(event_type, avatar_id, platform)

    last_sent_at = state.get(key)

    if last_sent_at:
        try:
            last_time = datetime.fromisoformat(last_sent_at)
            if datetime.now() - last_time < timedelta(minutes=DEFAULT_ALERT_COOLDOWN_MINUTES):
                return False
        except Exception:
            pass

    state[key] = now_iso()
    save_alert_state(state)
    return True


def send_email_alert(subject, body):
    if not ALERT_EMAIL_ENABLED:
        return False

    missing = []

    if not SMTP_HOST:
        missing.append("SMTP_HOST")
    if not SMTP_USER:
        missing.append("SMTP_USER")
    if not SMTP_PASSWORD:
        missing.append("SMTP_PASSWORD")
    if not ALERT_FROM_EMAIL:
        missing.append("ALERT_FROM_EMAIL")
    if not ALERT_TO_EMAIL:
        missing.append("ALERT_TO_EMAIL")

    if missing:
        print(f"[ALERT] Email not sent. Missing env fields: {missing}", flush=True)
        return False

    try:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = ALERT_FROM_EMAIL
        msg["To"] = ALERT_TO_EMAIL
        msg.set_content(body)

        with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as server:
            server.starttls()
            server.login(SMTP_USER, SMTP_PASSWORD)
            server.send_message(msg)

        print(f"[ALERT] Email sent: {subject}", flush=True)
        return True

    except Exception as e:
        print(f"[ALERT] Email send failed: {e}", flush=True)
        return False


def handle_alert_event(event):
    event_type = event.get("event_type")
    avatar_id = event.get("avatar_id")
    platform = event.get("platform", "pinterest")
    reason = event.get("reason")
    screenshot_path = event.get("screenshot_path")
    event_time = event.get("time")

    if not should_send_alert(event_type, avatar_id, platform):
        return False

    subject = f"[{platform.upper()} ALERT] {event_type}"

    if avatar_id:
        subject += f" | {avatar_id}"

    body = f"""
Pinterest scraper alert

Event: {event_type}
Platform: {platform}
Avatar ID: {avatar_id}
Time: {event_time}

Reason:
{reason}

Screenshot:
{screenshot_path}

Note:
This alert is only for real breakdown/human-action events.
Single Pinterest login overlays with usable data or one bad pin are intentionally ignored.
""".strip()

    return send_email_alert(subject, body)