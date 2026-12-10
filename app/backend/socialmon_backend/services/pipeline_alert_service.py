import logging
import os
from datetime import datetime

from sqlalchemy import text

from socialmon_backend.database import engine
from socialmon_backend.services.email_service import send_email
from socialmon_backend.services.notification_service import get_pipeline_failures

logger = logging.getLogger(__name__)

FRONTEND_BASE_URL = os.getenv("FRONTEND_BASE_URL", "http://localhost:5173").rstrip("/")

PLATFORM_LABELS = {
    "youtube": "YouTube",
    "linkedin": "LinkedIn",
    "snapchat": "Snapchat",
    "instagram": "Instagram",
    "facebook": "Facebook",
    "telegram": "Telegram",
    "whatsapp": "WhatsApp",
    "reddit": "Reddit",
    "pinterest": "Pinterest",
    "twitter": "Twitter (X)",
}

# Status strings that read as an outright failure (red) rather than a
# degraded/partial run (amber) — everything else not SUCCESS/RUNNING falls
# back to amber, matching the "not success/running" classification already
# used by get_pipeline_failures().
FAILURE_STATUSES = {"FAILED", "FAILURE", "ERROR"}


def _get_active_recipients() -> list[str]:

    with engine.begin() as conn:

        rows = conn.execute(
            text("SELECT email FROM alert_emails WHERE is_active = TRUE")
        ).scalars()

        return list(rows)


def _filter_unsent(failure_ids: list[str]) -> set[str]:
    """Returns the subset of `failure_ids` that has NOT already been alerted on."""

    if not failure_ids:
        return set()

    with engine.begin() as conn:

        rows = conn.execute(
            text("SELECT failure_id FROM sent_pipeline_alerts WHERE failure_id = ANY(:ids)"),
            {"ids": failure_ids},
        ).scalars()

        already_sent = set(rows)

    return {fid for fid in failure_ids if fid not in already_sent}


def _mark_sent(failure_id: str) -> None:

    with engine.begin() as conn:

        conn.execute(
            text("""
                INSERT INTO sent_pipeline_alerts (failure_id)
                VALUES (:failure_id)
                ON CONFLICT (failure_id) DO NOTHING
            """),
            {"failure_id": failure_id},
        )


def _format_time(value: datetime | None) -> str:

    if value is None:
        return "Unknown"

    return value.strftime("%b %d, %Y at %H:%M UTC")


def _build_email(failure: dict) -> tuple[str, str, str]:
    """Returns (subject, html_body, text_body) for one pipeline failure."""

    platform_label = PLATFORM_LABELS.get(failure["platform"], failure["platform"].title())
    pipeline_name = failure["pipeline_name"]
    status = failure["status"]
    started_at = _format_time(failure["started_at"])
    finished_at = _format_time(failure["finished_at"])
    status_message = failure["status_message"] or "No further detail was logged for this run."

    accent = "#DC2626" if status.upper() in FAILURE_STATUSES else "#D97706"
    logs_url = f"{FRONTEND_BASE_URL}/{failure['platform']}/logs"

    subject = f"[Pipeline Alert] {platform_label} – {pipeline_name} ({status})"

    html_body = f"""\
<!DOCTYPE html>
<html>
  <body style="margin:0; padding:0; background-color:#F1F5F9; font-family:Segoe UI, Arial, sans-serif;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:#F1F5F9; padding:32px 0;">
      <tr>
        <td align="center">
          <table role="presentation" width="600" cellpadding="0" cellspacing="0" style="background-color:#FFFFFF; border-radius:12px; overflow:hidden; box-shadow:0 1px 3px rgba(15,23,42,0.1);">

            <tr>
              <td style="background-color:#0F172A; padding:24px 32px;">
                <span style="display:inline-block; width:10px; height:10px; border-radius:50%; background-color:{accent}; margin-right:8px;"></span>
                <span style="color:#F8FAFC; font-size:13px; font-weight:600; letter-spacing:0.06em; text-transform:uppercase;">Pipeline Failure Alert</span>
              </td>
            </tr>

            <tr>
              <td style="height:4px; background-color:{accent};"></td>
            </tr>

            <tr>
              <td style="padding:32px;">
                <p style="margin:0 0 4px; color:#64748B; font-size:13px; font-weight:600; letter-spacing:0.04em; text-transform:uppercase;">{platform_label}</p>
                <h1 style="margin:0 0 20px; color:#0F172A; font-size:22px; font-weight:700;">{pipeline_name} did not complete successfully</h1>

                <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:#F8FAFC; border-radius:8px; margin-bottom:24px;">
                  <tr>
                    <td style="padding:16px 20px; border-bottom:1px solid #E2E8F0; color:#64748B; font-size:13px; width:40%;">Status</td>
                    <td style="padding:16px 20px; border-bottom:1px solid #E2E8F0; color:{accent}; font-size:13px; font-weight:700;">{status}</td>
                  </tr>
                  <tr>
                    <td style="padding:16px 20px; border-bottom:1px solid #E2E8F0; color:#64748B; font-size:13px;">Started</td>
                    <td style="padding:16px 20px; border-bottom:1px solid #E2E8F0; color:#0F172A; font-size:13px;">{started_at}</td>
                  </tr>
                  <tr>
                    <td style="padding:16px 20px; border-bottom:1px solid #E2E8F0; color:#64748B; font-size:13px;">Finished</td>
                    <td style="padding:16px 20px; border-bottom:1px solid #E2E8F0; color:#0F172A; font-size:13px;">{finished_at}</td>
                  </tr>
                  <tr>
                    <td style="padding:16px 20px; color:#64748B; font-size:13px; vertical-align:top;">Details</td>
                    <td style="padding:16px 20px; color:#0F172A; font-size:13px;">{status_message}</td>
                  </tr>
                </table>

                <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:#FFF7ED; border-left:4px solid #D97706; border-radius:6px; margin-bottom:28px;">
                  <tr>
                    <td style="padding:16px 20px; color:#7C2D12; font-size:13px; line-height:1.6;">
                      <strong>What to do:</strong> Open the {platform_label} logs around {started_at} on the dashboard and do the needful if the run needs a rerun or a fix.
                    </td>
                  </tr>
                </table>

                <table role="presentation" cellpadding="0" cellspacing="0">
                  <tr>
                    <td style="border-radius:8px; background-color:#0F172A;">
                      <a href="{logs_url}" style="display:inline-block; padding:12px 24px; color:#F8FAFC; font-size:14px; font-weight:600; text-decoration:none;">Open {platform_label} Logs &rarr;</a>
                    </td>
                  </tr>
                </table>
              </td>
            </tr>

            <tr>
              <td style="padding:20px 32px; background-color:#F8FAFC; border-top:1px solid #E2E8F0;">
                <p style="margin:0; color:#94A3B8; font-size:12px; line-height:1.6;">
                  You're receiving this because your email is on the alert list in Dashboard &rarr; Settings &rarr; Alerts. An admin can add, edit, or remove recipients there.
                </p>
                <p style="margin:12px 0 0; color:#64748B; font-size:13px; font-weight:600;">
                  &mdash; Social Media Pipeline Monitoring
                </p>
              </td>
            </tr>

          </table>
        </td>
      </tr>
    </table>
  </body>
</html>
"""

    text_body = (
        f"PIPELINE FAILURE ALERT\n\n"
        f"Platform: {platform_label}\n"
        f"Pipeline: {pipeline_name}\n"
        f"Status: {status}\n"
        f"Started: {started_at}\n"
        f"Finished: {finished_at}\n"
        f"Details: {status_message}\n\n"
        f"What to do: Open the {platform_label} logs around {started_at} on the dashboard "
        f"({logs_url}) and do the needful if the run needs a rerun or a fix.\n\n"
        f"You're receiving this because your email is on the alert list in "
        f"Dashboard > Settings > Alerts.\n\n"
        f"-- Social Media Pipeline Monitoring"
    )

    return subject, html_body, text_body


def check_and_send_pipeline_failure_alerts(hours: int = 48) -> int:
    """
    Looks back `hours` hours across every platform's pipeline-run table,
    emails the active alert-list recipients about any failure that hasn't
    been alerted on yet, and records it in sent_pipeline_alerts so it's
    never emailed twice. Returns how many alert emails were sent.

    Meant to be polled on a timer (see main.py's startup task) — safe to
    call repeatedly, and never raises on a bad run since a single failed
    send should not stop the next poll.
    """

    failures = get_pipeline_failures(hours=hours)

    if not failures:
        return 0

    unsent_ids = _filter_unsent([f["id"] for f in failures])

    if not unsent_ids:
        return 0

    recipients = _get_active_recipients()

    if not recipients:
        logger.info(
            "%d new pipeline failure(s) detected but no active alert emails are configured",
            len(unsent_ids),
        )
        return 0

    sent_count = 0

    for failure in failures:

        if failure["id"] not in unsent_ids:
            continue

        try:

            subject, html_body, text_body = _build_email(failure)

            if send_email(recipients, subject, html_body, text_body):

                _mark_sent(failure["id"])

                sent_count += 1

        except Exception:

            logger.exception("Failed to process pipeline failure alert for %s", failure.get("id"))

    return sent_count
