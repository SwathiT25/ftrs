"""SMTP delivery for the forgot-password one-time code.

Self-contained like every other feature's mailer in this codebase
(summarizer_backend/services/emailer.py, feedback_backend/notifier.py, the
s2grid alert mailer) rather than a shared import -- auth stays
dependency-light (see security.py's docstring: stdlib + PyJWT + app.config
only) and each mailer's one `_send` call is easy to audit on its own.

Reuses the same SMTP_HOST/PORT/USER/PASSWORD env vars the Report
Generator's "send report" feature already relies on -- a Gmail App
Password, not the account password (Gmail requires one for SMTP since it
deprecated "less secure app" access); see backend/.env for the values.
"""

from __future__ import annotations

import logging
import os
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

logger = logging.getLogger("backend.otp_mailer")


class EmailError(RuntimeError):
    """Raised when SMTP configuration is missing or the send fails."""


def _require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise EmailError(f"{name} is not set in backend/.env.")
    return value


def send_otp_email(*, to_email: str, otp: str, ttl_minutes: int) -> None:
    """Email a 6-digit password-reset code. Raises EmailError on failure --
    the caller decides whether that should surface to the requester or just
    be logged (forgot_password() logs it: the response to the client is
    always the same generic acknowledgement, so a delivery failure isn't
    something the caller can act on differently anyway)."""
    host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    port = int(os.environ.get("SMTP_PORT", "465"))
    user = _require_env("SMTP_USER")
    password = _require_env("SMTP_PASSWORD")

    subject = "Your INTEL-OPS password reset code"
    plain_text = (
        f"Your password reset code is {otp}.\n\n"
        f"It expires in {ttl_minutes} minutes. If you did not request this, "
        f"you can ignore this email -- your password has not been changed."
    )
    html_body = f"""\
<div style="font-family: -apple-system, Segoe UI, Arial, sans-serif; max-width: 480px; margin: 0 auto; color: #111;">
  <div style="color:#2563eb; font-size:11px; font-weight:700; letter-spacing:0.06em; text-transform:uppercase;">INTEL-OPS</div>
  <p style="font-size:14.5px; line-height:1.6; margin-top:16px;">Your password reset code is:</p>
  <div style="font-size:32px; font-weight:700; letter-spacing:0.14em; margin:12px 0; color:#2563eb;">{otp}</div>
  <p style="font-size:13px; color:#666; line-height:1.5;">
    It expires in {ttl_minutes} minutes. If you did not request this, you can
    ignore this email -- your password has not been changed.
  </p>
</div>
"""
    message = MIMEMultipart("alternative")
    message["Subject"] = subject
    message["From"] = user
    message["To"] = to_email
    message.attach(MIMEText(plain_text, "plain"))
    message.attach(MIMEText(html_body, "html"))

    try:
        with smtplib.SMTP_SSL(host, port, timeout=30) as server:
            server.login(user, password)
            server.sendmail(user, [to_email], message.as_string())
    except Exception as exc:
        logger.exception("failed to send OTP email to %s", to_email)
        raise EmailError(str(exc)) from exc
    logger.info("OTP email sent to %s", to_email)
