import logging
import os
import smtplib
from email.message import EmailMessage

logger = logging.getLogger(__name__)


# Same env var names as social_media/pinterest/alert_manager.py, so a single
# SMTP account configured in the root .env covers both the scraper-side
# alerts and these dashboard alerts.
ALERT_EMAIL_ENABLED = os.getenv("ALERT_EMAIL_ENABLED", "false").lower() == "true"
SMTP_HOST = os.getenv("SMTP_HOST")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD")
ALERT_FROM_EMAIL = os.getenv("ALERT_FROM_EMAIL") or SMTP_USER
ALERT_FROM_NAME = os.getenv("ALERT_FROM_NAME", "Social Media Pipeline Monitoring")


def send_email(
    to_addresses: list[str],
    subject: str,
    html_body: str,
    text_body: str,
) -> bool:
    """
    Sends one email to all `to_addresses` (as a single To: list) with an
    HTML body plus a plain-text fallback. Returns False (and logs why)
    instead of raising whenever sending isn't possible, so a misconfigured
    or unreachable SMTP server never takes down the caller's poll loop.
    """

    if not ALERT_EMAIL_ENABLED:
        logger.info("Email alerts disabled (ALERT_EMAIL_ENABLED != true) — not sending %r", subject)
        return False

    if not to_addresses:
        logger.info("No recipients configured — not sending %r", subject)
        return False

    missing = [
        name for name, value in [
            ("SMTP_HOST", SMTP_HOST),
            ("SMTP_USER", SMTP_USER),
            ("SMTP_PASSWORD", SMTP_PASSWORD),
            ("ALERT_FROM_EMAIL", ALERT_FROM_EMAIL),
        ]
        if not value
    ]

    if missing:
        logger.warning("Cannot send %r — missing env vars: %s", subject, missing)
        return False

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"{ALERT_FROM_NAME} <{ALERT_FROM_EMAIL}>"
    msg["To"] = ", ".join(to_addresses)
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")

    try:

        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as server:

            server.starttls()

            server.login(SMTP_USER, SMTP_PASSWORD)

            server.send_message(msg)

        logger.info("Sent email %r to %s", subject, to_addresses)

        return True

    except Exception:

        logger.exception("Failed to send email %r to %s", subject, to_addresses)

        return False
