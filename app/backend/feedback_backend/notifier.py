"""Best-effort email notification for new feedback submissions.

Same shape as ``s2grid_backend/service.py``'s alert mailer: read config lazily
at send time (not import time -- see CLAUDE.md's "Import-time config is now
forbidden in child backends"), skip silently when unconfigured, log and swallow
any SMTP failure rather than let it affect the request that triggered it. The
feedback row is already committed to Postgres by the time this runs, so a dead
mail server never costs a submission -- the admin table under Feedback always
has it either way.
"""

from __future__ import annotations

import logging
import os
import smtplib
import socket
from datetime import datetime
from email.message import EmailMessage
from html import escape
from zoneinfo import ZoneInfo

from . import admin_store

logger = logging.getLogger("backend.feedback_notifier")
_INDIA = ZoneInfo("Asia/Kolkata")

_BRAND = "#0f3d5c"
_ACCENT = "#1a6b9a"
_BORDER = "#d7e2ea"
_MUTED = "#5a6b76"
_BG = "#f4f7f9"
_ROW_ALT = "#f8fbfd"


def _smtp_local_hostname() -> str:
    """Hostname used in SMTP EHLO/HELO.

    Outlook/Office365 rejects invalid EHLO domains with
    ``501 5.5.4 Invalid domain name``. On this WSL host ``socket.getfqdn()``
    returns ``IITMP.`` (trailing empty label), which triggers that error even
    when every To/From address is valid. Prefer a real FQDN; fall back to
    ``localhost``.
    """
    raw = (socket.getfqdn() or socket.gethostname() or "").strip().rstrip(".")
    if raw and "." in raw and all(raw.split(".")):
        return raw
    return "localhost"


def _smtp_config() -> dict | None:
    """ALERT_SMTP_* settings plus FEEDBACK_NOTIFY_EMAIL, or None if either is unset.

    Reuses the same Gmail account s2grid_backend's alert mailer sends through
    (see backend/.env) rather than provisioning a second one -- there was no
    reason for feedback notifications to need their own sender identity.
    """
    host = os.environ.get("ALERT_SMTP_HOST")
    to = os.environ.get("FEEDBACK_NOTIFY_EMAIL")
    if not host or not host.strip() or not to or not to.strip():
        return None
    user = os.environ.get("ALERT_SMTP_USER", "")
    return {
        "host": host.strip(),
        "port": int(os.environ.get("ALERT_SMTP_PORT", "587")),
        "user": user,
        "password": os.environ.get("ALERT_SMTP_PASSWORD", ""),
        "from": os.environ.get("ALERT_SMTP_FROM") or user,
        "to": to.strip(),
    }


def _answer_display(entry: dict) -> str:
    value = entry.get("answer")
    if entry.get("score") is not None and entry.get("score_max") is not None:
        label = entry.get("answer") or ""
        return f"{entry['score']}/{entry['score_max']}" + (f" — {label}" if label else "")
    if value is None:
        return ""
    return str(value)


def _format_date(value) -> str:
    if value is None or value == "":
        return "—"
    if hasattr(value, "strftime"):
        # datetime has hour; date does not.
        if hasattr(value, "hour"):
            if isinstance(value, datetime) and value.tzinfo is not None:
                value = value.astimezone(_INDIA)
                return value.strftime("%d/%m/%Y %H:%M IST")
            return value.strftime("%d/%m/%Y %H:%M")
        return value.strftime("%d/%m/%Y")
    text = str(value).strip()
    if not text:
        return "—"
    # A string from the form: 'YYYY-MM-DD[THH:MM...]' -> dd/mm/yyyy [HH:MM], as entered.
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        day = f"{text[8:10]}/{text[5:7]}/{text[0:4]}"
        rest = text[10:].lstrip("T ")[:5]
        return f"{day} {rest}" if rest else day
    return text.replace("T", " ")[:16]


def _meta_pairs(rows: list[tuple[str, object]]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for key, value in rows:
        if value is None or value == "":
            continue
        out.append((str(key), str(value)))
    return out


def _plain_table(pairs: list[tuple[str, str]], answers: list[dict] | None = None) -> str:
    lines = [f"{key}: {value}" for key, value in pairs]
    if answers:
        lines.append("")
        lines.append("Survey answers")
        lines.append("-" * 40)
        current_group = None
        for entry in answers:
            if not isinstance(entry, dict):
                continue
            display = _answer_display(entry)
            if not display:
                continue
            group = (entry.get("group") or "").strip()
            if group and group != current_group:
                current_group = group
                lines.append("")
                lines.append(group)
            label = entry.get("title") or entry.get("prompt") or entry.get("code") or "Answer"
            lines.append(f"  {label}: {display}")
    return "\n".join(lines)


def _html_kv_rows(pairs: list[tuple[str, str]]) -> str:
    chunks = []
    for index, (key, value) in enumerate(pairs):
        bg = _ROW_ALT if index % 2 else "#ffffff"
        chunks.append(
            "<tr>"
            f"<td style='padding:10px 14px;border-bottom:1px solid {_BORDER};"
            f"color:{_MUTED};font-size:13px;width:34%;background:{bg};"
            "font-weight:600;vertical-align:top;'>"
            f"{escape(key)}</td>"
            f"<td style='padding:10px 14px;border-bottom:1px solid {_BORDER};"
            f"color:#1c2b33;font-size:13px;background:{bg};vertical-align:top;"
            "white-space:pre-wrap;'>"
            f"{escape(value)}</td>"
            "</tr>"
        )
    return "".join(chunks)


def _html_answer_rows(answers: list[dict]) -> str:
    chunks = []
    index = 0
    current_group = None
    for entry in answers:
        if not isinstance(entry, dict):
            continue
        display = _answer_display(entry)
        if not display:
            continue
        group = (entry.get("group") or "").strip()
        if group and group != current_group:
            current_group = group
            chunks.append(
                "<tr>"
                f"<td colspan='2' style='padding:12px 14px 6px;background:{_BG};"
                f"color:{_BRAND};font-size:12px;font-weight:700;letter-spacing:0.04em;"
                f"text-transform:uppercase;border-bottom:1px solid {_BORDER};'>"
                f"{escape(group)}</td>"
                "</tr>"
            )
        bg = _ROW_ALT if index % 2 else "#ffffff"
        label = entry.get("title") or entry.get("prompt") or entry.get("code") or "Answer"
        detail = ""
        title = (entry.get("title") or "").strip()
        prompt = (entry.get("prompt") or "").strip()
        if title and prompt and title != prompt:
            detail = (
                f"<div style='color:{_MUTED};font-size:12px;margin-top:3px;'>"
                f"{escape(prompt)}</div>"
            )
        chunks.append(
            "<tr>"
            f"<td style='padding:10px 14px;border-bottom:1px solid {_BORDER};"
            f"color:#1c2b33;font-size:13px;width:48%;background:{bg};vertical-align:top;'>"
            f"<div style='font-weight:600;'>{escape(str(label))}</div>{detail}</td>"
            f"<td style='padding:10px 14px;border-bottom:1px solid {_BORDER};"
            f"color:#1c2b33;font-size:13px;background:{bg};vertical-align:top;"
            "white-space:pre-wrap;'>"
            f"{escape(display)}</td>"
            "</tr>"
        )
        index += 1
    return "".join(chunks)


def _html_email(
    *,
    title: str,
    subtitle: str,
    pairs: list[tuple[str, str]],
    answers: list[dict] | None = None,
    image_cids: list[tuple[str, str]] | None = None,
) -> str:
    """Build the HTML body. ``image_cids`` is ``[(cid, filename), ...]`` for inline pics."""
    answer_rows = _html_answer_rows(answers or [])
    answer_block = ""
    if answer_rows:
        answer_block = (
            f"<h3 style='margin:22px 0 10px;color:{_BRAND};font-size:15px;"
            "font-family:Segoe UI,Arial,sans-serif;'>Survey answers</h3>"
            f"<table role='presentation' width='100%' cellpadding='0' cellspacing='0' "
            f"style='border:1px solid {_BORDER};border-radius:8px;border-collapse:separate;"
            "overflow:hidden;background:#ffffff;'>"
            f"{answer_rows}"
            "</table>"
        )
    image_block = ""
    if image_cids:
        parts = [
            f"<h3 style='margin:22px 0 10px;color:{_BRAND};font-size:15px;"
            "font-family:Segoe UI,Arial,sans-serif;'>Images</h3>"
        ]
        for cid, filename in image_cids:
            parts.append(
                f"<div style='margin:0 0 14px;'>"
                f"<div style='color:{_MUTED};font-size:12px;margin:0 0 6px;'>{escape(filename)}</div>"
                f"<img src='cid:{escape(cid)}' alt='{escape(filename)}' "
                "style='max-width:100%;height:auto;border:1px solid "
                f"{_BORDER};border-radius:6px;display:block;'/>"
                "</div>"
            )
        image_block = "".join(parts)
    has_images = bool(image_cids) or any(k == "Images" for k, _ in pairs)
    footer = (
        "Open Feedback in Fotress SNSF to review the full submission"
        + ("." if has_images else ".")
    )
    if image_cids:
        footer = "Images are included in this email (inline and as attachments)."
    elif has_images:
        footer = (
            "Open Feedback in Fotress SNSF to review the full submission "
            "and any attached images."
        )
    return (
        "<!DOCTYPE html><html><body "
        f"style='margin:0;padding:0;background:{_BG};'>"
        f"<div style='background:{_BG};padding:24px 12px;'>"
        "<table role='presentation' width='100%' cellpadding='0' cellspacing='0'>"
        "<tr><td align='center'>"
        "<table role='presentation' width='640' cellpadding='0' cellspacing='0' "
        "style='max-width:640px;width:100%;background:#ffffff;border-radius:12px;"
        f"border:1px solid {_BORDER};overflow:hidden;"
        "font-family:Segoe UI,Arial,sans-serif;'>"
        f"<tr><td style='background:{_BRAND};padding:18px 22px;'>"
        f"<div style='color:#ffffff;font-size:11px;letter-spacing:0.08em;"
        "text-transform:uppercase;opacity:0.85;'>Fotress SNSF</div>"
        f"<div style='color:#ffffff;font-size:20px;font-weight:700;margin-top:4px;'>"
        f"{escape(title)}</div>"
        f"<div style='color:#d7eaf5;font-size:13px;margin-top:6px;'>{escape(subtitle)}</div>"
        "</td></tr>"
        "<tr><td style='padding:20px 22px 8px;'>"
        f"<h3 style='margin:0 0 10px;color:{_BRAND};font-size:15px;'>Details</h3>"
        f"<table role='presentation' width='100%' cellpadding='0' cellspacing='0' "
        f"style='border:1px solid {_BORDER};border-radius:8px;border-collapse:separate;"
        "overflow:hidden;background:#ffffff;'>"
        f"{_html_kv_rows(pairs)}"
        "</table>"
        f"{answer_block}"
        f"{image_block}"
        f"<p style='margin:18px 0 0;color:{_MUTED};font-size:12px;'>{footer}</p>"
        "</td></tr>"
        f"<tr><td style='padding:12px 22px 18px;color:{_MUTED};font-size:11px;"
        f"border-top:1px solid {_BORDER};'>Automated notification — do not reply to this email."
        "</td></tr>"
        "</table></td></tr></table></div></body></html>"
    )


def _format_feedback_email(row: dict) -> tuple[str, str, str]:
    """Returns (subject, plain body, html body) for one App Survey row."""
    who = row.get("submitted_by_username") or row.get("name") or "unknown"
    subject = f"New Fotress SNSF App Survey from {who}"
    pairs = _meta_pairs([
        ("Submitted by", who),
        ("Page / module", row.get("page") or "(not specified)"),
        ("Reported a problem", "Yes" if row.get("has_issue") else "No"),
        ("Problem description", row.get("issue") if row.get("has_issue") else None),
        (
            "Screenshot",
            "Attached (see the submission in Feedback)" if row.get("has_screenshot") else None,
        ),
    ])
    answers = [entry for entry in (row.get("answers") or []) if isinstance(entry, dict)]
    plain = _plain_table(pairs, answers)
    html = _html_email(
        title="New App Survey",
        subtitle=f"Submitted by {who}",
        pairs=pairs,
        answers=answers,
    )
    return subject, plain, html


def send_feedback_email(row: dict) -> None:
    """Send one notification email for a just-saved App Survey row.

    Blocking (uses smtplib directly) -- callers in async handlers must wrap
    this in ``await asyncio.to_thread(...)``, same as every other DB/SMTP call
    in this backend.
    """
    cfg = _smtp_config()
    if not cfg:
        return
    subject, plain, html = _format_feedback_email(row)
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg["from"]
    msg["To"] = cfg["to"]
    msg.set_content(plain)
    msg.add_alternative(html, subtype="html")
    try:
        with smtplib.SMTP(cfg["host"], cfg["port"], local_hostname=_smtp_local_hostname(), timeout=10) as s:
            s.starttls()
            if cfg["user"]:
                s.login(cfg["user"], cfg["password"])
            s.send_message(msg)
    except Exception as exc:
        logger.warning("feedback notification email failed: %r", exc)


def _customer_subject(item: dict, trigger_type: str) -> str:
    module = item.get("module_name") or "module"
    if trigger_type == "survey_received":
        survey_id = item.get("survey_id")
        suffix = f" #{survey_id}" if survey_id else ""
        return f"App Survey{suffix} received — {module}"
    if trigger_type == "feedback_received":
        return f"Feedback #{item.get('serial_no')} received — {module}"
    return f"Feedback #{item.get('serial_no')} status changed — {module}"


# Keep outbound messages under common provider caps (Gmail ~25 MB).
_EMAIL_IMAGE_TOTAL_MAX = 18 * 1024 * 1024
_EMAIL_IMAGE_EACH_MAX = 7 * 1024 * 1024


def _resolve_email_images(item: dict) -> list[dict]:
    """Image dicts with ``content`` bytes for the mailer."""
    images = [
        img for img in (item.get("images") or [])
        if isinstance(img, dict) and img.get("content")
    ]
    if images:
        return images
    item_id = item.get("id")
    if not item_id:
        return []
    try:
        from .customer_store import load_email_images

        return load_email_images(int(item_id))
    except Exception as exc:
        logger.warning("could not load feedback images for email item=%s: %r", item_id, exc)
        return []


def _pick_email_images(images: list[dict]) -> tuple[list[dict], int]:
    """Drop oversize images so SMTP still accepts the message. Returns (kept, skipped)."""
    kept: list[dict] = []
    skipped = 0
    total = 0
    for img in images:
        data = img.get("content") or b""
        if not data:
            skipped += 1
            continue
        if len(data) > _EMAIL_IMAGE_EACH_MAX or total + len(data) > _EMAIL_IMAGE_TOTAL_MAX:
            skipped += 1
            continue
        kept.append(img)
        total += len(data)
    return kept, skipped


def _image_subtype(content_type: str, filename: str) -> str:
    ctype = (content_type or "").split(";")[0].strip().lower()
    if ctype.startswith("image/"):
        return ctype.split("/", 1)[1] or "png"
    lower = (filename or "").lower()
    if lower.endswith((".jpg", ".jpeg")):
        return "jpeg"
    if lower.endswith(".gif"):
        return "gif"
    if lower.endswith(".webp"):
        return "webp"
    return "png"


def _attach_images_to_message(msg: EmailMessage, images: list[dict]) -> list[tuple[str, str]]:
    """Inline + file-attach images. Returns ``[(cid, filename), ...]`` for HTML."""
    html_part = msg.get_body(("html",))
    cids: list[tuple[str, str]] = []
    for index, img in enumerate(images, start=1):
        data = img.get("content") or b""
        if not data:
            continue
        filename = (img.get("filename") or f"image_{index}.png").strip() or f"image_{index}.png"
        subtype = _image_subtype(img.get("content_type") or "", filename)
        cid = f"feedback_image_{index}"
        if html_part is not None:
            html_part.add_related(
                data,
                maintype="image",
                subtype=subtype,
                cid=cid,
                filename=filename,
            )
        msg.add_attachment(
            data,
            maintype="image",
            subtype=subtype,
            filename=filename,
        )
        cids.append((cid, filename))
    return cids


def _customer_pairs(item: dict, trigger_type: str, *, image_note: str | None = None) -> list[tuple[str, str]]:
    from .customer_store import _default_dev_status

    status_line = item.get("development_status") or _default_dev_status()
    old_status = item.get("old_status")
    rows: list[tuple[str, object]] = [
        ("Type", "App Survey" if trigger_type == "survey_received" or item.get("kind") == "app_survey" else "Feedback"),
        ("Module", item.get("module_name")),
        ("Feedback #", item.get("serial_no")),
        ("Survey ID", item.get("survey_id")),
        ("Given by", item.get("given_by") or "Not specified"),
        ("Action owner", item.get("action_by_owner") or "Not specified"),
        ("Priority", item.get("priority")),
        ("Date", _format_date(item.get("feedback_date"))),
    ]
    if old_status:
        rows.append(("Previous status", old_status))
    if trigger_type != "survey_received":
        rows.append(("Status", status_line))
    if image_note:
        rows.append(("Images", image_note))
    description = (item.get("description") or "").strip()
    if description:
        rows.append(("Issue / description", description))
    elif trigger_type == "survey_received":
        rows.append(("Issue / description", "(survey only — no issue text)"))
    return _meta_pairs(rows)


def send_customer_feedback_email(item: dict, trigger_type: str, triggered_by_id: int | None) -> None:
    """Send and log one module-routed customer-feedback notification."""
    module_id = int(item["module_id"])
    subject = _customer_subject(item, trigger_type)
    cfg = admin_store.email_context(module_id, trigger_type, item.get("action_by_owner"))
    to_emails = list(cfg["to_emails"]) if cfg else []
    cc_emails = list(cfg["cc_emails"]) if cfg else []
    if not cfg or not to_emails:
        admin_store.log_email(
            trigger_type=trigger_type,
            module_id=module_id,
            item_id=item.get("id"),
            subject=subject,
            to_emails=to_emails,
            cc_emails=cc_emails,
            status="skipped",
            error="No enabled email route or To recipient",
            triggered_by_id=triggered_by_id,
        )
        return

    images, skipped = _pick_email_images(_resolve_email_images(item))
    claimed = int(item.get("image_count") or 0) or len(item.get("images") or [])
    if images and skipped:
        image_note = f"{len(images)} included in this email ({skipped} skipped — too large)"
    elif images:
        image_note = f"{len(images)} included in this email"
    elif claimed or skipped:
        image_note = "Could not attach (file missing or too large) — view in Feedback"
    else:
        image_note = None

    pairs = _customer_pairs(item, trigger_type, image_note=image_note)
    answers = [entry for entry in (item.get("answers") or []) if isinstance(entry, dict)]
    # Build HTML first without CIDs, then rebuild after we know attachment names.
    # We attach after creating the message so related parts hang off the HTML part.
    title = (
        "New App Survey"
        if trigger_type == "survey_received"
        else ("New feedback" if trigger_type == "feedback_received" else "Feedback status update")
    )
    subtitle = (
        f"{item.get('module_name') or 'Module'}"
        + (f" · Feedback #{item.get('serial_no')}" if item.get("serial_no") else "")
        + (f" · Survey #{item.get('survey_id')}" if item.get("survey_id") else "")
    )
    # Provisional CIDs matching _attach_images_to_message naming.
    provisional_cids = [
        (f"feedback_image_{i}", (img.get("filename") or f"image_{i}.png"))
        for i, img in enumerate(images, start=1)
    ]
    plain = _plain_table(pairs, answers)
    if images:
        plain += "\n\nImages attached to this email:\n" + "\n".join(
            f"- {name}" for _cid, name in provisional_cids
        )
    html = _html_email(
        title=title,
        subtitle=subtitle,
        pairs=pairs,
        answers=answers,
        image_cids=provisional_cids or None,
    )
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg["from_email"] or cfg["smtp_username"]
    msg["To"] = ", ".join(to_emails)
    if cc_emails:
        msg["Cc"] = ", ".join(cc_emails)
    msg.set_content(plain)
    msg.add_alternative(html, subtype="html")
    if images:
        _attach_images_to_message(msg, images)
    send_status = "sent"
    error = None
    try:
        with smtplib.SMTP(
            cfg["smtp_host"],
            int(cfg["smtp_port"]),
            local_hostname=_smtp_local_hostname(),
            timeout=30,
        ) as smtp:
            if cfg["use_tls"]:
                smtp.starttls()
            if cfg["smtp_username"]:
                smtp.login(cfg["smtp_username"], cfg["smtp_password"])
            smtp.send_message(msg)
    except Exception as exc:
        send_status = "failed"
        error = str(exc)[:2000]
        logger.warning("customer feedback notification failed: %r", exc)
    admin_store.log_email(
        trigger_type=trigger_type,
        module_id=module_id,
        item_id=item.get("id"),
        subject=subject,
        to_emails=to_emails,
        cc_emails=cc_emails,
        status=send_status,
        error=error,
        triggered_by_id=triggered_by_id,
    )
