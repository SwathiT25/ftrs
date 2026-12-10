"""Postgres store for customer feedback: modules, batches, and observations.

The signed-in account always comes from the caller (the token's ``app_users``
row). Nothing here trusts a user id sent by the browser.
"""

from __future__ import annotations

import json
import logging
import os
import re
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg2
import psycopg2.extras
from psycopg2 import errorcodes

from . import admin_store
from .access import has_full_feedback_access
from .store import connection

_INDIA_TZ = ZoneInfo("Asia/Kolkata")

logger = logging.getLogger("backend.feedback_customer")

PRIORITIES = ("Critical", "High", "Medium", "Low")
ITEM_SOURCES = ("feedback", "app_survey", "meeting_notes")
SURVEY_SOURCES = frozenset({"app_survey"})
MEETING_NOTE_SOURCE = "meeting_notes"
# Older App Survey writes used these; still accepted on read/normalize, stored as app_survey.
_LEGACY_SURVEY_SOURCES = frozenset({"improvement", "shortcomings", "app_survy"})
COMMON_MODULE_NAME = "Common Functionality"
# Seed / fallback order when the statuses table is empty (migration seeds these).
# Live installs read the active catalogue; first-by-sort_order is the create/mail default.
DEFAULT_DEV_STATUSES = (
    "Open",
    "Clarification Required",
    "In Progress",
    "Testing",
    "Released",
    "Closed",
    "On Hold",
    "Not in Scope",
)
# Kept for callers/tests that still import the old name.
DEV_STATUSES = DEFAULT_DEV_STATUSES
DEV_STATUS_ALIASES = {
    "Not Started": "Open",
    "Development": "In Progress",
    "Internal Testing": "Testing",
    "Completed": "Closed",
    "Out of Scope": "Not in Scope",
}
DEFAULT_CLOSED_DEV = {"Released", "Closed", "Not in Scope"}
DEFAULT_AGING_STATUSES = {"Open", "In Progress", "Testing"}
CLOSED_DEV = DEFAULT_CLOSED_DEV
AGING_STATUSES = DEFAULT_AGING_STATUSES
MAX_IMAGES = 20
MAX_IMAGE_BYTES = 8 * 1024 * 1024
_SERIAL_LOCK = 88442201

_UPLOAD_DIR = Path(__file__).resolve().parent / "uploads" / "feedback"
# backend/data is the directory the container mounts from the host. Files
# written next to this module disappear when that container is replaced.
_DATA_UPLOAD_DIR = Path(__file__).resolve().parents[1] / "data" / "feedback_uploads"

# Question prompts that were stored in front of the observation text.
_PROMPT_PREFIX = re.compile(
    r"^(?:\[What would you improve or add\]|Suggested improvements:)\s*",
    re.IGNORECASE,
)

_SORT_SQL = {
    "id": "i.id",
    "serial_no": "i.serial_no",
    "module": "LOWER(COALESCE(m.name, ''))",
    "date": "COALESCE(i.feedback_date, i.submitted_at::date, i.created_at::date)",
    "deadline": "i.deadline_date",
    "raised_by": "LOWER(COALESCE(i.given_by, ''))",
    "priority": (
        "CASE i.priority "
        "WHEN 'Critical' THEN 1 WHEN 'High' THEN 2 "
        "WHEN 'Medium' THEN 3 WHEN 'Low' THEN 4 ELSE 5 END"
    ),
    "source": "LOWER(COALESCE(i.source, 'feedback'))",
    "status": "LOWER(COALESCE(i.development_status, 'Open'))",
}


class FeedbackError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


# Flat survey fields formerly on feedback_items; answers now live in
# feedback_question_answers. Kept as API keys so older UI paths still work.
_SURVEY_TEXT_CODES = (
    "ease_of_use",
    "satisfaction",
    "found_information",
    "improvements",
    "good_features",
    "shortcomings",
)
_SURVEY_SCORE_CODES = (
    "source_diversity",
    "source_attribution",
    "factuality",
    "event_actor_accuracy",
    "timeliness",
    "consistency",
    "bias_flagging",
    "structure_clarity",
    "completeness_depth",
    "confidence_calibration",
)


def _survey_flat_from_answers(custom_answers: list | None) -> dict:
    """Rebuild the old flat survey keys from catalogue answer rows."""
    out = {code: "" for code in _SURVEY_TEXT_CODES}
    out.update({code: None for code in _SURVEY_SCORE_CODES})
    for answer in custom_answers or []:
        code = (answer.get("code") or "").strip()
        if not code:
            continue
        if code in _SURVEY_TEXT_CODES:
            out[code] = str(answer.get("answer") or "").strip()
        elif code in _SURVEY_SCORE_CODES:
            score = answer.get("score")
            if score is not None:
                try:
                    out[code] = int(score)
                except (TypeError, ValueError):
                    out[code] = None
    return out


def _display_name(full_name: str | None, username: str | None) -> str | None:
    text = (full_name or "").strip()
    if text:
        return text
    text = (username or "").strip()
    return text or None


def account_name(user: dict) -> str:
    return _display_name(user.get("full_name"), user.get("username")) or "User"


def _is_admin(user: dict) -> bool:
    """Platform admins, and the one account allowed to use every Feedback screen."""
    return user.get("role") == "admin" or has_full_feedback_access(user)


def clean_description(text: str | None) -> str:
    """Drop a leading survey prompt so the cell is only the observation."""
    value = (text or "").strip()
    previous = None
    while value and value != previous:
        previous = value
        value = _PROMPT_PREFIX.sub("", value, count=1).strip()
    return value


def normalize_dev_status(value: str | None) -> str:
    raw = (value or "").strip()
    if not raw:
        return DEFAULT_DEV_STATUSES[0]
    return DEV_STATUS_ALIASES.get(raw, raw)


def _status_catalogue(cur=None) -> list[dict]:
    """Active development statuses from the master table (sort_order, name)."""
    def _load(cursor) -> list[dict]:
        cursor.execute(
            """
            SELECT id, name, description, status, is_closed, counts_toward_aging,
                   deadline_mandatory, resolution_remarks_required,
                   applies_to_feedback, applies_to_rtm,
                   auto_after_hours, auto_next_status_id, auto_developer_remarks,
                   sort_order, created_at, updated_at
            FROM feedback_statuses
            WHERE status <> 'archived'
            ORDER BY sort_order, name
            """
        )
        return [_status_out(row) for row in cursor.fetchall()]

    if cur is not None:
        return _load(cur)
    with connection() as conn, _cursor(conn) as cursor:
        return _load(cursor)


def _default_dev_status(cur=None) -> str:
    """Initial development status for new feedback from the statuses master.

    Prefers an active row named ``Open``; otherwise the first active row by
    ``sort_order`` (so renaming/reordering the catalogue drives create + mail).
    """
    names = _active_status_names(cur)
    if "Open" in names:
        return "Open"
    return names[0] if names else DEFAULT_DEV_STATUSES[0]


def _active_status_names(cur=None) -> list[str]:
    names = [row["name"] for row in _status_catalogue(cur)]
    return names or list(DEFAULT_DEV_STATUSES)


def _known_status_names(cur=None) -> list[str]:
    """All status names (active + archived) for filter validation."""
    def _load(cursor) -> list[str]:
        cursor.execute(
            "SELECT name FROM feedback_statuses ORDER BY sort_order, name"
        )
        return [row["name"] for row in cursor.fetchall()]

    if cur is not None:
        names = _load(cur)
    else:
        with connection() as conn, _cursor(conn) as cursor:
            names = _load(cursor)
    return names or list(DEFAULT_DEV_STATUSES)


def _closed_status_names(cur=None) -> set[str]:
    rows = _status_catalogue(cur)
    if not rows:
        return set(DEFAULT_CLOSED_DEV)
    return {row["name"] for row in rows if row.get("is_closed")}


def _aging_status_names(cur=None) -> set[str]:
    rows = _status_catalogue(cur)
    if not rows:
        return set(DEFAULT_AGING_STATUSES)
    return {row["name"] for row in rows if row.get("counts_toward_aging")}


def _validate_dev_status(value: str | None, cur=None) -> str:
    normalized = normalize_dev_status(value)
    allowed = _active_status_names(cur)
    if normalized not in allowed:
        raise FeedbackError(400, f"development_status must be one of: {', '.join(allowed)}")
    return normalized


def india_today() -> date:
    """Calendar date in India (GMT+5:30), matching the Feedback UI clock."""
    return datetime.now(_INDIA_TZ).date()


def _parse_date(raw, *, required: bool = False) -> date | None:
    if raw is None or raw == "":
        if required:
            raise FeedbackError(400, "Invalid date")
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    text = str(raw).strip()[:10]
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise FeedbackError(400, "Invalid date") from exc


def _reject_future_entry_date(value: date | None, *, label: str = "Date") -> date | None:
    """Entry / meeting dates may be today or earlier, never a future calendar day."""
    if value is None:
        return None
    today = india_today()
    if value > today:
        raise FeedbackError(400, f"{label} cannot be in the future")
    return value


def _iso(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _aging_days(submitted) -> int | None:
    if not submitted:
        return None
    if isinstance(submitted, datetime):
        naive = submitted.astimezone(timezone.utc).replace(tzinfo=None) if submitted.tzinfo else submitted
    else:
        return None
    return max(0, (datetime.now(timezone.utc).replace(tzinfo=None) - naive).days)


def _cursor(conn):
    return conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)


def list_modules(*, include_archived: bool = False) -> list[dict]:
    with connection() as conn, _cursor(conn) as cur:
        sql = """
            SELECT id, name, description, status, created_at, updated_at
            FROM feedback_modules
        """
        if not include_archived:
            sql += " WHERE status <> 'archived'"
        sql += " ORDER BY name"
        cur.execute(sql)
        return [_module_out(row) for row in cur.fetchall()]


def _module_out(row) -> dict:
    return {
        "id": int(row["id"]),
        "name": row["name"],
        "description": row["description"] or "",
        "status": row["status"],
        "created_at": _iso(row["created_at"]),
        "updated_at": _iso(row["updated_at"]),
    }


def create_module(user: dict, name: str, description: str, status: str) -> dict:
    cleaned = (name or "").strip()
    if not cleaned:
        raise FeedbackError(400, "Module name is required")
    if len(cleaned) > 200:
        raise FeedbackError(400, "Module name must be at most 200 characters")
    status = (status or "active").strip()
    if status not in ("active", "archived"):
        raise FeedbackError(400, "Status must be active or archived")
    try:
        with connection() as conn, _cursor(conn) as cur:
            cur.execute(
                """
                INSERT INTO feedback_modules (name, description, status, created_by_id)
                VALUES (%s, %s, %s, %s)
                RETURNING id, name, description, status, created_at, updated_at
                """,
                (cleaned, (description or "").strip(), status, user["id"]),
            )
            row = cur.fetchone()
            admin_store.audit(cur, user, "module.created", "module", int(row["id"]), int(row["id"]), {
                "name": row["name"], "description": row["description"], "status": row["status"],
            })
            return _module_out(row)
    except psycopg2.Error as exc:
        if exc.pgcode == errorcodes.UNIQUE_VIOLATION:
            raise FeedbackError(400, "Module name must be unique") from exc
        raise


def update_module(user: dict, module_id: int, name: str | None, description: str | None, status: str | None) -> dict:
    sets = []
    params: list = []
    if name is not None:
        cleaned = name.strip()
        if not cleaned:
            raise FeedbackError(400, "Module name is required")
        if len(cleaned) > 200:
            raise FeedbackError(400, "Module name must be at most 200 characters")
        sets.append("name = %s")
        params.append(cleaned)
    if description is not None:
        sets.append("description = %s")
        params.append(description.strip())
    if status is not None:
        if status not in ("active", "archived"):
            raise FeedbackError(400, "Status must be active or archived")
        sets.append("status = %s")
        params.append(status)
    if not sets:
        raise FeedbackError(400, "Nothing to update")
    sets.append("updated_at = now()")
    params.append(module_id)
    try:
        with connection() as conn, _cursor(conn) as cur:
            cur.execute(
                f"""
                UPDATE feedback_modules
                SET {", ".join(sets)}
                WHERE id = %s
                RETURNING id, name, description, status, created_at, updated_at
                """,
                params,
            )
            row = cur.fetchone()
            if not row:
                raise FeedbackError(404, "Module not found")
            admin_store.audit(cur, user, "module.updated", "module", module_id, module_id, {
                "name": row["name"], "description": row["description"], "status": row["status"],
            })
            return _module_out(row)
    except psycopg2.Error as exc:
        if exc.pgcode == errorcodes.UNIQUE_VIOLATION:
            raise FeedbackError(400, "Module name must be unique") from exc
        raise


def archive_module(user: dict, module_id: int) -> dict:
    return update_module(user, module_id, None, None, "archived")


def _status_out(row) -> dict:
    auto_hours = row.get("auto_after_hours")
    auto_next = row.get("auto_next_status_id")
    return {
        "id": int(row["id"]),
        "name": row["name"],
        "description": row["description"] or "",
        "status": row["status"],
        "is_closed": bool(row["is_closed"]),
        "counts_toward_aging": bool(row["counts_toward_aging"]),
        "deadline_mandatory": bool(row.get("deadline_mandatory")),
        "resolution_remarks_required": bool(row.get("resolution_remarks_required")),
        "applies_to_feedback": bool(row["applies_to_feedback"]) if "applies_to_feedback" in row else True,
        "applies_to_rtm": bool(row["applies_to_rtm"]) if "applies_to_rtm" in row else False,
        "auto_after_hours": int(auto_hours) if auto_hours is not None else None,
        "auto_next_status_id": int(auto_next) if auto_next is not None else None,
        "auto_developer_remarks": row.get("auto_developer_remarks") or "",
        "sort_order": int(row["sort_order"] or 0),
        "created_at": _iso(row["created_at"]),
        "updated_at": _iso(row["updated_at"]),
    }


def _normalize_auto_rule(
    *,
    auto_after_hours,
    auto_next_status_id,
    auto_developer_remarks: str | None,
    status_id: int | None = None,
    cur=None,
) -> tuple[int | None, int | None, str]:
    """Validate / normalise auto-transition fields. Empty hours or next = disabled."""
    remarks = (auto_developer_remarks or "").strip()
    hours_raw = auto_after_hours
    if hours_raw is None or hours_raw == "":
        hours = None
    else:
        try:
            hours = int(hours_raw)
        except (TypeError, ValueError) as exc:
            raise FeedbackError(400, "Auto-update hours must be a whole number") from exc
        if hours < 0:
            raise FeedbackError(400, "Auto-update hours cannot be negative")
        if hours == 0:
            hours = None
        if hours is not None and hours > 8760:
            raise FeedbackError(400, "Auto-update hours must be at most 8760 (one year)")

    next_id = None
    if auto_next_status_id is not None and auto_next_status_id != "":
        try:
            next_id = int(auto_next_status_id)
        except (TypeError, ValueError) as exc:
            raise FeedbackError(400, "Auto-update next status is invalid") from exc
        if next_id <= 0:
            next_id = None

    if hours is None and next_id is None:
        return None, None, remarks
    if hours is None or next_id is None:
        raise FeedbackError(
            400,
            "Auto-update needs both hours and a next status (or leave both empty to disable)",
        )
    if status_id is not None and next_id == int(status_id):
        raise FeedbackError(400, "Auto-update next status cannot be the same status")

    def _check(cursor):
        cursor.execute(
            """
            SELECT id, name, status FROM feedback_statuses WHERE id = %s
            """,
            (next_id,),
        )
        row = cursor.fetchone()
        if not row:
            raise FeedbackError(400, "Auto-update next status was not found")
        if row["status"] == "archived":
            raise FeedbackError(400, "Auto-update next status must be active")

    if cur is not None:
        _check(cur)
    else:
        with connection() as conn, _cursor(conn) as cursor:
            _check(cursor)
    return hours, next_id, remarks


def list_statuses(*, status: str | None = None, include_archived: bool | None = None) -> list[dict]:
    """List development statuses.

    ``status``: ``active`` (default), ``archived``, or ``all``.
    ``include_archived`` is kept for older callers: True → all, False → active.
    """
    filt = (status or "").strip().lower()
    if not filt:
        if include_archived is True:
            filt = "all"
        else:
            filt = "active"
    if filt not in ("active", "archived", "all"):
        raise FeedbackError(400, "status must be active, archived, or all")
    with connection() as conn, _cursor(conn) as cur:
        sql = """
            SELECT id, name, description, status, is_closed, counts_toward_aging,
                   deadline_mandatory, resolution_remarks_required,
                   applies_to_feedback, applies_to_rtm,
                   auto_after_hours, auto_next_status_id, auto_developer_remarks,
                   sort_order, created_at, updated_at
            FROM feedback_statuses
        """
        params: list = []
        if filt != "all":
            sql += " WHERE status = %s"
            params.append(filt)
        sql += " ORDER BY sort_order, name"
        cur.execute(sql, params)
        return [_status_out(row) for row in cur.fetchall()]


def create_status(
    user: dict,
    name: str,
    description: str,
    status: str,
    *,
    is_closed: bool = False,
    counts_toward_aging: bool = False,
    deadline_mandatory: bool = False,
    resolution_remarks_required: bool = False,
    applies_to_feedback: bool = True,
    applies_to_rtm: bool = False,
    auto_after_hours=None,
    auto_next_status_id=None,
    auto_developer_remarks: str = "",
    sort_order: int = 0,
) -> dict:
    cleaned = (name or "").strip()
    if not cleaned:
        raise FeedbackError(400, "Status name is required")
    if len(cleaned) > 200:
        raise FeedbackError(400, "Status name must be at most 200 characters")
    status = (status or "active").strip()
    if status not in ("active", "archived"):
        raise FeedbackError(400, "Status must be active or archived")
    try:
        with connection() as conn, _cursor(conn) as cur:
            hours, next_id, remarks = _normalize_auto_rule(
                auto_after_hours=auto_after_hours,
                auto_next_status_id=auto_next_status_id,
                auto_developer_remarks=auto_developer_remarks,
                cur=cur,
            )
            cur.execute(
                """
                INSERT INTO feedback_statuses
                    (name, description, status, is_closed, counts_toward_aging,
                     deadline_mandatory, resolution_remarks_required,
                     applies_to_feedback, applies_to_rtm,
                     auto_after_hours, auto_next_status_id, auto_developer_remarks,
                     sort_order, created_by_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, name, description, status, is_closed, counts_toward_aging,
                          deadline_mandatory, resolution_remarks_required,
                          applies_to_feedback, applies_to_rtm,
                          auto_after_hours, auto_next_status_id, auto_developer_remarks,
                          sort_order, created_at, updated_at
                """,
                (
                    cleaned,
                    (description or "").strip(),
                    status,
                    bool(is_closed),
                    bool(counts_toward_aging),
                    bool(deadline_mandatory),
                    bool(resolution_remarks_required),
                    bool(applies_to_feedback),
                    bool(applies_to_rtm),
                    hours,
                    next_id,
                    remarks,
                    int(sort_order or 0),
                    user["id"],
                ),
            )
            row = cur.fetchone()
            admin_store.audit(cur, user, "status.created", "status", int(row["id"]), None, {
                "name": row["name"],
                "description": row["description"],
                "status": row["status"],
                "is_closed": bool(row["is_closed"]),
                "counts_toward_aging": bool(row["counts_toward_aging"]),
                "deadline_mandatory": bool(row["deadline_mandatory"]),
                "resolution_remarks_required": bool(row["resolution_remarks_required"]),
                "applies_to_feedback": bool(row["applies_to_feedback"]),
                "applies_to_rtm": bool(row["applies_to_rtm"]),
                "auto_after_hours": row["auto_after_hours"],
                "auto_next_status_id": row["auto_next_status_id"],
                "auto_developer_remarks": row["auto_developer_remarks"] or "",
                "sort_order": int(row["sort_order"] or 0),
            })
            return _status_out(row)
    except psycopg2.Error as exc:
        if exc.pgcode == errorcodes.UNIQUE_VIOLATION:
            raise FeedbackError(400, "Status name must be unique") from exc
        raise


_STATUS_DIFF_FIELDS = (
    "name", "description", "status", "is_closed", "counts_toward_aging",
    "deadline_mandatory", "resolution_remarks_required",
    "applies_to_feedback", "applies_to_rtm",
    "auto_after_hours", "auto_next_status_id", "auto_developer_remarks",
    "sort_order",
)


def _status_changes(old, new) -> dict:
    """Field diff for the audit log. Only values that actually moved."""
    changes = {}
    if not old or not new:
        return changes
    for key in _STATUS_DIFF_FIELDS:
        before = old.get(key)
        after = new.get(key)
        if before != after:
            changes[key] = {"from": before, "to": after}
    return changes


def update_status(
    user: dict,
    status_id: int,
    name: str | None,
    description: str | None,
    status: str | None,
    *,
    is_closed: bool | None = None,
    counts_toward_aging: bool | None = None,
    deadline_mandatory: bool | None = None,
    resolution_remarks_required: bool | None = None,
    applies_to_feedback: bool | None = None,
    applies_to_rtm: bool | None = None,
    auto_after_hours=None,
    auto_next_status_id=None,
    auto_developer_remarks: str | None = None,
    update_auto: bool = False,
    sort_order: int | None = None,
) -> dict:
    sets = []
    params: list = []
    rename_from = None
    if name is not None:
        cleaned = name.strip()
        if not cleaned:
            raise FeedbackError(400, "Status name is required")
        if len(cleaned) > 200:
            raise FeedbackError(400, "Status name must be at most 200 characters")
        sets.append("name = %s")
        params.append(cleaned)
    if description is not None:
        sets.append("description = %s")
        params.append(description.strip())
    if status is not None:
        if status not in ("active", "archived"):
            raise FeedbackError(400, "Status must be active or archived")
        sets.append("status = %s")
        params.append(status)
    if is_closed is not None:
        sets.append("is_closed = %s")
        params.append(bool(is_closed))
    if counts_toward_aging is not None:
        sets.append("counts_toward_aging = %s")
        params.append(bool(counts_toward_aging))
    if deadline_mandatory is not None:
        sets.append("deadline_mandatory = %s")
        params.append(bool(deadline_mandatory))
    if resolution_remarks_required is not None:
        sets.append("resolution_remarks_required = %s")
        params.append(bool(resolution_remarks_required))
    if applies_to_feedback is not None:
        sets.append("applies_to_feedback = %s")
        params.append(bool(applies_to_feedback))
    if applies_to_rtm is not None:
        sets.append("applies_to_rtm = %s")
        params.append(bool(applies_to_rtm))
    if sort_order is not None:
        sets.append("sort_order = %s")
        params.append(int(sort_order))
    if not sets and not update_auto:
        raise FeedbackError(400, "Nothing to update")
    try:
        with connection() as conn, _cursor(conn) as cur:
            cur.execute(
                """
                SELECT id, name, description, status, is_closed, counts_toward_aging,
                       deadline_mandatory, resolution_remarks_required,
                       applies_to_feedback, applies_to_rtm,
                       auto_after_hours, auto_next_status_id, auto_developer_remarks,
                       sort_order
                FROM feedback_statuses WHERE id = %s
                """,
                (status_id,),
            )
            existing = cur.fetchone()
            if not existing:
                raise FeedbackError(404, "Status not found")
            rename_from = existing["name"] if name is not None else None
            if update_auto:
                hours, next_id, remarks = _normalize_auto_rule(
                    auto_after_hours=auto_after_hours,
                    auto_next_status_id=auto_next_status_id,
                    auto_developer_remarks=auto_developer_remarks or "",
                    status_id=status_id,
                    cur=cur,
                )
                sets.extend([
                    "auto_after_hours = %s",
                    "auto_next_status_id = %s",
                    "auto_developer_remarks = %s",
                ])
                params.extend([hours, next_id, remarks])
            sets.append("updated_at = now()")
            params.append(status_id)
            cur.execute(
                f"""
                UPDATE feedback_statuses
                SET {", ".join(sets)}
                WHERE id = %s
                RETURNING id, name, description, status, is_closed, counts_toward_aging,
                          deadline_mandatory, resolution_remarks_required,
                          applies_to_feedback, applies_to_rtm,
                          auto_after_hours, auto_next_status_id, auto_developer_remarks,
                          sort_order, created_at, updated_at
                """,
                params,
            )
            row = cur.fetchone()
            if not row:
                raise FeedbackError(404, "Status not found")
            if rename_from is not None and rename_from != row["name"]:
                cur.execute(
                    """
                    UPDATE feedback_items
                    SET development_status = %s, updated_at = now()
                    WHERE development_status = %s
                    """,
                    (row["name"], rename_from),
                )
                cur.execute(
                    """
                    UPDATE feedback_batches
                    SET development_status = %s, updated_at = now()
                    WHERE development_status = %s
                    """,
                    (row["name"], rename_from),
                )
                cur.execute(
                    """
                    UPDATE rtm_items
                    SET development_status = %s, updated_at = now()
                    WHERE development_status = %s
                    """,
                    (row["name"], rename_from),
                )
            changes = _status_changes(existing, row)
            admin_store.audit(cur, user, "status.updated", "status", status_id, None, {
                "name": row["name"],
                "description": row["description"],
                "status": row["status"],
                "is_closed": bool(row["is_closed"]),
                "counts_toward_aging": bool(row["counts_toward_aging"]),
                "deadline_mandatory": bool(row["deadline_mandatory"]),
                "resolution_remarks_required": bool(row["resolution_remarks_required"]),
                "applies_to_feedback": bool(row["applies_to_feedback"]),
                "applies_to_rtm": bool(row["applies_to_rtm"]),
                "auto_after_hours": row["auto_after_hours"],
                "auto_next_status_id": row["auto_next_status_id"],
                "auto_developer_remarks": row["auto_developer_remarks"] or "",
                "sort_order": int(row["sort_order"] or 0),
                "changes": changes,
            })
            return _status_out(row)
    except psycopg2.Error as exc:
        if exc.pgcode == errorcodes.UNIQUE_VIOLATION:
            raise FeedbackError(400, "Status name must be unique") from exc
        raise


def archive_status(user: dict, status_id: int) -> dict:
    return update_status(user, status_id, None, None, "archived")


_SYSTEM_ACTOR = {"id": None, "username": "system"}


def apply_due_auto_status_transitions(*, limit: int = 200) -> dict:
    """Move items whose status auto-rule is due. Returns ``{moved: N}``."""
    moved = 0
    with connection() as conn, _cursor(conn) as cur:
        cur.execute(
            """
            SELECT
                i.id,
                i.batch_id,
                i.module_id,
                i.serial_no,
                i.development_status AS from_status,
                i.developer_remarks AS old_remarks,
                nxt.name AS to_status,
                COALESCE(NULLIF(trim(src.auto_developer_remarks), ''), NULL) AS auto_remarks,
                src.auto_after_hours
            FROM feedback_items i
            JOIN feedback_statuses src
              ON src.name = i.development_status
             AND src.status <> 'archived'
            JOIN feedback_statuses nxt
              ON nxt.id = src.auto_next_status_id
             AND nxt.status <> 'archived'
            WHERE i.deleted_at IS NULL
              AND src.auto_after_hours IS NOT NULL
              AND src.auto_after_hours > 0
              AND src.auto_next_status_id IS NOT NULL
              AND src.auto_next_status_id <> src.id
              AND COALESCE(i.development_status_changed_at, i.updated_at, i.created_at)
                  <= (now() - make_interval(hours => src.auto_after_hours))
            ORDER BY COALESCE(i.development_status_changed_at, i.updated_at, i.created_at)
            LIMIT %s
            FOR UPDATE OF i SKIP LOCKED
            """,
            (max(1, min(int(limit or 200), 500)),),
        )
        due = cur.fetchall()
        for row in due:
            new_remarks = row["auto_remarks"]
            if new_remarks is None:
                cur.execute(
                    """
                    UPDATE feedback_items
                    SET development_status = %s,
                        development_status_changed_at = now(),
                        updated_at = now()
                    WHERE id = %s AND batch_id = %s
                    """,
                    (row["to_status"], row["id"], row["batch_id"]),
                )
            else:
                cur.execute(
                    """
                    UPDATE feedback_items
                    SET development_status = %s,
                        developer_remarks = %s,
                        development_status_changed_at = now(),
                        updated_at = now()
                    WHERE id = %s AND batch_id = %s
                    """,
                    (row["to_status"], new_remarks, row["id"], row["batch_id"]),
                )
            cur.execute(
                """
                UPDATE feedback_batches
                SET development_status = i.development_status,
                    developer_remarks = i.developer_remarks,
                    updated_at = now()
                FROM feedback_items i
                WHERE feedback_batches.id = %s AND i.id = %s
                """,
                (row["batch_id"], row["id"]),
            )
            changes = {
                "development_status": {
                    "from": row["from_status"],
                    "to": row["to_status"],
                },
                "auto": {
                    "after_hours": int(row["auto_after_hours"]),
                },
            }
            if new_remarks is not None and new_remarks != (row["old_remarks"] or ""):
                changes["developer_remarks"] = {
                    "from": row["old_remarks"],
                    "to": new_remarks,
                }
            admin_store.audit(
                cur,
                _SYSTEM_ACTOR,
                "feedback.auto_status",
                "feedback_item",
                int(row["id"]),
                int(row["module_id"]) if row["module_id"] is not None else None,
                {
                    "batch_id": int(row["batch_id"]),
                    "serial_no": row["serial_no"],
                    "changes": changes,
                },
            )
            moved += 1
    return {"moved": moved}


def list_roster() -> list[dict]:
    with connection() as conn, _cursor(conn) as cur:
        cur.execute(
            """
            SELECT id, full_name, username, email
            FROM app_users
            WHERE is_active = true
            ORDER BY lower(COALESCE(NULLIF(btrim(full_name), ''), username))
            """
        )
        out = []
        for row in cur.fetchall():
            name = _display_name(row["full_name"], row["username"])
            if not name:
                continue
            out.append({"id": int(row["id"]), "name": name, "email": row["email"] or ""})
        return out


_SURVEY_PAGES = frozenset({"", "News Media", "Social Media", "ADS-B Data", "Satellite Imagery"})


def _link_app_survey(
    cur, user: dict, *, module_name: str, given_by: str, description: str, answers
) -> tuple[int | None, list[dict]]:
    """Store catalogue answers as a standalone App Survey (no feedback item).

    Used when the submitter answers the survey only, with no ticket description.
    Feedback tickets store answers on ``feedback_question_answers.item_id`` instead.
    """
    from .question_store import save_answers

    if not answers:
        return None, []
    page = module_name if module_name in _SURVEY_PAGES else ""
    issue = (description or "").strip()
    has_issue = bool(issue)
    name = (given_by or "").strip() or account_name(user)
    username = (user.get("username") or "").strip() or name
    cur.execute(
        """
        INSERT INTO app_feedback
            (name, page, has_issue, issue, rating, submitted_by_user_id, submitted_by_username)
        VALUES (%s, %s, %s, %s, NULL, %s, %s)
        RETURNING id
        """,
        (name, page, has_issue, issue if has_issue else "", user.get("id"), username),
    )
    survey_id = int(cur.fetchone()["id"])
    saved = save_answers(cur, answers, app_feedback_id=survey_id)
    if not saved:
        cur.execute("DELETE FROM app_feedback WHERE id = %s", (survey_id,))
        return None, []
    return survey_id, saved


def _save_item_answers(cur, item_id: int, answers, *, allow_inactive: bool = False) -> list[dict]:
    """Store catalogue answers on a feedback ticket (item_id parent)."""
    from .question_store import save_answers

    if not answers:
        return []
    return save_answers(cur, answers, item_id=item_id, allow_inactive=allow_inactive)


def _normalize_source(raw) -> str:
    text = (raw or "feedback").strip().lower().replace("-", "_").replace(" ", "_")
    if text in ("feed_back", "feedback"):
        return "feedback"
    if text in SURVEY_SOURCES or text in _LEGACY_SURVEY_SOURCES:
        return "app_survey"
    if text in ("meeting_note", "meeting_notes", "meeting"):
        return MEETING_NOTE_SOURCE
    if text not in ITEM_SOURCES:
        raise FeedbackError(400, "source must be feedback, app_survey, or meeting_notes")
    return text


def _ensure_common_module(cur):
    cur.execute(
        """
        SELECT id, name, status
        FROM feedback_modules
        WHERE lower(btrim(name)) = lower(%s)
        ORDER BY id
        LIMIT 1
        """,
        (COMMON_MODULE_NAME,),
    )
    row = cur.fetchone()
    if row:
        return row
    cur.execute(
        """
        INSERT INTO feedback_modules (name)
        VALUES (%s)
        ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name
        RETURNING id, name, status
        """,
        (COMMON_MODULE_NAME,),
    )
    return cur.fetchone()


_PAGE_MODULE_ALIASES = {
    "ads-b data": "Flight Tracking",
    "adsb": "Flight Tracking",
    "adsb data": "Flight Tracking",
    "flight tracking": "Flight Tracking",
    "satellite imagery": "Satellite Imagery Change Detection",
    "satellite imagery change detection": "Satellite Imagery Change Detection",
    "news media": "News Media",
    "social media": "Social Media",
    "common functionality": "Common Functionality",
    "overall platform": "Common Functionality",
}


def _resolve_module_row(cur, *, module_id=None, module_name: str | None = None):
    if module_id not in (None, ""):
        try:
            mid = int(module_id)
        except (TypeError, ValueError) as exc:
            raise FeedbackError(400, "Each item needs a module") from exc
        cur.execute(
            "SELECT id, name, status FROM feedback_modules WHERE id = %s",
            (mid,),
        )
        module = cur.fetchone()
        if not module or module["status"] == "archived":
            raise FeedbackError(404, "Module not found")
        return module

    needle = " ".join((module_name or "").strip().lower().split())
    if needle:
        canon = _PAGE_MODULE_ALIASES.get(needle, module_name.strip())
        cur.execute(
            """
            SELECT id, name, status FROM feedback_modules
            WHERE lower(btrim(name)) = lower(%s) AND status <> 'archived'
            ORDER BY id LIMIT 1
            """,
            (canon,),
        )
        module = cur.fetchone()
        if module:
            return module
        cur.execute(
            """
            SELECT id, name, status FROM feedback_modules
            WHERE lower(name) LIKE %s AND status <> 'archived'
            ORDER BY id LIMIT 1
            """,
            (f"%{needle}%",),
        )
        module = cur.fetchone()
        if module:
            return module
    return _ensure_common_module(cur)


def _next_serial(cur, source: str = "feedback") -> int:
    """Next shared serial for Feedback Form, App Survey, and Meeting Notes.

    All sources use one continued ``serial_no``. The screens show that
    number as the ID. ``source`` is accepted so existing callers keep
    working; it does not start a separate sequence.
    """
    _normalize_source(source)
    cur.execute("SELECT pg_advisory_xact_lock(%s)", (_SERIAL_LOCK,))
    cur.execute(
        """
        SELECT COALESCE(MAX(serial_no), 0) AS n
        FROM feedback_items
        WHERE deleted_at IS NULL
        """
    )
    return int(cur.fetchone()["n"]) + 1


def _module_lead(cur, module_id: int):
    """Return the leader name typed for a module, if there is one."""
    cur.execute(
        """
        SELECT NULLIF(btrim(lead_name), '') AS lead_name
        FROM feedback_email_routes
        WHERE module_id = %s
        """,
        (module_id,),
    )
    row = cur.fetchone()
    if not row or not row["lead_name"]:
        return None
    return row


_RASTER_TYPES = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}


def sniff_image_type(data: bytes) -> str | None:
    """MIME type from magic bytes, limited to PNG/JPEG/GIF/WebP (never SVG/HTML); None otherwise."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _image_roots() -> list[Path]:
    """Host-mounted data dir first, then the folder beside this module."""
    roots = []
    if _DATA_UPLOAD_DIR.parent.is_dir():
        roots.append(_DATA_UPLOAD_DIR)
    roots.append(_UPLOAD_DIR)
    return roots


def _image_disk_path(item_id: int, stored_filename: str) -> Path | None:
    name = os.path.basename(stored_filename or "")
    if not name or name != stored_filename:
        return None
    for root in _image_roots():
        base = root.resolve()
        path = (base / str(item_id) / name).resolve()
        if str(path).startswith(str(base) + os.sep) and path.is_file():
            return path
    return None


def _write_image_file(item_id: int, stored_filename: str, content: bytes) -> None:
    """Best-effort copy on disk. The database row is what survives a rebuild."""
    name = os.path.basename(stored_filename or "")
    if not name:
        return
    for root in _image_roots():
        try:
            dest = root / str(item_id)
            dest.mkdir(parents=True, exist_ok=True)
            (dest / name).write_bytes(content)
            return
        except OSError:
            continue


def _save_image(cur, item_id: int, slot: int, upload: dict, user_id: int) -> None:
    content = upload.get("content") or b""
    if not content:
        return
    if len(content) > MAX_IMAGE_BYTES:
        raise FeedbackError(400, "Each image must be 8 MB or smaller")
    # The client's content type and file extension are untrusted: derive both from the bytes.
    content_type = sniff_image_type(content)
    if content_type is None:
        raise FeedbackError(400, "Only PNG, JPEG, GIF or WebP images can be attached")
    original = os.path.basename(upload.get("filename") or "") or f"image_{slot}"
    ext = _RASTER_TYPES[content_type]
    stored = f"{slot}_{uuid.uuid4().hex}{ext}"
    _write_image_file(item_id, stored, content)
    cur.execute(
        """
        INSERT INTO feedback_item_images
            (item_id, slot, original_filename, stored_filename, content_type, file_size, uploaded_by, content)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (item_id, slot, original[:300], stored, content_type, len(content), user_id, content),
    )


def _email_image_payloads(uploads: list[dict]) -> list[dict]:
    """Shape upload dicts for the notification mailer (filename + bytes)."""
    out: list[dict] = []
    for index, upload in enumerate(uploads or [], start=1):
        content = upload.get("content") or b""
        if not content:
            continue
        content_type = sniff_image_type(content) or (upload.get("content_type") or "application/octet-stream")
        name = os.path.basename(upload.get("filename") or "") or f"image_{index}.png"
        out.append({
            "filename": name[:300],
            "content_type": content_type,
            "content": content,
        })
    return out


def load_email_images(item_id: int) -> list[dict]:
    """Load stored image bytes for one item (disk first, then DB content)."""
    with connection() as conn, _cursor(conn) as cur:
        cur.execute(
            """
            SELECT slot, original_filename, stored_filename, content_type, content
            FROM feedback_item_images
            WHERE item_id = %s
            ORDER BY slot
            """,
            (int(item_id),),
        )
        rows = cur.fetchall()
    out: list[dict] = []
    for row in rows:
        content = b""
        path = _image_disk_path(int(item_id), row["stored_filename"])
        if path is not None:
            try:
                content = path.read_bytes()
            except OSError:
                content = b""
        if not content and row.get("content"):
            content = bytes(row["content"])
        if not content:
            continue
        content_type = sniff_image_type(content) or row.get("content_type") or "application/octet-stream"
        name = os.path.basename(row["original_filename"] or "") or f"image_{row['slot']}.png"
        out.append({
            "filename": name[:300],
            "content_type": content_type,
            "content": content,
        })
    return out


def create_batch(user: dict, specs: list[dict]) -> dict:
    if not specs:
        raise FeedbackError(400, "Add at least one feedback item")
    now = datetime.now(timezone.utc)
    today = india_today()
    reviewer = account_name(user)
    with connection() as conn, _cursor(conn) as cur:
        feedback_specs = []
        saved_surveys = []
        survey_notifications = []
        for spec in specs:
            description = clean_description(spec.get("description"))
            answers = spec.get("answers")
            if answers is None:
                answers = spec.get("custom_answers")
            uploads = list(spec.get("uploads") or [])
            if not description and answers and not uploads:
                module = _resolve_module_row(
                    cur,
                    module_id=spec.get("module_id"),
                    module_name=spec.get("module") or spec.get("page") or spec.get("module_name"),
                )
                given_by = (spec.get("given_by") or "").strip() or account_name(user)
                survey_id, saved_answers = _link_app_survey(
                    cur,
                    user,
                    module_name=module["name"],
                    given_by=given_by,
                    description="",
                    answers=answers,
                )
                if not survey_id:
                    raise FeedbackError(400, "Answer at least one survey question")
                saved_surveys.append({"id": survey_id})
                lead = _module_lead(cur, int(module["id"]))
                survey_notifications.append({
                    "id": None,
                    "survey_id": survey_id,
                    "serial_no": None,
                    "module_id": int(module["id"]),
                    "module_name": module["name"],
                    "description": "",
                    "priority": None,
                    "given_by": given_by,
                    "action_by_owner": lead["lead_name"] if lead else None,
                    "development_status": None,
                    "kind": "app_survey",
                    "answers": saved_answers,
                    "image_count": 0,
                    "feedback_date": _parse_date(spec.get("feedback_date")) or today,
                })
            else:
                feedback_specs.append(spec)

        # Survey-only submissions belong exclusively to App Survey. In
        # particular, do not allocate a feedback serial number or an empty
        # feedback batch/item merely to parent the survey answers.
        if not feedback_specs:
            return {
                "id": None,
                "serial_no": None,
                "items": [],
                "surveys": saved_surveys,
                "_notification_items": survey_notifications,
            }

        first_source = _normalize_source(feedback_specs[0].get("source"))
        first_serial = _next_serial(cur, first_source)
        initial_status = _default_dev_status(cur)
        given_values = [
            (spec.get("given_by") or "").strip()
            for spec in feedback_specs
            if (spec.get("given_by") or "").strip()
        ]
        cur.execute(
            """
            INSERT INTO feedback_batches (
                serial_no, entered_by_id, submitted_at, given_by, status, workflow_stage,
                development_status, customer_submitted_at, customer_submitted_by_id,
                received_date, reviewed_by
            )
            VALUES (%s, %s, %s, %s, 'Received', 'submitted_to_vendor', %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                first_serial,
                user["id"],
                now,
                given_values[0] if given_values else None,
                initial_status,
                now,
                user["id"],
                today,
                reviewer,
            ),
        )
        batch_id = int(cur.fetchone()["id"])
        answers_by_item: dict[int, list[dict]] = {}
        image_count_by_item: dict[int, int] = {}
        uploads_by_item: dict[int, list] = {}
        for index, spec in enumerate(feedback_specs):
            description = clean_description(spec.get("description"))
            answer_payload = spec.get("answers")
            if answer_payload is None:
                answer_payload = spec.get("custom_answers")
            if not description and not answer_payload:
                raise FeedbackError(
                    400,
                    "Enter a description or answer at least one survey question",
                )
            if len(description) > 20000:
                raise FeedbackError(400, "Description is too long")
            source = _normalize_source(spec.get("source"))
            if source in SURVEY_SOURCES:
                module = _resolve_module_row(
                    cur,
                    module_id=spec.get("module_id"),
                    module_name=spec.get("module") or spec.get("page") or spec.get("module_name"),
                )
                given_by = (spec.get("given_by") or "").strip() or account_name(user)
                priority = (spec.get("priority") or "Medium").strip() or "Medium"
                if priority not in PRIORITIES:
                    priority = "Medium"
                feedback_date = _reject_future_entry_date(
                    _parse_date(spec.get("feedback_date")) or today,
                    label="Feedback date",
                )
            else:
                try:
                    module_id = int(spec.get("module_id"))
                except (TypeError, ValueError) as exc:
                    raise FeedbackError(400, "Each item needs a module") from exc
                cur.execute(
                    "SELECT id, name, status FROM feedback_modules WHERE id = %s",
                    (module_id,),
                )
                module = cur.fetchone()
                if not module or module["status"] == "archived":
                    raise FeedbackError(404, "Module not found")
                given_by = (spec.get("given_by") or "").strip() or None
                if not given_by:
                    raise FeedbackError(400, "Feedback given by is required")
                priority = (spec.get("priority") or "Medium").strip() or "Medium"
                if priority not in PRIORITIES:
                    raise FeedbackError(400, f"Priority must be one of: {', '.join(PRIORITIES)}")
                feedback_date = _reject_future_entry_date(
                    _parse_date(spec.get("feedback_date")) or today,
                    label="Feedback date",
                )
            lead = _module_lead(cur, int(module["id"]))
            action_by_owner = lead["lead_name"] if lead else None
            item_serial = first_serial if index == 0 else _next_serial(cur, source)
            cur.execute(
                """
                INSERT INTO feedback_items (
                    batch_id, serial_no, module_id, feedback_date, description,
                    priority, source, given_by, entered_by_id, submitted_at,
                    development_status, action_by_owner, received_date, reviewed_by
                )
                VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s
                )
                RETURNING id
                """,
                (
                    batch_id,
                    item_serial,
                    int(module["id"]),
                    feedback_date,
                    description,
                    priority,
                    source,
                    given_by,
                    user["id"],
                    now,
                    initial_status,
                    action_by_owner,
                    today,
                    reviewer,
                ),
            )
            item_id = int(cur.fetchone()["id"])
            uploads = list(spec.get("uploads") or [])[:MAX_IMAGES]
            for slot, upload in enumerate(uploads, start=1):
                _save_image(cur, item_id, slot, upload, user["id"])
            uploads_by_item[item_id] = uploads
            image_count_by_item[item_id] = len(uploads)
            saved_answers = _save_item_answers(cur, item_id, answer_payload)
            if not description and not saved_answers:
                raise FeedbackError(
                    400,
                    "Enter a description or answer at least one survey question",
                )
            if saved_answers:
                answers_by_item[item_id] = saved_answers
            admin_store.audit(cur, user, "feedback.created", "feedback_item", item_id, int(module["id"]), {
                "batch_id": batch_id,
                "serial_no": item_serial,
                "module": module["name"],
                "description": description,
                "priority": priority,
                "source": source,
                "given_by": given_by,
                "action_by_owner": action_by_owner,
                "development_status": initial_status,
                "answers": saved_answers,
            })
        cur.execute(
            """
            UPDATE feedback_batches b
            SET action_by_owner = i.action_by_owner
            FROM feedback_items i
            WHERE b.id = %s AND i.batch_id = b.id
              AND i.serial_no = %s
            """,
            (batch_id, first_serial),
        )
        result = _batch_detail(cur, batch_id, user)
        result["surveys"] = saved_surveys
        feedback_notifications = [
            {
                "id": item["id"],
                "survey_id": None,
                "serial_no": item["serial_no"],
                "module_id": item["module_id"],
                "module_name": item["module_name"],
                "description": item["description"],
                "priority": item["priority"],
                "given_by": item["given_by"],
                "action_by_owner": item.get("action_by_owner"),
                "development_status": item["development_status"],
                "kind": "feedback",
                "answers": answers_by_item.get(item["id"]) or [],
                "image_count": image_count_by_item.get(item["id"]) or item.get("image_count") or 0,
                "images": _email_image_payloads(uploads_by_item.get(item["id"]) or []),
                "feedback_date": item.get("feedback_date") or item.get("submitted_at"),
            }
            for item in result["items"]
        ]
        result["_notification_items"] = survey_notifications + feedback_notifications
        return result


def _owns(user: dict, entered_by_id) -> bool:
    return _is_admin(user) or (entered_by_id is not None and int(entered_by_id) == int(user["id"]))


_DEFAULT_PAGE_SIZE = 10
_MAX_PAGE_SIZE = 100


def _order_by(sort: str | None, order: str | None) -> str:
    key = (sort or "serial_no").strip().lower()
    column = _SORT_SQL.get(key, _SORT_SQL["serial_no"])
    direction = "ASC" if (order or "").strip().lower() == "asc" else "DESC"
    return f"ORDER BY {column} {direction}, i.id DESC"


_HISTORY_ACTIONS = ("feedback.updated", "feedback.auto_status")
_HISTORY_LIMIT = 200


def _change_text(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _field_change(changes: dict, key: str) -> dict | None:
    value = changes.get(key)
    if isinstance(value, dict) and ("from" in value or "to" in value):
        return value
    return None


def _history_changes(details) -> dict:
    if isinstance(details, str):
        try:
            details = json.loads(details)
        except json.JSONDecodeError:
            return {}
    if not isinstance(details, dict):
        return {}
    changes = details.get("changes")
    return changes if isinstance(changes, dict) else {}


def build_status_history(
    events: list[dict] | None,
    *,
    current_status: str = "",
    current_remarks: str = "",
    opened_at: str | None = None,
    current_at: str | None = None,
) -> list[dict]:
    """Saved status and remarks, newest first.

    ``events`` are audit rows oldest first, each ``{at, changes}``. The state
    before the first change is included when that audit row still has it.
    The live row is added when it is not already the latest saved state.
    """
    points: list[dict] = []
    status = ""
    remarks = ""
    seeded = False

    def push(at, next_status: str, next_remarks: str) -> None:
        if not next_status and not next_remarks:
            return
        if points and points[-1]["status"] == next_status and points[-1]["remarks"] == next_remarks:
            return
        points.append({"at": at, "status": next_status, "remarks": next_remarks})

    for event in events or []:
        if not isinstance(event, dict):
            continue
        changes = event.get("changes")
        if not isinstance(changes, dict):
            continue
        status_change = _field_change(changes, "development_status")
        remarks_change = _field_change(changes, "developer_remarks")
        if status_change is None and remarks_change is None:
            continue
        if not seeded:
            initial_status = _change_text(status_change.get("from")) if status_change else ""
            initial_remarks = _change_text(remarks_change.get("from")) if remarks_change else ""
            push(opened_at or event.get("at"), initial_status, initial_remarks)
            status = initial_status
            remarks = initial_remarks
            seeded = True
        if status_change is not None:
            status = _change_text(status_change.get("to")) or status
        if remarks_change is not None:
            remarks = _change_text(remarks_change.get("to"))
        push(event.get("at"), status, remarks)

    current_status = _change_text(current_status)
    current_remarks = _change_text(current_remarks)
    if not points:
        push(current_at or opened_at, current_status, current_remarks)
    else:
        last = points[-1]
        if current_status != last["status"] or current_remarks != last["remarks"]:
            push(current_at, current_status or last["status"], current_remarks)
    points.reverse()
    return points


def remark_entries(history: list[dict]) -> list[dict]:
    """Remark text each time it changed, newest first. Empty remarks are omitted."""
    lines: list[dict] = []
    previous = ""
    for point in reversed(history or []):
        text = _change_text(point.get("remarks"))
        if text and text != previous:
            lines.append({"at": point.get("at"), "remarks": text})
        previous = text
    lines.reverse()
    return lines


def status_history(user: dict, item_ids) -> dict:
    """Status and remark history for feedback items the caller may see.

    A customer receives only rows they submitted. Each item is
    ``{history, remarks}`` with both lists newest first.
    """
    ids = _parse_item_ids(item_ids)
    if not ids:
        return {"items": {}}
    if len(ids) > _HISTORY_LIMIT:
        raise FeedbackError(400, f"item_ids accepts at most {_HISTORY_LIMIT} ids")
    with connection() as conn, _cursor(conn) as cur:
        where = "i.id = ANY(%s) AND i.deleted_at IS NULL"
        params: list = [ids]
        if not _is_admin(user):
            where += " AND i.entered_by_id = %s"
            params.append(user["id"])
        cur.execute(
            f"""
            SELECT i.id, i.development_status, i.developer_remarks,
                   COALESCE(i.created_at, i.submitted_at) AS opened_at,
                   COALESCE(i.updated_at, i.development_status_changed_at, i.created_at) AS current_at
            FROM feedback_items i
            WHERE {where}
            """,
            params,
        )
        rows = {int(row["id"]): row for row in cur.fetchall()}
        if not rows:
            return {"items": {}}
        cur.execute(
            """
            SELECT entity_id, created_at, details
            FROM feedback_audit_log
            WHERE entity_type = 'feedback_item'
              AND entity_id = ANY(%s)
              AND action = ANY(%s)
            ORDER BY created_at ASC, id ASC
            """,
            (list(rows), list(_HISTORY_ACTIONS)),
        )
        grouped: dict[int, list[dict]] = {item_id: [] for item_id in rows}
        for audit in cur.fetchall():
            item_id = int(audit["entity_id"])
            if item_id not in grouped:
                continue
            grouped[item_id].append({
                "at": _iso(audit["created_at"]),
                "changes": _history_changes(audit["details"]),
            })
        items = {}
        for item_id, row in rows.items():
            history = build_status_history(
                grouped[item_id],
                current_status=normalize_dev_status(row["development_status"]),
                current_remarks=row["developer_remarks"] or "",
                opened_at=_iso(row["opened_at"]),
                current_at=_iso(row["current_at"]),
            )
            items[str(item_id)] = {"history": history, "remarks": remark_entries(history)}
        return {"items": items}


def _parse_item_ids(raw) -> list[int] | None:
    if raw is None or raw == "":
        return None
    parts = raw if isinstance(raw, (list, tuple)) else str(raw).split(",")
    ids: list[int] = []
    seen: set[int] = set()
    for part in parts:
        text = str(part).strip()
        if not text:
            continue
        try:
            value = int(text)
        except ValueError as exc:
            raise FeedbackError(400, "item_ids must be integers") from exc
        if value in seen:
            continue
        seen.add(value)
        ids.append(value)
        if len(ids) >= 2000:
            break
    return ids or None


def list_items(
    user: dict,
    *,
    view: str,
    module_id: int | None = None,
    module_ids: list[int] | None = None,
    priority: str | None = None,
    priorities: list[str] | None = None,
    source: str | None = None,
    search: str | None = None,
    development_status: str | None = None,
    development_statuses: list[str] | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    deadline_from: date | None = None,
    deadline_to: date | None = None,
    given_by: str | None = None,
    given_by_values: list[str] | None = None,
    item_ids: list[int] | str | None = None,
    sort: str | None = None,
    order: str | None = None,
    page: int | None = None,
    page_size: int | None = None,
) -> list[dict] | dict:
    """List feedback observations.

    Pass ``page`` / ``page_size`` for a paginated dict
    ``{items, total, page, page_size, pages}``. Omit both to get a plain list
    (reports still need the full set).
    """
    view_key = (view or "").strip().lower()
    admin_views = {"vendor", "manage"}
    if view_key in admin_views and not _is_admin(user):
        raise FeedbackError(403, "This action requires the admin role.")
    if view_key not in admin_views | {"customer_status", "clarification", "tracking", ""}:
        view_key = "customer_status"
    where = ["i.deleted_at IS NULL"]
    params: list = []
    if not _is_admin(user):
        where.append("i.entered_by_id = %s")
        params.append(user["id"])
    if view_key == "clarification":
        where.append("i.development_status = 'Clarification Required'")
    selected_ids = _parse_item_ids(item_ids)
    if selected_ids:
        where.append("i.id = ANY(%s)")
        params.append(selected_ids)
    if not selected_ids:
        selected_modules = [int(value) for value in (module_ids or []) if value]
        if selected_modules:
            where.append("i.module_id = ANY(%s)")
            params.append(selected_modules)
        elif module_id:
            where.append("i.module_id = %s")
            params.append(module_id)
        selected_priorities = [value.strip() for value in (priorities or []) if value.strip()]
        if selected_priorities:
            invalid = [value for value in selected_priorities if value not in PRIORITIES]
            if invalid:
                raise FeedbackError(400, f"Priority must be one of: {', '.join(PRIORITIES)}")
            where.append("i.priority = ANY(%s)")
            params.append(selected_priorities)
        elif priority:
            where.append("i.priority = %s")
            params.append(priority)
        if source:
            normalized_source = _normalize_source(source)
            if normalized_source == "app_survey":
                where.append("i.source IN ('app_survey', 'improvement', 'shortcomings', 'app_survy')")
            else:
                where.append("i.source = %s")
                params.append(normalized_source)
        selected_statuses = [
            normalize_dev_status(value) for value in (development_statuses or []) if value.strip()
        ]
        if selected_statuses:
            known = set(_known_status_names())
            invalid = [value for value in selected_statuses if value not in known]
            if invalid:
                raise FeedbackError(
                    400, f"development_status must be one of: {', '.join(sorted(known))}"
                )
            where.append("i.development_status = ANY(%s)")
            params.append(selected_statuses)
        elif development_status:
            where.append("i.development_status = %s")
            params.append(normalize_dev_status(development_status))
        if date_from and date_to and date_from > date_to:
            raise FeedbackError(400, "Entry from date must be on or before the to date")
        if date_from:
            where.append(
                "COALESCE(i.feedback_date, i.submitted_at::date, i.created_at::date) >= %s"
            )
            params.append(date_from)
        if date_to:
            where.append(
                "COALESCE(i.feedback_date, i.submitted_at::date, i.created_at::date) <= %s"
            )
            params.append(date_to)
        if deadline_from and deadline_to and deadline_from > deadline_to:
            raise FeedbackError(400, "Deadline from date must be on or before the to date")
        if deadline_from:
            where.append("i.deadline_date >= %s")
            params.append(deadline_from)
        if deadline_to:
            where.append("i.deadline_date <= %s")
            params.append(deadline_to)
        selected_people = [
            value.strip().lower() for value in (given_by_values or []) if value.strip()
        ]
        if selected_people:
            where.append("LOWER(btrim(COALESCE(i.given_by, ''))) = ANY(%s)")
            params.append(selected_people)
        elif given_by and given_by.strip():
            where.append("LOWER(btrim(COALESCE(i.given_by, ''))) = LOWER(btrim(%s))")
            params.append(given_by.strip())
        if search:
            like = f"%{search.strip()}%"
            serial_sql = ""
            if search.strip().isdigit():
                serial_sql = " OR i.serial_no = %s OR i.id = %s"
                number = int(search.strip())
                params_search = [like, like, like, like, number, number]
            else:
                params_search = [like, like, like, like]
            where.append(
                f"(i.description ILIKE %s OR i.given_by ILIKE %s OR COALESCE(m.name, '') ILIKE %s OR i.source ILIKE %s{serial_sql})"
            )
            params.extend(params_search)
    where_sql = " AND ".join(where)
    base_from = f"""
        FROM feedback_items i
        JOIN feedback_modules m ON m.id = i.module_id
        LEFT JOIN app_users eu ON eu.id = i.entered_by_id
        WHERE {where_sql}
    """
    select_sql = f"""
        SELECT
            i.id, i.batch_id, i.serial_no, i.module_id, i.feedback_date,
            i.description, i.priority, i.source, i.given_by, i.entered_by_id, i.submitted_at,
            i.action_by_owner, i.developer_remarks,
            i.development_status, i.created_at,
            i.received_date, i.deadline_date, i.reviewed_by,
            i.meeting_note_id,
            m.name AS module_name,
            eu.full_name AS entered_full_name,
            eu.username AS entered_username
        {base_from}
        {_order_by(sort, order)}
    """
    paginate = page is not None or page_size is not None
    with connection() as conn, _cursor(conn) as cur:
        if not paginate:
            cur.execute(select_sql + " LIMIT 2000", params)
            return _decorate_items(cur, cur.fetchall())

        size = int(page_size) if page_size is not None else _DEFAULT_PAGE_SIZE
        size = max(1, min(size, _MAX_PAGE_SIZE))
        page_num = max(1, int(page) if page is not None else 1)
        # Always join modules: search filters on m.name, and module sort
        # orders by m.name. A bare FROM feedback_items breaks both.
        page_from = """
            FROM feedback_items i
            JOIN feedback_modules m ON m.id = i.module_id
        """
        cur.execute(f"SELECT COUNT(*) AS n {page_from} WHERE {where_sql}", params)
        total = int(cur.fetchone()["n"])
        pages = max(1, (total + size - 1) // size) if total else 1
        if page_num > pages:
            page_num = pages
        offset = (page_num - 1) * size
        id_sql = f"""
            SELECT i.id
            {page_from}
            WHERE {where_sql}
            {_order_by(sort, order)}
            LIMIT %s OFFSET %s
        """
        cur.execute(id_sql, [*params, size, offset])
        page_ids = [int(row["id"]) for row in cur.fetchall()]
        if not page_ids:
            rows = []
        else:
            cur.execute(
                select_sql.replace(
                    base_from,
                    """
                    FROM feedback_items i
                    JOIN feedback_modules m ON m.id = i.module_id
                    LEFT JOIN app_users eu ON eu.id = i.entered_by_id
                    WHERE i.id = ANY(%s)
                    """,
                    1,
                ),
                (page_ids,),
            )
            rows = cur.fetchall()
        # Manage needs images/notes plus full survey answers (popup reads
        # custom_answers). Other list pages only need written text answers.
        items = _decorate_items(
            cur,
            rows,
            images=view_key in admin_views,
            notes=view_key in admin_views,
            answer_types=None if view_key in admin_views else ("text",),
        )
        return {
            "items": items,
            "total": total,
            "page": page_num,
            "page_size": size,
            "pages": pages,
        }


def get_batch(user: dict, batch_id: int) -> dict:
    with connection() as conn, _cursor(conn) as cur:
        result = _batch_detail(cur, batch_id, user)
        module_id = result["items"][0]["module_id"] if result["items"] else None
        admin_store.audit(cur, user, "feedback.viewed", "feedback_batch", batch_id, module_id, {
            "serial_no": result["serial_no"],
            "item_ids": [item["id"] for item in result["items"]],
        })
        return result


def _batch_detail(cur, batch_id: int, user: dict) -> dict:
    cur.execute(
        """
        SELECT id, serial_no, entered_by_id, submitted_at, created_at
        FROM feedback_batches
        WHERE id = %s
        """,
        (batch_id,),
    )
    batch = cur.fetchone()
    if not batch:
        raise FeedbackError(404, "Feedback not found")
    if not _owns(user, batch["entered_by_id"]):
        raise FeedbackError(403, "You can only open feedback you submitted.")
    cur.execute(
        f"""
        SELECT
            i.id, i.batch_id, i.serial_no, i.module_id, i.feedback_date,
            i.description, i.priority, i.source, i.given_by, i.entered_by_id, i.submitted_at,
            i.action_by_owner, i.developer_remarks,
            i.development_status, i.created_at,
            i.received_date, i.deadline_date, i.reviewed_by,
            i.meeting_note_id,
            m.name AS module_name,
            eu.full_name AS entered_full_name,
            eu.username AS entered_username
        FROM feedback_items i
        JOIN feedback_modules m ON m.id = i.module_id
        LEFT JOIN app_users eu ON eu.id = i.entered_by_id
        WHERE i.batch_id = %s AND i.deleted_at IS NULL
        ORDER BY i.id
        """,
        (batch_id,),
    )
    items = _decorate_items(cur, cur.fetchall())
    return {
        "id": int(batch["id"]),
        "serial_no": batch["serial_no"],
        "submitted_at": _iso(batch["submitted_at"]),
        "items": items,
        "email_notification": {"sent": False},
    }


def _public_answer(answer) -> dict:
    from .question_store import _load_options

    qtype = answer["question_type"]
    return {
        "question_id": int(answer["question_id"]),
        "code": answer.get("code"),
        "group": answer["group_name"],
        "title": answer.get("title") or "",
        "prompt": answer["prompt"],
        "question_type": qtype,
        "options": _load_options(answer.get("options"), qtype),
        "answer": answer["answer"],
        "score": answer.get("score"),
        "score_max": answer.get("score_max"),
    }


_ANSWER_SQL = """
    SELECT {item_sql} AS item_id, a.question_id, a.answer, a.score, a.score_max,
           q.prompt, q.title, q.question_type, q.code, q.options, g.name AS group_name
    FROM {from_sql}
    JOIN feedback_questions q ON q.id = a.question_id
    JOIN feedback_question_groups g ON g.id = q.group_id
    WHERE {where_sql}{type_sql}
    ORDER BY g.sort_order, g.id, q.sort_order, q.id
"""


def attach_export_images(items: list[dict]) -> None:
    """Read stored image bytes onto each item for the Excel export.

    Rebuilds each item's ``images`` list from the database (with bytes from
    disk or the ``content`` column) so export does not depend on the
    metadata-only decoration used by list views.
    """
    if not items:
        return
    ids = [int(item["id"]) for item in items if item.get("id") is not None]
    if not ids:
        return
    with connection() as conn, _cursor(conn) as cur:
        cur.execute(
            """
            SELECT item_id, slot, original_filename, stored_filename, content_type, content
            FROM feedback_item_images
            WHERE item_id = ANY(%s)
            ORDER BY item_id, slot
            """,
            (ids,),
        )
        by_item: dict[int, list] = {}
        for row in cur.fetchall():
            item_id = int(row["item_id"])
            slot = int(row["slot"])
            payload = {
                "slot": slot,
                "original_filename": row["original_filename"],
                "content_type": row["content_type"],
                "url": f"/api/feedback/items/{item_id}/images/{slot}",
            }
            path = _image_disk_path(item_id, row["stored_filename"])
            if path is not None:
                try:
                    payload["content"] = path.read_bytes()
                except OSError:
                    pass
            if "content" not in payload and row.get("content"):
                payload["content"] = bytes(row["content"])
            by_item.setdefault(item_id, []).append(payload)
    for item in items:
        item["images"] = by_item.get(int(item["id"]), [])


def _decorate_items(
    cur,
    rows: list,
    *,
    images: bool = True,
    notes: bool = True,
    answer_types: tuple[str, ...] | None = None,
) -> list[dict]:
    if not rows:
        return []
    ids = [int(row["id"]) for row in rows]
    image_map: dict[int, list] = {}
    if images:
        cur.execute(
            """
            SELECT id, item_id, slot, original_filename, content_type, file_size
            FROM feedback_item_images
            WHERE item_id = ANY(%s)
            ORDER BY slot
            """,
            (ids,),
        )
        for img in cur.fetchall():
            image_map.setdefault(int(img["item_id"]), []).append({
                "id": int(img["id"]),
                "slot": int(img["slot"]),
                "original_filename": img["original_filename"],
                "content_type": img["content_type"],
                "file_size": img["file_size"],
                "url": f"/api/feedback/items/{int(img['item_id'])}/images/{int(img['slot'])}",
            })
    note_map: dict[int, list] = {}
    if notes:
        cur.execute(
            """
            SELECT c.id, c.item_id, c.batch_id, c.note, c.meeting_date, c.kind, c.response,
                   c.created_at, u.full_name, u.username
            FROM feedback_clarifications c
            LEFT JOIN app_users u ON u.id = c.created_by_id
            WHERE c.item_id = ANY(%s)
            ORDER BY c.created_at DESC
            """,
            (ids,),
        )
        for note in cur.fetchall():
            note_map.setdefault(int(note["item_id"]), []).append(note)
    type_sql = ""
    answer_params: list = [ids]
    if answer_types:
        type_sql = " AND q.question_type = ANY(%s)"
        answer_params.append(list(answer_types))
    cur.execute(
        _ANSWER_SQL.format(
            item_sql="a.item_id",
            from_sql="feedback_question_answers a",
            where_sql="a.item_id = ANY(%s)",
            type_sql=type_sql,
        ),
        answer_params,
    )
    custom: dict[int, list] = {}
    for answer in cur.fetchall():
        item_id = int(answer["item_id"])
        custom.setdefault(item_id, []).append(_public_answer(answer))
    return [
        _item_out(
            row,
            image_map.get(int(row["id"]), []),
            note_map.get(int(row["id"]), []),
            custom.get(int(row["id"]), []),
        )
        for row in rows
    ]


def _latest(notes: list, kind: str):
    for note in notes:
        if (note["kind"] or "meeting") == kind:
            return note
    return None


def _item_out(row, images: list, notes: list, custom_answers: list | None = None) -> dict:
    meeting = _latest(notes, "meeting")
    request = _latest(notes, "request")
    submitted = row["submitted_at"] or row["created_at"]
    survey = _survey_flat_from_answers(custom_answers)
    return {
        "id": int(row["id"]),
        "batch_id": int(row["batch_id"]) if row["batch_id"] is not None else None,
        "serial_no": row["serial_no"],
        "module_id": int(row["module_id"]),
        "module_name": row["module_name"],
        "module": row["module_name"],
        "feedback_date": _iso(row["feedback_date"]),
        "entry_date": _iso(submitted),
        "submitted_at": _iso(submitted),
        "entered_by_id": int(row["entered_by_id"]) if row["entered_by_id"] is not None else None,
        "entered_by": _display_name(row["entered_full_name"], row["entered_username"]),
        "description": clean_description(row["description"]),
        "priority": row["priority"],
        "source": row.get("source") or "feedback",
        "meeting_note_id": (
            int(row["meeting_note_id"]) if row.get("meeting_note_id") is not None else None
        ),
        "ease_of_use": survey["ease_of_use"],
        "satisfaction": survey["satisfaction"],
        "found_information": survey["found_information"],
        "improvements": survey["improvements"],
        "source_diversity": survey["source_diversity"],
        "source_attribution": survey["source_attribution"],
        "factuality": survey["factuality"],
        "event_actor_accuracy": survey["event_actor_accuracy"],
        "timeliness": survey["timeliness"],
        "consistency": survey["consistency"],
        "bias_flagging": survey["bias_flagging"],
        "structure_clarity": survey["structure_clarity"],
        "completeness_depth": survey["completeness_depth"],
        "confidence_calibration": survey["confidence_calibration"],
        "good_features": survey["good_features"],
        "shortcomings": survey["shortcomings"],
        "custom_answers": custom_answers or [],
        "given_by": row["given_by"],
        "action_by_owner": row["action_by_owner"],
        "developer_remarks": row["developer_remarks"],
        "development_status": normalize_dev_status(row["development_status"]),
        "received_date": _iso(row["received_date"]),
        "deadline_date": _iso(row.get("deadline_date")),
        "reviewed_by": row["reviewed_by"],
        "meeting_clarification": meeting["note"] if meeting else None,
        "meeting_date": _iso(meeting["meeting_date"]) if meeting and meeting["meeting_date"] else None,
        "clarification_request": request["note"] if request else None,
        "clarification_response": (request["response"] or None) if request else None,
        "clarification_asked_at": _iso(request["created_at"]) if request else None,
        "clarification_asked_by": (
            _display_name(request["full_name"], request["username"]) if request else None
        ),
        "aging_days": _aging_days(submitted),
        "images": images,
    }


def _upsert_note(cur, batch_id: int, item_id: int, kind: str, note: str | None, meeting_date, set_date: bool, user_id: int) -> None:
    cur.execute(
        """
        SELECT id, response FROM feedback_clarifications
        WHERE item_id = %s AND kind = %s
        ORDER BY created_at DESC
        LIMIT 1
        """,
        (item_id, kind),
    )
    existing = cur.fetchone()
    cleaned = (note or "").strip()
    if not cleaned:
        if existing and not (existing["response"] or "").strip():
            cur.execute("DELETE FROM feedback_clarifications WHERE id = %s", (existing["id"],))
        return
    if existing:
        if set_date:
            cur.execute(
                """
                UPDATE feedback_clarifications
                SET note = %s, meeting_date = %s, updated_at = now()
                WHERE id = %s
                """,
                (cleaned, meeting_date, existing["id"]),
            )
        else:
            cur.execute(
                """
                UPDATE feedback_clarifications
                SET note = %s, updated_at = now()
                WHERE id = %s
                """,
                (cleaned, existing["id"]),
            )
        return
    cur.execute(
        """
        INSERT INTO feedback_clarifications
            (batch_id, item_id, note, meeting_date, kind, created_by_id)
        VALUES (%s, %s, %s, %s, %s, %s)
        """,
        (batch_id, item_id, cleaned, meeting_date or date.today(), kind, user_id),
    )


def _status_rules_for_name(cur, name: str) -> dict:
    """Return mandatory-field flags for a development status name."""
    cur.execute(
        """
        SELECT deadline_mandatory, resolution_remarks_required
        FROM feedback_statuses
        WHERE name = %s AND status <> 'archived'
        LIMIT 1
        """,
        (name,),
    )
    row = cur.fetchone()
    if not row:
        return {"deadline_mandatory": False, "resolution_remarks_required": False}
    return {
        "deadline_mandatory": bool(row["deadline_mandatory"]),
        "resolution_remarks_required": bool(row["resolution_remarks_required"]),
    }


def update_item(user: dict, batch_id: int, item_id: int, updates: dict) -> dict:
    if not _is_admin(user):
        raise FeedbackError(403, "This action requires the admin role.")
    with connection() as conn, _cursor(conn) as cur:
        cur.execute(
            """
            SELECT id, batch_id, module_id, serial_no, development_status,
                   action_by_owner, developer_remarks, deadline_date
            FROM feedback_items
            WHERE id = %s AND batch_id = %s AND deleted_at IS NULL
            """,
            (item_id, batch_id),
        )
        item = cur.fetchone()
        if not item:
            raise FeedbackError(404, "Feedback item not found in this batch")
        sets = []
        params: list = []
        if "development_status" in updates:
            status = _validate_dev_status(updates["development_status"], cur)
            sets.append("development_status = %s")
            params.append(status)
            if normalize_dev_status(item["development_status"]) != status:
                sets.append("development_status_changed_at = now()")
        else:
            status = None
        for column in ("action_by_owner", "developer_remarks"):
            if column in updates:
                value = updates[column]
                sets.append(f"{column} = %s")
                params.append((value or "").strip() or None)
        if "deadline_date" in updates:
            sets.append("deadline_date = %s")
            params.append(_parse_date(updates.get("deadline_date")))

        # Enforce per-status mandatory fields (set on the Statuses catalogue).
        effective_status = status if status is not None else normalize_dev_status(item["development_status"])
        rules = _status_rules_for_name(cur, effective_status)
        if rules["deadline_mandatory"]:
            deadline = (
                _parse_date(updates.get("deadline_date"))
                if "deadline_date" in updates
                else item.get("deadline_date")
            )
            if not deadline:
                raise FeedbackError(
                    400,
                    f'Deadline date is required for status "{effective_status}"',
                )
        if rules["resolution_remarks_required"]:
            remarks = (
                (updates.get("developer_remarks") or "").strip()
                if "developer_remarks" in updates
                else (item.get("developer_remarks") or "").strip()
            )
            if not remarks:
                raise FeedbackError(
                    400,
                    f'Resolution remarks are required for status "{effective_status}"',
                )

        if sets:
            sets.append("updated_at = now()")
            params.extend([item_id, batch_id])
            cur.execute(
                f"UPDATE feedback_items SET {', '.join(sets)} WHERE id = %s AND batch_id = %s",
                params,
            )
        meeting_note = updates.get("meeting_clarification") if "meeting_clarification" in updates else None
        meeting_date = _parse_date(updates.get("meeting_date")) if "meeting_date" in updates else None
        set_date = "meeting_date" in updates
        if "meeting_clarification" in updates or set_date:
            _upsert_note(cur, batch_id, item_id, "meeting", meeting_note, meeting_date, set_date, user["id"])
        dev_status = status
        if dev_status is None:
            cur.execute("SELECT development_status FROM feedback_items WHERE id = %s", (item_id,))
            dev_status = cur.fetchone()["development_status"]
        if normalize_dev_status(dev_status) == "Clarification Required" and "meeting_clarification" in updates:
            # The customer review "Doubt" column reads the request note. The
            # manage screen only edits meeting remarks, so copy them across.
            request_note = (meeting_note or "").strip() or "Clarification required"
            _upsert_note(cur, batch_id, item_id, "request", request_note, meeting_date, set_date, user["id"])
        cur.execute(
            """
            UPDATE feedback_batches
            SET development_status = i.development_status,
                action_by_owner = i.action_by_owner,
                developer_remarks = i.developer_remarks,
                updated_at = now()
            FROM feedback_items i
            WHERE feedback_batches.id = %s AND i.id = %s
            """,
            (batch_id, item_id),
        )
        result = _batch_detail(cur, batch_id, user)
        updated = next(row for row in result["items"] if row["id"] == item_id)
        changed = {
            key: {"from": item.get(key), "to": updated.get(key)}
            for key in ("development_status", "action_by_owner", "developer_remarks")
            if item.get(key) != updated.get(key)
        }
        if "meeting_clarification" in updates or "meeting_date" in updates:
            changed["meeting"] = {
                "date": updated.get("meeting_date"),
                "clarification": updated.get("meeting_clarification"),
            }
        if "deadline_date" in updates:
            before = _iso(item.get("deadline_date"))
            after = updated.get("deadline_date")
            if before != after:
                changed["deadline_date"] = {"from": before, "to": after}
        admin_store.audit(
            cur, user, "feedback.updated", "feedback_item", item_id, int(item["module_id"]),
            {"batch_id": batch_id, "serial_no": item["serial_no"], "changes": changed},
        )
        if item["development_status"] != updated["development_status"]:
            result["_status_notification"] = {
                "id": updated["id"],
                "serial_no": updated["serial_no"],
                "module_id": updated["module_id"],
                "module_name": updated["module_name"],
                "description": updated["description"],
                "given_by": updated["given_by"],
                "action_by_owner": updated.get("action_by_owner"),
                "old_status": normalize_dev_status(item["development_status"]),
                "development_status": updated["development_status"],
            }
        return result


def update_entry(user: dict, batch_id: int, item_id: int, spec: dict) -> dict:
    """Update the original Feedback Form fields for one observation."""
    if not _is_admin(user):
        raise FeedbackError(403, "This action requires the admin role.")

    with connection() as conn, _cursor(conn) as cur:
        cur.execute(
            """
            SELECT id, batch_id, module_id, serial_no, description, priority,
                   feedback_date, given_by
            FROM feedback_items
            WHERE id = %s AND batch_id = %s AND deleted_at IS NULL
            """,
            (item_id, batch_id),
        )
        item = cur.fetchone()
        if not item:
            raise FeedbackError(404, "Feedback item not found in this batch")

        description = clean_description(spec.get("description"))
        answer_payload = spec.get("answers")
        if answer_payload is None:
            answer_payload = spec.get("custom_answers") or []
        if not isinstance(answer_payload, list):
            raise FeedbackError(400, "answers must be a list")
        if not description and not answer_payload:
            raise FeedbackError(
                400,
                "Enter a description or answer at least one survey question",
            )
        if len(description) > 20000:
            raise FeedbackError(400, "Description is too long")

        module = _resolve_module_row(
            cur,
            module_id=spec.get("module_id"),
            module_name=spec.get("module") or spec.get("module_name"),
        )
        priority = (spec.get("priority") or item["priority"] or "Medium").strip() or "Medium"
        if priority not in PRIORITIES:
            raise FeedbackError(400, f"Priority must be one of: {', '.join(PRIORITIES)}")
        feedback_date = _reject_future_entry_date(
            _parse_date(spec.get("feedback_date")) or item["feedback_date"],
            label="Feedback date",
        )
        cur.execute(
            """
            UPDATE feedback_items
            SET module_id = %s, description = %s, priority = %s,
                feedback_date = %s, updated_at = now()
            WHERE id = %s
            """,
            (
                int(module["id"]),
                description,
                priority,
                feedback_date,
                item_id,
            ),
        )

        uploads = list(spec.get("uploads") or [])
        if uploads:
            cur.execute(
                "SELECT COUNT(*) AS n, COALESCE(MAX(slot), 0) AS slot FROM feedback_item_images WHERE item_id = %s",
                (item_id,),
            )
            counts = cur.fetchone()
            existing = int(counts["n"] or 0)
            slot = int(counts["slot"] or 0)
            room = max(0, MAX_IMAGES - existing)
            for upload in uploads[:room]:
                slot += 1
                _save_image(cur, item_id, slot, upload, user["id"])

        cur.execute("DELETE FROM feedback_question_answers WHERE item_id = %s", (item_id,))
        saved_answers = _save_item_answers(
            cur, item_id, answer_payload, allow_inactive=True,
        )

        result = _batch_detail(cur, batch_id, user)
        admin_store.audit(
            cur, user, "feedback.entry_updated", "feedback_item", item_id, int(module["id"]),
            {
                "batch_id": batch_id,
                "serial_no": item["serial_no"],
                "changes": {
                    "module_id": {"from": item["module_id"], "to": int(module["id"])},
                    "description": {"from": item["description"], "to": description},
                    "priority": {"from": item["priority"], "to": priority},
                    "feedback_date": {
                        "from": _iso(item["feedback_date"]),
                        "to": _iso(feedback_date),
                    },
                },
                "answers": saved_answers,
            },
        )
        return result


def delete_item(user: dict, batch_id: int, item_id: int) -> dict:
    if not _is_admin(user):
        raise FeedbackError(403, "This action requires the admin role.")
    with connection() as conn, _cursor(conn) as cur:
        cur.execute(
            """
            SELECT i.*, m.name AS module_name,
                   COALESCE(
                     (SELECT jsonb_agg((to_jsonb(img) - 'content') ORDER BY img.slot)
                      FROM feedback_item_images img WHERE img.item_id = i.id),
                     '[]'::jsonb
                   ) AS images,
                   COALESCE(
                     (SELECT jsonb_agg(to_jsonb(c) ORDER BY c.created_at)
                      FROM feedback_clarifications c WHERE c.item_id = i.id),
                     '[]'::jsonb
                   ) AS clarifications
            FROM feedback_items i
            JOIN feedback_modules m ON m.id = i.module_id
            WHERE i.id = %s AND i.batch_id = %s AND i.deleted_at IS NULL
            """,
            (item_id, batch_id),
        )
        item = cur.fetchone()
        if not item:
            raise FeedbackError(404, "Feedback item not found in this batch")
        snapshot = dict(item)
        cur.execute(
            "UPDATE feedback_items SET deleted_at = now(), deleted_by_id = %s, updated_at = now() WHERE id = %s",
            (user["id"], item_id),
        )
        admin_store.audit(
            cur, user, "feedback.deleted", "feedback_item", item_id, int(item["module_id"]),
            {"batch_id": batch_id, "record": snapshot},
        )
        return {"message": "Feedback item deleted", "recoverable": True}


def restore_item(user: dict, item_id: int) -> dict:
    if not _is_admin(user):
        raise FeedbackError(403, "This action requires the admin role.")
    with connection() as conn, _cursor(conn) as cur:
        cur.execute(
            """
            UPDATE feedback_items
            SET deleted_at = NULL, deleted_by_id = NULL, updated_at = now()
            WHERE id = %s AND deleted_at IS NOT NULL
            RETURNING batch_id, module_id, serial_no
            """,
            (item_id,),
        )
        row = cur.fetchone()
        if not row:
            raise FeedbackError(404, "Deleted feedback item not found")
        admin_store.audit(
            cur, user, "feedback.restored", "feedback_item", item_id, int(row["module_id"]),
            {"batch_id": int(row["batch_id"]), "serial_no": row["serial_no"]},
        )
        return {"message": "Feedback item restored", "item_id": item_id, "batch_id": int(row["batch_id"])}


def reply_clarification(user: dict, batch_id: int, item_id: int, response: str) -> dict:
    text = (response or "").strip()
    if not text:
        raise FeedbackError(400, "Enter a reply for this clarification")
    with connection() as conn, _cursor(conn) as cur:
        cur.execute(
            """
            SELECT i.id, i.serial_no, i.module_id, b.entered_by_id
            FROM feedback_items i
            JOIN feedback_batches b ON b.id = i.batch_id
            WHERE i.id = %s AND i.batch_id = %s AND i.deleted_at IS NULL
            """,
            (item_id, batch_id),
        )
        row = cur.fetchone()
        if not row:
            raise FeedbackError(404, "Feedback item not found in this batch")
        if not _owns(user, row["entered_by_id"]):
            raise FeedbackError(403, "You can only reply to feedback you submitted.")
        cur.execute(
            """
            SELECT id FROM feedback_clarifications
            WHERE item_id = %s AND batch_id = %s AND kind = 'request'
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (item_id, batch_id),
        )
        request = cur.fetchone()
        if not request:
            raise FeedbackError(404, "No clarification request found for this observation")
        cur.execute(
            """
            UPDATE feedback_clarifications
            SET response = %s, updated_at = now()
            WHERE id = %s
            """,
            (text, request["id"]),
        )
        admin_store.audit(
            cur, user, "clarification.replied", "feedback_item", item_id, row.get("module_id"), {
                "batch_id": batch_id, "serial_no": row.get("serial_no"), "response": text,
            },
        )
        return _batch_detail(cur, batch_id, user)


def _survey_report(
    cur,
    *,
    module_id: int | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    deadline_from: date | None = None,
    deadline_to: date | None = None,
) -> dict:
    """Aggregate answer rows for the Survey ratings report section."""
    # Build the two parent branches with mirrored filter param order.
    item_params: list = []
    app_params: list = []
    item_sql = """
        SELECT a.question_id, a.answer, a.score, a.score_max, a.created_at,
               q.code, q.title, q.prompt, q.question_type, q.options, q.sort_order,
               q.status AS question_status, g.name AS group_name, g.sort_order AS group_sort,
               COALESCE(m.name, '') AS module_name,
               i.feedback_date AS feedback_date
        FROM feedback_question_answers a
        JOIN feedback_questions q ON q.id = a.question_id
        JOIN feedback_question_groups g ON g.id = q.group_id
        JOIN feedback_items i ON i.id = a.item_id
        LEFT JOIN feedback_modules m ON m.id = i.module_id
        WHERE a.item_id IS NOT NULL AND i.deleted_at IS NULL
    """
    if module_id is not None:
        item_sql += " AND i.module_id = %s"
        item_params.append(int(module_id))
    if date_from is not None:
        item_sql += " AND i.feedback_date >= %s"
        item_params.append(date_from)
    if date_to is not None:
        item_sql += " AND i.feedback_date <= %s"
        item_params.append(date_to)
    if deadline_from is not None:
        item_sql += " AND i.deadline_date >= %s"
        item_params.append(deadline_from)
    if deadline_to is not None:
        item_sql += " AND i.deadline_date <= %s"
        item_params.append(deadline_to)

    app_sql = """
        SELECT a.question_id, a.answer, a.score, a.score_max, a.created_at,
               q.code, q.title, q.prompt, q.question_type, q.options, q.sort_order,
               q.status AS question_status, g.name AS group_name, g.sort_order AS group_sort,
               COALESCE(NULLIF(af.page, ''), 'App Survey') AS module_name,
               af.created_at::date AS feedback_date
        FROM feedback_question_answers a
        JOIN feedback_questions q ON q.id = a.question_id
        JOIN feedback_question_groups g ON g.id = q.group_id
        JOIN app_feedback af ON af.id = a.app_feedback_id
        WHERE a.app_feedback_id IS NOT NULL
    """
    if module_id is not None:
        cur.execute("SELECT name FROM feedback_modules WHERE id = %s", (int(module_id),))
        mod = cur.fetchone()
        module_name = (mod["name"] if mod else "") or ""
        app_sql += " AND af.page = %s"
        app_params.append(module_name)
    if date_from is not None:
        app_sql += " AND af.created_at::date >= %s"
        app_params.append(date_from)
    if date_to is not None:
        app_sql += " AND af.created_at::date <= %s"
        app_params.append(date_to)
    if deadline_from is not None or deadline_to is not None:
        # App Survey rows have no deadline, so a deadline filter excludes them.
        app_sql += " AND FALSE"

    cur.execute(item_sql + " UNION ALL " + app_sql, tuple(item_params + app_params))
    rows = list(cur.fetchall())

    from .question_store import _load_options

    rating_ratios: list[float] = []
    by_question: dict[int, dict] = {}

    for row in rows:
        qid = int(row["question_id"])
        bucket = by_question.get(qid)
        if bucket is None:
            bucket = {
                "question_id": qid,
                "code": row.get("code"),
                "title": row.get("title") or "",
                "prompt": row["prompt"],
                "question_type": row["question_type"],
                "group_name": row["group_name"],
                "group_sort": int(row["group_sort"] or 0),
                "sort_order": int(row["sort_order"] or 0),
                "options": _load_options(row["options"], row["question_type"]),
                "counts": {},
                "rating_sum": 0.0,
                "rating_n": 0,
                "text_answers": [],
            }
            by_question[qid] = bucket

        qtype = row["question_type"]
        label = row["answer"] or ""
        if qtype == "rating":
            score = row.get("score")
            score_max = row.get("score_max")
            if score is not None and score_max:
                ratio = float(score) / float(score_max)
                rating_ratios.append(ratio)
                bucket["rating_sum"] += ratio
                bucket["rating_n"] += 1
            key = label or (str(score) if score is not None else "")
            if key:
                bucket["counts"][key] = bucket["counts"].get(key, 0) + 1
                bucket.setdefault("score_by_label", {})
                if score is not None:
                    bucket["score_by_label"][key] = int(score)
        elif qtype == "choice":
            if label:
                bucket["counts"][label] = bucket["counts"].get(label, 0) + 1
        elif qtype == "text":
            if label:
                bucket["text_answers"].append({
                    "prompt": row["prompt"],
                    "answer": label,
                    "date": _iso(row["feedback_date"]) or _iso(row["created_at"]),
                    "module": row["module_name"] or "",
                })

    rating_questions = []
    choice_questions = []
    text_rows = []
    for bucket in sorted(
        by_question.values(),
        key=lambda b: (b["group_sort"], b["sort_order"], b["question_id"]),
    ):
        qtype = bucket["question_type"]
        display = bucket["title"] or bucket["prompt"]
        if qtype == "rating":
            # Bars in score order (high → low), using option order when present.
            score_by_label = bucket.get("score_by_label") or {}
            option_order = []
            for opt in bucket["options"]:
                if isinstance(opt, dict):
                    option_order.append((int(opt["value"]), opt["label"]))
            if option_order:
                labels = [label for _, label in sorted(option_order, key=lambda pair: -pair[0])]
                # Include any legacy labels not in current options.
                for label in bucket["counts"]:
                    if label not in labels:
                        labels.append(label)
            else:
                labels = sorted(
                    bucket["counts"].keys(),
                    key=lambda lab: (-score_by_label.get(lab, 0), lab),
                )
            chart = [{"label": lab, "count": bucket["counts"].get(lab, 0)} for lab in labels]
            avg = (bucket["rating_sum"] / bucket["rating_n"]) if bucket["rating_n"] else None
            rating_questions.append({
                "question_id": bucket["question_id"],
                "code": bucket["code"],
                "title": display,
                "prompt": bucket["prompt"],
                "average": round(avg, 4) if avg is not None else None,
                "average_percent": round(avg * 100, 1) if avg is not None else None,
                "answer_count": bucket["rating_n"],
                "chart": chart,
            })
        elif qtype == "choice":
            # Preserve option order from the catalogue when available.
            labels = [str(opt) for opt in bucket["options"]] if bucket["options"] else []
            for label in bucket["counts"]:
                if label not in labels:
                    labels.append(label)
            choice_questions.append({
                "question_id": bucket["question_id"],
                "code": bucket["code"],
                "title": display,
                "prompt": bucket["prompt"],
                "answer_count": sum(bucket["counts"].values()),
                "chart": [{"label": lab, "count": bucket["counts"].get(lab, 0)} for lab in labels],
            })
        elif qtype == "text":
            text_rows.extend(bucket["text_answers"])

    overall_n = len(rating_ratios)
    overall_avg = (sum(rating_ratios) / overall_n) if overall_n else None
    return {
        "overall": {
            "average": round(overall_avg, 4) if overall_avg is not None else None,
            "average_percent": round(overall_avg * 100, 1) if overall_avg is not None else None,
            "answer_count": overall_n,
        },
        "rating_questions": rating_questions,
        "choice_questions": choice_questions,
        "text_answers": sorted(
            text_rows,
            key=lambda row: (row.get("date") or "", row.get("module") or "", row.get("prompt") or ""),
            reverse=True,
        ),
    }


def _on_or_between(raw, start: date | None, end: date | None) -> bool:
    if start is None and end is None:
        return True
    if not raw:
        return False
    try:
        day = date.fromisoformat(str(raw)[:10])
    except ValueError:
        return False
    if start is not None and day < start:
        return False
    if end is not None and day > end:
        return False
    return True


def report_summary(
    user: dict,
    module_id: int | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    deadline_from: date | None = None,
    deadline_to: date | None = None,
) -> dict:
    if not _is_admin(user):
        raise FeedbackError(403, "This action requires the admin role.")
    if date_from and date_to and date_from > date_to:
        raise FeedbackError(400, "From date must be on or before the to date")
    if deadline_from and deadline_to and deadline_from > deadline_to:
        raise FeedbackError(400, "Deadline from date must be on or before the to date")
    rows = list_items(user, view="vendor", module_id=module_id)
    rows = [
        row for row in rows
        if _on_or_between(row.get("feedback_date"), date_from, date_to)
        and _on_or_between(row.get("deadline_date"), deadline_from, deadline_to)
    ]
    status_names = _active_status_names()
    closed_names = _closed_status_names()
    aging_names = _aging_status_names()
    sent = len(rows)
    received = sum(1 for row in rows if row.get("received_date"))
    resolved = sum(1 for row in rows if row.get("development_status") in closed_names)
    by_status = {status: 0 for status in status_names}
    by_priority: dict[str, int] = {}
    by_module: dict[str, int] = {}
    by_customer: dict[str, int] = {}
    buckets = {"0-7 days": 0, "8-14 days": 0, "15-30 days": 0, "31+ days": 0}
    aging_rows = []
    for row in rows:
        status = row.get("development_status") or _default_dev_status()
        by_status[status] = by_status.get(status, 0) + 1
        priority = row.get("priority") or "Medium"
        by_priority[priority] = by_priority.get(priority, 0) + 1
        module = row.get("module_name") or "Unknown"
        by_module[module] = by_module.get(module, 0) + 1
        customer = row.get("given_by") or "Unknown"
        by_customer[customer] = by_customer.get(customer, 0) + 1
        days = row.get("aging_days")
        if status not in aging_names or days is None:
            continue
        if days <= 7:
            buckets["0-7 days"] += 1
        elif days <= 14:
            buckets["8-14 days"] += 1
        elif days <= 30:
            buckets["15-30 days"] += 1
        else:
            buckets["31+ days"] += 1
        aging_rows.append(row)

    def chart(mapping, preserve_order=False):
        items = mapping.items() if preserve_order else sorted(mapping.items(), key=lambda pair: (-pair[1], pair[0]))
        return [{"name": key, "label": key, "count": value} for key, value in items]

    with connection() as conn, _cursor(conn) as cur:
        survey = _survey_report(
            cur,
            module_id=module_id,
            date_from=date_from,
            date_to=date_to,
            deadline_from=deadline_from,
            deadline_to=deadline_to,
        )

    return {
        "totals": {
            "sent_by_customer": sent,
            "received": received,
            "resolved": resolved,
            "open": sent - resolved,
        },
        "chart_status": chart(by_status, preserve_order=True),
        "chart_priority": chart(by_priority),
        "chart_module": chart(by_module),
        "chart_customer": chart(by_customer),
        "chart_aging": [{"name": key, "label": key, "count": value} for key, value in buckets.items()],
        "aging": sorted(aging_rows, key=lambda row: row.get("aging_days") or 0, reverse=True),
        "details": rows,
        "survey": survey,
    }


def image_file(user: dict, item_id: int, slot: int) -> tuple[Path, str, str | None]:
    if slot < 1:
        raise FeedbackError(400, "Invalid image slot")
    with connection() as conn, _cursor(conn) as cur:
        cur.execute(
            """
            SELECT img.stored_filename, img.original_filename, img.content_type, img.content, b.entered_by_id
            FROM feedback_item_images img
            JOIN feedback_items i ON i.id = img.item_id
            JOIN feedback_batches b ON b.id = i.batch_id
            WHERE img.item_id = %s AND img.slot = %s AND i.deleted_at IS NULL
            """,
            (item_id, slot),
        )
        row = cur.fetchone()
    if not row:
        raise FeedbackError(404, "Image not found")
    if not _owns(user, row["entered_by_id"]):
        raise FeedbackError(403, "You can only open images on feedback you submitted.")
    path = _image_disk_path(item_id, row["stored_filename"])
    if path is None and row.get("content"):
        _write_image_file(item_id, row["stored_filename"], bytes(row["content"]))
        path = _image_disk_path(item_id, row["stored_filename"])
    if path is None:
        raise FeedbackError(404, "Image file missing")
    # Never serve the stored (client-supplied) type: older rows may say text/html or image/svg+xml.
    with open(path, "rb") as fh:
        sniffed = sniff_image_type(fh.read(16))
    return path, row["original_filename"], sniffed


def _delete_item_files(item_id: int) -> None:
    dest = _UPLOAD_DIR / str(item_id)
    if not dest.is_dir():
        return
    for name in dest.iterdir():
        try:
            name.unlink()
        except OSError:
            pass
    try:
        dest.rmdir()
    except OSError:
        pass


def active_module_names() -> list[dict]:
    return list_modules(include_archived=False)
