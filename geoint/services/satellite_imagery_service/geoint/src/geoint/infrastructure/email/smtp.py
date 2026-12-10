"""SMTP email notification adapter."""

from __future__ import annotations

import logging
import os
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import List, Tuple

logger = logging.getLogger(__name__)


def send_smtp_email(
    subject: str,
    body: str,
    from_email: str,
    to_emails: List[str],
    host: str | None = None,
    port: int | None = None,
    username: str | None = None,
    password: str | None = None,
    use_tls: bool | None = None,
) -> Tuple[bool, str]:
    """Send an alert email via SMTP. Returns (success, message)."""
    smtp_host = host or os.environ.get("GEOINT_SMTP_HOST", "")
    smtp_port = port or int(os.environ.get("GEOINT_SMTP_PORT", "587"))
    smtp_user = username or os.environ.get("GEOINT_SMTP_USERNAME", "")
    smtp_pass = password or os.environ.get("GEOINT_SMTP_PASSWORD", "")
    smtp_tls = (
        use_tls
        if use_tls is not None
        else (os.environ.get("GEOINT_SMTP_USE_TLS", "true").strip().lower() != "false")
    )

    if not smtp_host or not from_email or not to_emails:
        return False, "SMTP host or from/to email address not configured"

    msg = MIMEMultipart()
    msg["From"] = from_email
    msg["To"] = ", ".join(to_emails)
    msg["Subject"] = subject
    msg.attach(MIMEText(body, "plain"))

    try:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
            if smtp_tls:
                server.starttls()
            if smtp_user and smtp_pass:
                server.login(smtp_user, smtp_pass)
            server.sendmail(from_email, to_emails, msg.as_string())
        return True, "Email sent successfully"
    except Exception as exc:
        logger.error("Failed to send alert email via %s:%d: %s", smtp_host, smtp_port, exc)
        return False, str(exc)

