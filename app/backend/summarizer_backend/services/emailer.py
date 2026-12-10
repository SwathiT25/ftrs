"""SMTP email delivery for the daily digest, via a Gmail App Password.

Gmail requires an App Password (not the account password) for SMTP since it
deprecated "less secure app" access -- generate one at
https://myaccount.google.com/apppasswords (needs 2-Step Verification turned
on) and set SMTP_USER/SMTP_PASSWORD in backend/.env. Uses stdlib smtplib
only -- no extra dependency for something this small.
"""
from __future__ import annotations

import html
import logging
import os
import re
import smtplib
import threading
from datetime import datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from zoneinfo import ZoneInfo

import markdown

logger = logging.getLogger("backend.emailer")

IST = ZoneInfo("Asia/Kolkata")


def _zone_label(dt: datetime) -> str:
    key = getattr(dt.tzinfo, "key", "")
    if key == "Asia/Kolkata":
        return "IST"
    if key in ("UTC", "Etc/UTC"):
        return "UTC"
    return dt.tzname() or key


def _to_ist(iso_value: str | None, tz_name: str | None = None) -> str | None:
    """A scraped_at/ingested_at timestamp string (UTC, unconverted -- see
    summarizer_service.py, which reads it verbatim from OpenSearch) -> the platform display
    format, dd/mm/yyyy HH:MM <zone>, e.g. '21/09/2026 14:32 IST' (Keshav, 2026-10-09: dates are
    always dd/mm/yyyy, times 24-hour with their zone). ``tz_name`` defaults to IST; an alert
    session passes its own zone. None/unparseable in, None out. Handles a 'Z' suffix and a
    '+00:00'/naive string, since scraped_at's exact upstream format isn't pinned down here."""
    if not iso_value:
        return None
    try:
        dt = datetime.fromisoformat(iso_value.strip().replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    try:
        zone = ZoneInfo(tz_name) if tz_name else IST
    except Exception:  # an unknown zone name must not break a send
        zone = IST
    local = dt.astimezone(zone)
    return f"{local.strftime('%d/%m/%Y %H:%M')} {_zone_label(local)}"


def _day(value: str) -> str:
    """'YYYY-MM-DD' -> 'dd/mm/yyyy'; anything else unchanged."""
    try:
        return datetime.strptime(str(value).strip(), "%Y-%m-%d").strftime("%d/%m/%Y")
    except ValueError:
        return str(value)


class EmailError(RuntimeError):
    """Raised when SMTP configuration is missing or the send fails.

    `kind` says what went wrong, so callers and the UI can react sensibly:
    - "quota": the sending account hit its daily limit (Gmail 550 5.4.5) -- retrying now only
      extends the block;
    - "auth": login rejected (535) -- the app password is wrong/rotated;
    - "transient": connection dropped / timed out -- worth retrying later;
    - "config": SMTP settings missing;
    - "permanent": anything else (e.g. a rejected recipient)."""

    def __init__(self, message: str, kind: str = "permanent") -> None:
        super().__init__(message)
        self.kind = kind


# How long to stop talking to the SMTP server after it reports the daily sending limit.
# Every attempt during the block is rejected anyway (and, for Gmail, can extend it).
_QUOTA_PAUSE = timedelta(minutes=int(os.environ.get("SMTP_QUOTA_PAUSE_MINUTES", "60")))
_quota_lock = threading.Lock()
_quota_blocked_until: datetime | None = None
_auth_error_logged_at: datetime | None = None


def _classify_smtp_error(exc: Exception) -> str:
    text = str(exc).lower()
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return "auth"
    code = getattr(exc, "smtp_code", None)
    if code is None and isinstance(exc, smtplib.SMTPRecipientsRefused):
        codes = [c for c, _ in exc.recipients.values()]
        code = codes[0] if codes else None
    if "5.4.5" in text or "sending limit" in text or (code == 550 and "limit" in text):
        return "quota"
    if isinstance(exc, (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError, TimeoutError,
                        ConnectionError, OSError)) and not isinstance(exc, smtplib.SMTPResponseException):
        return "transient"
    if isinstance(code, int) and 400 <= code < 500:
        return "transient"
    return "permanent"


def _require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise EmailError(
            f"{name} is not set in backend/.env -- see backend/.env.template for the "
            f"Gmail App Password setup steps.",
            kind="config",
        )
    return value


# The LLM cites sources inline as "#3", "#12" -- 1-based positions in `events`,
# same convention the frontend's linkifyReferences()/sourceRefRenderer render
# as clickable jump links (src/pages/Summarizer/ReportGenerator.jsx). Turning
# them into real markdown links here first, before the markdown pass below,
# is what makes the mailed report readable prose instead of raw "**bold**"
# and bare "#3" the way emailer.py used to send it (summary.replace("\n",
# "<br>") only, no markdown rendering at all).
_CITATION_RE = re.compile(r"#(\d+)")


# Any markdown link other than our own "#source-N" citation anchors -- rendered as plain
# "text (url)" so a link can never hide where it points.
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\((?!#source-\d+\))([^)]*)\)")


def _summary_html(summary: str) -> str:
    """The summary is LLM output over scraped article text, and on /send-report it is
    client-supplied verbatim, so it is untrusted: python-markdown passes raw HTML straight
    through, which let a summary carry <img>/<script>/disguised links into a mail sent from the
    organisation's account. '&' and '<' are escaped before the markdown pass (no tag can
    survive; markdown's own syntax doesn't need either), and non-citation links are flattened."""
    safe = summary.replace("&", "&amp;").replace("<", "&lt;")
    safe = _MD_LINK_RE.sub(lambda m: f"{m.group(1)} ({m.group(2)})", safe)
    linked = _CITATION_RE.sub(lambda m: f"[#{m.group(1)}](#source-{m.group(1)})", safe)
    return markdown.markdown(linked, extensions=["sane_lists"])


def _date_label(event: dict) -> str | None:
    """Prefer the article's own wire-style dateline (its real date, resolved with GDELT
    mention/event data -- can be weeks before scraped_at) over `published_time` -- same
    precedence src/pages/Summarizer/ReportGenerator.jsx's eventDateLabel() uses, labeled the
    same way so a reader never mistakes a fallback date for the resolved one.

    `published_time` (summarizer_service.py's _resolve_hit_time -- the same GDELT mention/event
    signals `dateline` itself is resolved from, kept at full precision instead of truncated to a
    date) is what the fallback shows, in full IST -- never scraped_at, which this module's own
    docstring calls out as actively misleading for a publish decision (a pipeline-ingestion
    timestamp, not when the article actually ran)."""
    dateline = (event.get("dateline") or "").strip()
    if dateline:
        return html.escape(dateline)
    published_ist = _to_ist(event.get("published_time"))
    return f"Published {html.escape(published_ist)}" if published_ist else None


def _published_badge(event: dict) -> str:
    """A small ' &middot; published {IST}' suffix, appended after the primary date label only
    when dateline was used as that label -- i.e. only when _date_label's own published_time
    fallback did NOT already show it. Every article reference should carry an IST timestamp
    somewhere: dateline has no time-of-day to offer, so this is what supplies one even when
    dateline is the headline date."""
    if not (event.get("dateline") or "").strip():
        return ""
    published_ist = _to_ist(event.get("published_time"))
    return f" &middot; published {html.escape(published_ist)}" if published_ist else ""


_KIND_LABELS = {"satp": "SATP", "trusted": "Trusted source", "gdelt": "GDELT"}


def _kind_label(item: dict) -> str:
    """The source family of a listed article ('SATP', 'Trusted source', 'GDELT'), '' when the item carries none."""
    return _KIND_LABELS.get(item.get("source_kind") or "", "")


def _sources_html(events: list[dict], empty_text: str) -> str:
    if not events:
        return f'<li style="color:#888;">{empty_text}</li>'
    items = []
    for index, event in enumerate(events, start=1):
        headline = html.escape(event["headline"])
        url = html.escape(event["url"], quote=True)
        source = html.escape(event.get("source") or "unknown source")
        date_label = _date_label(event)
        badge = _published_badge(event)
        meta = f"{source} &middot; {date_label}{badge}" if date_label else f"{source}{badge}"
        if _kind_label(event):
            meta += f" &middot; {_kind_label(event)}"
        snippet = event.get("snippet")
        snippet_html = (
            f'<div style="color:#555; font-size:12.5px; margin-top:3px;">{html.escape(snippet)}</div>'
            if snippet else ""
        )
        items.append(
            f'<li id="source-{index}" style="margin-bottom:12px;">'
            f'<span style="color:#94a3b8; font-size:12px; font-family:monospace;">#{index}</span> '
            f'<a href="{url}" style="color:#2563eb; text-decoration:none; font-weight:600;">{headline}</a>'
            f'<div style="color:#888; font-size:12px; margin-top:2px;">{meta}</div>'
            f"{snippet_html}"
            f"</li>"
        )
    return "".join(items)


def _send(*, to_emails: list[str], subject: str, plain_text: str, html: str) -> None:
    """Shared SMTP delivery -- both send_digest_email and send_report_email
    build their own subject/body around this one connection+auth+send call,
    so there is exactly one place that talks to the SMTP server.

    One message, all recipients on the same "To" line, one SMTP round trip --
    not a loop of one-recipient sends, which would multiply the login/send
    latency by the recipient count and turn one partial failure into a
    half-delivered batch with no single error to report back."""
    global _quota_blocked_until, _auth_error_logged_at
    with _quota_lock:
        blocked_until = _quota_blocked_until
    if blocked_until is not None and datetime.now(timezone.utc) < blocked_until:
        raise EmailError(
            "sending paused: the mail account reached its daily sending limit; retrying after "
            + (_to_ist(blocked_until.isoformat()) or "a while"),
            kind="quota",
        )

    host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    port = int(os.environ.get("SMTP_PORT", "465"))
    user = _require_env("SMTP_USER")
    password = _require_env("SMTP_PASSWORD")

    message = MIMEMultipart("alternative")
    message["Subject"] = subject
    message["From"] = user
    message["To"] = ", ".join(to_emails)
    message.attach(MIMEText(plain_text, "plain"))
    message.attach(MIMEText(html, "html"))

    try:
        with smtplib.SMTP_SSL(host, port, timeout=30) as server:
            server.login(user, password)
            server.sendmail(user, to_emails, message.as_string())
    except Exception as exc:
        kind = _classify_smtp_error(exc)
        now = datetime.now(timezone.utc)
        if kind == "quota":
            with _quota_lock:
                _quota_blocked_until = now + _QUOTA_PAUSE
            logger.error("SMTP daily sending limit reached for %s; pausing all sends until %s",
                         user, _quota_blocked_until.isoformat())
        elif kind == "auth":
            # Logged once an hour, loudly -- it needs a human (rotate/fix the app password).
            if _auth_error_logged_at is None or now - _auth_error_logged_at > timedelta(hours=1):
                _auth_error_logged_at = now
                logger.error("SMTP login rejected for %s -- check SMTP_USER/SMTP_PASSWORD", user)
        logger.exception("failed to send email to %s (subject=%r, kind=%s)", to_emails, subject, kind)
        raise EmailError(str(exc), kind=kind) from exc


def _all_sources_html(all_sources: list[dict]) -> str:
    """Plain link list, not full cards like _sources_html's curated
    sources -- "complete data mode" can carry thousands of rows (the whole
    point of it), so each one gets one line, not a headline+meta+snippet
    block, or the email would be unusably long."""
    items = []
    for source in all_sources:
        headline = html.escape(source.get("headline") or source.get("url") or "")
        url = html.escape(source.get("url") or "", quote=True)
        domain = html.escape(source.get("source") or "")
        published_ist = _to_ist(source.get("published_time"))
        meta_parts = [p for p in (domain, _kind_label(source),
                                  f"published {published_ist}" if published_ist else "") if p]
        meta = f' <span style="color:#999;">&middot; {" &middot; ".join(meta_parts)}</span>' if meta_parts else ""
        items.append(
            f'<li style="margin-bottom:4px;">'
            f'<a href="{url}" style="color:#2563eb; text-decoration:none;">{headline}</a>{meta}'
            f"</li>"
        )
    return "".join(items)


def _also_summarized_html(extra: list[dict], first_number: int) -> str:
    """The articles the summary covers beyond the full source cards above, one compact line
    each, numbered and anchored exactly as the summary cites them (#first_number onwards)."""
    items = []
    for offset, source in enumerate(extra):
        number = first_number + offset
        url = html.escape(source.get("url") or "", quote=True)
        headline = html.escape(source.get("headline") or source.get("url") or "")
        domain = html.escape(source.get("source") or "")
        items.append(
            f'<li id="source-{number}" style="margin-bottom:4px;">'
            f'<span style="color:#94a3b8; font-family:monospace;">#{number}</span> '
            f'<a href="{url}" style="color:#2563eb; text-decoration:none;">{headline}</a>'
            + (f' <span style="color:#888;">({domain}{" &middot; " + _kind_label(source) if _kind_label(source) else ""})</span>' if domain else "")
            + "</li>"
        )
    return "".join(items)


def _report_html(
    *,
    title: str,
    date_label: str,
    summary: str,
    events: list[dict],
    empty_text: str,
    all_sources: list[dict] | None = None,
    summary_sources: list[dict] | None = None,
) -> str:
    # "Complete data mode" appendix -- omitted entirely (not even an empty
    # header) when the caller didn't ask for it or nothing extra was found,
    # so a "current mode" email looks exactly as it always has.
    also_html = ""
    extra = (summary_sources or [])[len(events):]
    if extra:
        also_html = f"""\
  <h3 style="margin-top:24px; margin-bottom:10px; font-size:14px; border-top:1px solid #e5e7eb; padding-top:16px;">
    Also covered by the summary ({len(extra)})
  </h3>
  <ul style="font-size:12.5px; line-height:1.5; padding-left:18px; margin:0; list-style:none;">{_also_summarized_html(extra, len(events) + 1)}</ul>
"""
    appendix_html = ""
    if all_sources:
        appendix_html = f"""\
  <h3 style="margin-top:24px; margin-bottom:10px; font-size:14px; border-top:1px solid #e5e7eb; padding-top:16px;">
    All Sources ({len(all_sources)})
  </h3>
  <ul style="font-size:12.5px; line-height:1.5; padding-left:18px; margin:0;">{_all_sources_html(all_sources)}</ul>
"""
    return f"""\
<div style="font-family: -apple-system, Segoe UI, Arial, sans-serif; max-width: 640px; margin: 0 auto; color: #111; background: #fff;">
  <div style="border-bottom: 3px solid #2563eb; padding-bottom:14px; margin-bottom:20px;">
    <div style="color:#2563eb; font-size:11px; font-weight:700; letter-spacing:0.06em; text-transform:uppercase;">Fortress Intelligence</div>
    <h1 style="margin:6px 0 4px; font-size:22px; line-height:1.3;">{html.escape(title)}</h1>
    <div style="color:#666; font-size:13px;">{html.escape(date_label)}</div>
  </div>
  <div style="line-height:1.6; font-size:14.5px;">{_summary_html(summary)}</div>
  <h3 style="margin-top:28px; margin-bottom:10px; font-size:14px; border-top:1px solid #e5e7eb; padding-top:16px;">
    Sources ({len(events)})
  </h3>
  <ul style="font-size:13px; line-height:1.5; padding-left:18px; margin:0;">{_sources_html(events, empty_text)}</ul>
{also_html}{appendix_html}  <div style="margin-top:28px; padding-top:14px; border-top:1px solid #e5e7eb; color:#999; font-size:11px;">
    Auto-generated by the Fortress news intelligence pipeline.
  </div>
</div>
"""


def send_digest_email(
    *,
    to_emails: list[str],
    keyword: str,
    report_date: str,
    summary: str,
    events: list[dict],
    all_sources: list[dict] | None = None,
    summary_sources: list[dict] | None = None,
) -> None:
    report_date = _day(report_date)
    html_body = _report_html(
        title=f"Daily Digest — {keyword}",
        date_label=report_date,
        summary=summary,
        events=events,
        empty_text="No matching articles found today.",
        all_sources=all_sources,
        summary_sources=summary_sources,
    )
    _send(
        to_emails=to_emails,
        subject=f"Daily Digest: {keyword} — {report_date}",
        plain_text=summary,
        html=html_body,
    )
    logger.info("digest email sent to %s (keyword=%r, date=%s)", to_emails, keyword, report_date)


def send_report_email(
    *,
    to_emails: list[str],
    keyword: str,
    date_from: str,
    date_to: str,
    summary: str,
    events: list[dict],
    all_sources: list[dict] | None = None,
    summary_sources: list[dict] | None = None,
) -> None:
    """A one-off Report Generator result, emailed on request -- same delivery
    mechanism as the daily digest, different (non-recurring) framing so the
    recipient doesn't read it as an automated daily send. `to_emails` can be
    more than one address -- the ad-hoc "Send To" field accepts a
    comma/semicolon-separated batch and everyone gets the same single send."""
    date_range = _day(date_from) if date_from == date_to else f"{_day(date_from)} to {_day(date_to)}"
    html_body = _report_html(
        title=f"Event Summary Report — {keyword}",
        date_label=date_range,
        summary=summary,
        events=events,
        empty_text="No matching articles found.",
        all_sources=all_sources,
        summary_sources=summary_sources,
    )
    _send(
        to_emails=to_emails,
        subject=f"Event Summary Report: {keyword} — {date_range}",
        plain_text=summary,
        html=html_body,
    )
    logger.info("report email sent to %s (keyword=%r, date_from=%s, date_to=%s)", to_emails, keyword, date_from, date_to)


def send_session_alert_email(
    *,
    to_email: str,
    session_name: str,
    window_start: datetime,
    window_end: datetime,
    summary: str,
    events: list[dict],
    timezone_name: str | None = None,
    summary_sources: list[dict] | None = None,
) -> None:
    """One Alert Session's time-window result, sent to exactly ONE recipient per call --
    deliberately NOT one all-recipients-on-one-line send like send_digest_email/
    send_report_email above: Alert Sessions track delivery success/failure independently per
    recipient (alert_session_run_deliveries), which a single shared SMTP call can't produce
    (one failure would either fail the whole batch or silently succeed for everyone). Callers
    call this once per recipient. Reuses the same _report_html/_send internals as the digest;
    nothing about send_digest_email/send_report_email changes."""
    # In the session's own zone: the zone its schedule was set in stays the zone it reports in.
    window_label = (f"{_to_ist(window_start.isoformat(), timezone_name)} – "
                    f"{_to_ist(window_end.isoformat(), timezone_name)}")
    html_body = _report_html(
        title=f"Alert: {session_name}",
        date_label=window_label,
        summary=summary,
        events=events,
        empty_text="No matching articles in this window.",
        summary_sources=summary_sources,
    )
    _send(
        to_emails=[to_email],
        subject=f"Alert: {session_name} — {window_label}",
        plain_text=summary,
        html=html_body,
    )
    logger.info("alert session email sent to %s (session=%r, window=%s..%s)",
                to_email, session_name, window_start, window_end)
