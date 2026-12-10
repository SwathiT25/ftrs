"""SMTP email delivery for the daily digest, via a Gmail App Password.

Gmail requires an App Password (not the account password) for SMTP since it
deprecated "less secure app" access -- generate one at
https://myaccount.google.com/apppasswords (needs 2-Step Verification turned
on) and set SMTP_USER/SMTP_PASSWORD in backend/.env. Uses stdlib smtplib
only -- no extra dependency for something this small.
"""
from __future__ import annotations

import logging
import os
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

logger = logging.getLogger("backend.emailer")


class EmailError(RuntimeError):
    """Raised when SMTP configuration is missing or the send fails."""


def _require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise EmailError(
            f"{name} is not set in backend/.env -- see backend/.env.template for the "
            f"Gmail App Password setup steps."
        )
    return value


def send_digest_email(*, to_email: str, keyword: str, report_date: str, summary: str, events: list[dict]) -> None:
    host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    port = int(os.environ.get("SMTP_PORT", "465"))
    user = _require_env("SMTP_USER")
    password = _require_env("SMTP_PASSWORD")

    subject = f"Daily Digest: {keyword} — {report_date}"

    summary_html = summary.replace("\n", "<br>")
    if events:
        sources_html = "".join(
            f'<li style="margin-bottom:6px;">'
            f'<a href="{event["url"]}" style="color:#2563eb; text-decoration:none;">{event["headline"]}</a>'
            f'<br><span style="color:#888; font-size:12px;">{event.get("source") or "unknown source"}</span>'
            f"</li>"
            for event in events
        )
    else:
        sources_html = '<li style="color:#888;">No matching articles found today.</li>'

    html = f"""\
<div style="font-family: Arial, sans-serif; max-width: 640px; margin: 0 auto; color: #111;">
  <h2 style="margin-bottom:4px;">Daily Digest &mdash; {keyword}</h2>
  <div style="color:#666; font-size:13px; margin-bottom:20px;">{report_date}</div>
  <div style="line-height:1.6; font-size:14px;">{summary_html}</div>
  <h3 style="margin-top:24px; font-size:14px;">Sources ({len(events)})</h3>
  <ul style="font-size:13px; line-height:1.6; padding-left:18px;">{sources_html}</ul>
</div>
"""

    message = MIMEMultipart("alternative")
    message["Subject"] = subject
    message["From"] = user
    message["To"] = to_email
    message.attach(MIMEText(summary, "plain"))
    message.attach(MIMEText(html, "html"))

    try:
        with smtplib.SMTP_SSL(host, port, timeout=30) as server:
            server.login(user, password)
            server.sendmail(user, [to_email], message.as_string())
    except Exception as exc:
        logger.exception("failed to send digest email to %s", to_email)
        raise EmailError(str(exc)) from exc

    logger.info("digest email sent to %s (keyword=%r, date=%s)", to_email, keyword, report_date)
