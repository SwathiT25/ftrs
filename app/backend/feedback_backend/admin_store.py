"""Admin storage for feedback email routing, audit events, and delivery logs."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from datetime import date, datetime

import psycopg2.extras
from cryptography.fernet import Fernet, InvalidToken

from .store import connection

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _cursor(conn):
    return conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)


def _iso(value):
    return value.isoformat() if isinstance(value, (date, datetime)) else value


def _json_default(value):
    converted = _iso(value)
    if converted is value:
        raise TypeError(f"Cannot serialize {type(value).__name__}")
    return converted


def _user_name(user: dict) -> str:
    return (user.get("username") or user.get("full_name") or "unknown").strip()


def _password_cipher() -> Fernet:
    secret = (
        os.environ.get("FEEDBACK_SMTP_ENCRYPTION_KEY")
        or os.environ.get("AUTH_JWT_SECRET")
        or ""
    )
    if not secret:
        raise ValueError("Set FEEDBACK_SMTP_ENCRYPTION_KEY or AUTH_JWT_SECRET before saving an SMTP password")
    key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode("utf-8")).digest())
    return Fernet(key)


def _encrypt_password(password: str) -> bytes:
    return _password_cipher().encrypt(password.encode("utf-8"))


def _decrypt_password(value) -> str:
    if not value:
        return os.environ.get("FEEDBACK_SMTP_PASSWORD", "")
    raw = bytes(value)
    try:
        return _password_cipher().decrypt(raw).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Stored SMTP password cannot be decrypted; enter and save it again") from exc


def validate_emails(values: list[str] | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in values or []:
        email = str(raw).strip().lower()
        if not email:
            continue
        if not _EMAIL_RE.fullmatch(email):
            raise ValueError(f"Invalid email address: {raw}")
        if email not in seen:
            seen.add(email)
            out.append(email)
    return out


def audit(
    cur,
    user: dict,
    action: str,
    entity_type: str,
    entity_id: int | None = None,
    module_id: int | None = None,
    details: dict | None = None,
) -> None:
    cur.execute(
        """
        INSERT INTO feedback_audit_log
            (actor_user_id, actor_username, action, entity_type, entity_id, module_id, details)
        VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)
        """,
        (
            user.get("id"),
            _user_name(user),
            action,
            entity_type,
            entity_id,
            module_id,
            json.dumps(details or {}, default=_json_default),
        ),
    )


def get_email_management() -> dict:
    with connection() as conn, _cursor(conn) as cur:
        cur.execute(
            """
            SELECT enabled, smtp_host, smtp_port, smtp_username, from_email,
                   use_tls, updated_at,
                   (smtp_password_encrypted IS NOT NULL) AS stored_password_configured
            FROM feedback_email_settings WHERE id = 1
            """
        )
        settings = dict(cur.fetchone())
        settings["updated_at"] = _iso(settings["updated_at"])
        settings["password_configured"] = (
            bool(settings.pop("stored_password_configured"))
            or bool(os.environ.get("FEEDBACK_SMTP_PASSWORD"))
        )
        cur.execute(
            """
            SELECT r.module_id, m.name AS module_name,
                   NULLIF(btrim(r.lead_name), '') AS lead_name,
                   r.to_emails, r.cc_emails,
                   r.notify_on_new, r.notify_on_status, r.enabled, r.updated_at
            FROM feedback_email_routes r
            JOIN feedback_modules m ON m.id = r.module_id
            ORDER BY lower(m.name)
            """
        )
        routes = []
        for row in cur.fetchall():
            item = dict(row)
            item["updated_at"] = _iso(item["updated_at"])
            item["to_emails"] = list(item["to_emails"] or [])
            item["cc_emails"] = list(item["cc_emails"] or [])
            routes.append(item)
        return {"settings": settings, "routes": routes}


def save_email_settings(user: dict, data: dict) -> dict:
    host = (data.get("smtp_host") or "").strip()
    username = (data.get("smtp_username") or "").strip()
    from_email = (data.get("from_email") or "").strip()
    if not host:
        raise ValueError("SMTP host is required")
    if username:
        validate_emails([username])
    if from_email:
        validate_emails([from_email])
    port = int(data.get("smtp_port") or 587)
    if not 1 <= port <= 65535:
        raise ValueError("SMTP port must be between 1 and 65535")
    password = str(data.get("smtp_password") or "")
    encrypted_password = _encrypt_password(password) if password else None
    with connection() as conn, _cursor(conn) as cur:
        cur.execute(
            """
            UPDATE feedback_email_settings
            SET enabled = %s, smtp_host = %s, smtp_port = %s, smtp_username = %s,
                smtp_password_encrypted = COALESCE(%s, smtp_password_encrypted),
                from_email = %s, use_tls = %s, updated_by_id = %s, updated_at = now()
            WHERE id = 1
            RETURNING enabled, smtp_host, smtp_port, smtp_username, from_email, use_tls,
                      updated_at, (smtp_password_encrypted IS NOT NULL) AS stored_password_configured
            """,
            (
                bool(data.get("enabled", True)),
                host,
                port,
                username,
                encrypted_password,
                from_email,
                bool(data.get("use_tls", True)),
                user["id"],
            ),
        )
        row = dict(cur.fetchone())
        audit(cur, user, "email_settings.updated", "email_settings", 1, details={
            **{key: value for key, value in row.items() if key not in ("updated_at", "stored_password_configured")},
            "password_changed": bool(password),
        })
        row["updated_at"] = _iso(row["updated_at"])
        row["password_configured"] = (
            bool(row.pop("stored_password_configured"))
            or bool(os.environ.get("FEEDBACK_SMTP_PASSWORD"))
        )
        return row


def _sync_module_action_owners(cur, module_id: int, lead_name: str, previous_lead: str | None) -> None:
    """Point a module's feedback at the leader saved in its email route.

    Rows with no owner, and rows still carrying the previous leader, follow the
    new name. A different owner chosen on a row is left as it is.
    """
    owner = lead_name.strip() or None
    previous = (previous_lead or "").strip()
    cur.execute(
        """
        UPDATE feedback_items
        SET action_by_owner = %s, updated_at = now()
        WHERE module_id = %s
          AND deleted_at IS NULL
          AND (
            action_by_owner IS NULL
            OR btrim(action_by_owner) = ''
            OR (%s <> '' AND lower(btrim(action_by_owner)) = lower(%s))
          )
        """,
        (owner, module_id, previous, previous),
    )
    cur.execute(
        """
        UPDATE feedback_batches b
        SET action_by_owner = i.action_by_owner, updated_at = now()
        FROM feedback_items i
        WHERE i.batch_id = b.id
          AND i.serial_no = b.serial_no
          AND i.module_id = %s
          AND i.deleted_at IS NULL
        """,
        (module_id,),
    )


def save_email_route(user: dict, module_id: int, data: dict) -> dict:
    to_emails = validate_emails(data.get("to_emails"))
    cc_emails = validate_emails(data.get("cc_emails"))
    lead_name = str(data.get("lead_name") or "").strip()
    if len(lead_name) > 200:
        raise ValueError("Leader name must be 200 characters or fewer")
    with connection() as conn, _cursor(conn) as cur:
        cur.execute("SELECT id FROM feedback_modules WHERE id = %s", (module_id,))
        if not cur.fetchone():
            raise LookupError("Module not found")
        cur.execute(
            """
            SELECT NULLIF(btrim(lead_name), '') AS lead_name
            FROM feedback_email_routes
            WHERE module_id = %s
            """,
            (module_id,),
        )
        previous = cur.fetchone()
        cur.execute(
            """
            INSERT INTO feedback_email_routes
                (module_id, lead_user_id, lead_name, to_emails, cc_emails, notify_on_new,
                 notify_on_status, enabled, updated_by_id)
            VALUES (%s, NULL, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (module_id) DO UPDATE SET
                lead_user_id = NULL,
                lead_name = EXCLUDED.lead_name,
                to_emails = EXCLUDED.to_emails,
                cc_emails = EXCLUDED.cc_emails,
                notify_on_new = EXCLUDED.notify_on_new,
                notify_on_status = EXCLUDED.notify_on_status,
                enabled = EXCLUDED.enabled,
                updated_by_id = EXCLUDED.updated_by_id,
                updated_at = now()
            RETURNING module_id
            """,
            (
                module_id,
                lead_name,
                to_emails,
                cc_emails,
                bool(data.get("notify_on_new", True)),
                bool(data.get("notify_on_status", True)),
                bool(data.get("enabled", True)),
                user["id"],
            ),
        )
        _sync_module_action_owners(cur, module_id, lead_name, previous["lead_name"] if previous else "")
        audit(cur, user, "email_route.updated", "module", module_id, module_id, {
            "lead_name": lead_name,
            "to_emails": to_emails,
            "cc_emails": cc_emails,
            "notify_on_new": bool(data.get("notify_on_new", True)),
            "notify_on_status": bool(data.get("notify_on_status", True)),
            "enabled": bool(data.get("enabled", True)),
        })
    return next(route for route in get_email_management()["routes"] if route["module_id"] == module_id)


def delete_email_route(user: dict, module_id: int) -> None:
    with connection() as conn, _cursor(conn) as cur:
        cur.execute(
            """
            DELETE FROM feedback_email_routes
            WHERE module_id = %s
            RETURNING lead_name, to_emails, cc_emails, notify_on_new,
                      notify_on_status, enabled
            """,
            (module_id,),
        )
        deleted = cur.fetchone()
        if not deleted:
            raise LookupError("Module email route not found")
        audit(cur, user, "email_route.deleted", "module", module_id, module_id, dict(deleted))


def _owner_recipients(cur, module_id: int, owner_name: str | None):
    """To and CC saved against the leader name chosen as action owner."""
    owner = (owner_name or "").strip()
    if not owner:
        return None
    cur.execute(
        """
        SELECT to_emails, cc_emails
        FROM feedback_email_routes
        WHERE enabled = true
          AND btrim(lead_name) <> ''
          AND lower(btrim(lead_name)) = lower(%s)
        ORDER BY (module_id = %s) DESC, module_id
        LIMIT 1
        """,
        (owner, module_id),
    )
    return cur.fetchone()


def email_context(module_id: int, trigger_type: str, owner_name: str | None = None) -> dict | None:
    # App Survey uses the same "new submission" route flag as feedback.
    flag = (
        "notify_on_new"
        if trigger_type in ("feedback_received", "survey_received")
        else "notify_on_status"
    )
    with connection() as conn, _cursor(conn) as cur:
        cur.execute(
            f"""
            SELECT s.enabled AS smtp_enabled, s.smtp_host, s.smtp_port, s.smtp_username,
                   s.from_email, s.use_tls, s.smtp_password_encrypted,
                   r.to_emails, r.cc_emails
            FROM feedback_email_routes r
            CROSS JOIN feedback_email_settings s
            WHERE r.module_id = %s AND r.enabled = true AND r.{flag} = true AND s.id = 1
            """,
            (module_id,),
        )
        row = cur.fetchone()
        if not row or not row["smtp_enabled"]:
            return None
        data = dict(row)
        owner = _owner_recipients(cur, module_id, owner_name)
        if owner:
            data["to_emails"] = list(owner["to_emails"] or [])
            data["cc_emails"] = list(owner["cc_emails"] or [])
        data["to_emails"] = validate_emails(data["to_emails"] or [])
        data["cc_emails"] = validate_emails(data["cc_emails"] or [])
        data["smtp_password"] = _decrypt_password(data.pop("smtp_password_encrypted", None))
        return data


def log_email(
    *,
    trigger_type: str,
    module_id: int | None,
    item_id: int | None,
    subject: str,
    to_emails: list[str],
    cc_emails: list[str],
    status: str,
    error: str | None,
    triggered_by_id: int | None,
) -> None:
    with connection() as conn, _cursor(conn) as cur:
        cur.execute(
            """
            INSERT INTO feedback_email_log
                (trigger_type, module_id, item_id, subject, to_emails, cc_emails,
                 delivery_status, error_message, triggered_by_id, sent_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s,
                    CASE WHEN %s = 'sent' THEN now() ELSE NULL END)
            """,
            (
                trigger_type, module_id, item_id, subject, to_emails, cc_emails,
                status, error, triggered_by_id, status,
            ),
        )


def _parse_ids(raw) -> list[int] | None:
    if raw is None or raw == "":
        return None
    parts = raw if isinstance(raw, (list, tuple)) else re.split(r"[,;\s]+", str(raw).strip())
    ids: list[int] = []
    seen: set[int] = set()
    for part in parts:
        text = str(part).strip()
        if not text:
            continue
        try:
            value = int(text)
        except ValueError as exc:
            raise ValueError("IDs must be integers") from exc
        if value <= 0 or value in seen:
            continue
        seen.add(value)
        ids.append(value)
        if len(ids) >= 200:
            break
    return ids or None


_SERIAL_SQL = (
    "COALESCE("
    " fi.serial_no,"
    " CASE WHEN a.details->>'serial_no' ~ '^[0-9]+$' THEN (a.details->>'serial_no')::int END,"
    " CASE WHEN a.details->'record'->>'serial_no' ~ '^[0-9]+$' THEN (a.details->'record'->>'serial_no')::int END"
    ")"
)


def _page(cur, select_sql: str, count_sql: str, params: list, page: int, page_size: int) -> dict:
    size = max(1, min(int(page_size), 100))
    number = max(1, int(page))
    cur.execute(count_sql, params)
    total = int(cur.fetchone()["n"])
    pages = max(1, (total + size - 1) // size)
    number = min(number, pages)
    cur.execute(select_sql + " LIMIT %s OFFSET %s", [*params, size, (number - 1) * size])
    rows = []
    for row in cur.fetchall():
        item = dict(row)
        item["created_at"] = _iso(item.get("created_at"))
        if "sent_at" in item:
            item["sent_at"] = _iso(item.get("sent_at"))
        rows.append(item)
    return {"items": rows, "total": total, "page": number, "page_size": size, "pages": pages}


def list_audit_logs(*, action="", module_id=None, search="", item_ids=None, date_from=None, date_to=None, page=1, page_size=25) -> dict:
    where = ["1=1"]
    params: list = []
    if action:
        where.append("a.action = %s")
        params.append(action)
    if module_id:
        where.append("a.module_id = %s")
        params.append(module_id)
    selected_ids = _parse_ids(item_ids)
    if selected_ids:
        texts = [str(value) for value in selected_ids]
        where.append(
            f"({_SERIAL_SQL} = ANY(%s)"
            " OR a.details->>'serial_no' = ANY(%s)"
            " OR a.details->'record'->>'serial_no' = ANY(%s))"
        )
        params.extend([selected_ids, texts, texts])
    if search:
        where.append("(a.actor_username ILIKE %s OR a.entity_type ILIKE %s OR a.details::text ILIKE %s)")
        params.extend([f"%{search}%", f"%{search}%", f"%{search}%"])
    if date_from:
        where.append("a.created_at::date >= %s")
        params.append(date_from)
    if date_to:
        where.append("a.created_at::date <= %s")
        params.append(date_to)
    base = (
        " FROM feedback_audit_log a"
        " LEFT JOIN feedback_modules m ON m.id = a.module_id"
        " LEFT JOIN feedback_items fi ON a.entity_type = 'feedback_item' AND fi.id = a.entity_id"
        f" WHERE {' AND '.join(where)}"
    )
    order = (
        f" ORDER BY {_SERIAL_SQL} ASC NULLS LAST, a.created_at ASC"
        if selected_ids else
        " ORDER BY a.created_at DESC"
    )
    select = (
        f"SELECT a.*, m.name AS module_name, {_SERIAL_SQL} AS serial_no,"
        " (fi.deleted_at IS NOT NULL) AS is_deleted"
        + base + order
    )
    with connection() as conn, _cursor(conn) as cur:
        return _page(cur, select, "SELECT COUNT(*) AS n" + base, params, page, page_size)


def list_email_logs(*, status="", trigger_type="", module_id=None, search="", item_ids=None, date_from=None, date_to=None, page=1, page_size=25) -> dict:
    where = ["1=1"]
    params: list = []
    if status:
        where.append("e.delivery_status = %s")
        params.append(status)
    if trigger_type:
        where.append("e.trigger_type = %s")
        params.append(trigger_type)
    if module_id:
        where.append("e.module_id = %s")
        params.append(module_id)
    selected_ids = _parse_ids(item_ids)
    if selected_ids:
        where.append("fi.serial_no = ANY(%s)")
        params.append(selected_ids)
    if search:
        where.append("(e.subject ILIKE %s OR array_to_string(e.to_emails, ',') ILIKE %s OR array_to_string(e.cc_emails, ',') ILIKE %s)")
        params.extend([f"%{search}%", f"%{search}%", f"%{search}%"])
    if date_from:
        where.append("e.created_at::date >= %s")
        params.append(date_from)
    if date_to:
        where.append("e.created_at::date <= %s")
        params.append(date_to)
    base = (
        " FROM feedback_email_log e"
        " LEFT JOIN feedback_modules m ON m.id = e.module_id"
        " LEFT JOIN feedback_items fi ON fi.id = e.item_id"
        f" WHERE {' AND '.join(where)}"
    )
    order = (
        " ORDER BY fi.serial_no ASC NULLS LAST, e.created_at ASC"
        if selected_ids else
        " ORDER BY e.created_at DESC"
    )
    select = "SELECT e.*, m.name AS module_name, fi.serial_no" + base + order
    with connection() as conn, _cursor(conn) as cur:
        return _page(cur, select, "SELECT COUNT(*) AS n" + base, params, page, page_size)
