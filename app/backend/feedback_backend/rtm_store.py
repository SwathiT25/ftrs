"""Requirements traceability (RTM) rows, phases, and completion timing.

Lives next to customer feedback and writes the same audit log. It does not
read or write feedback items. The compliance-matrix seed runs once, the first
time this module is used and the table is still empty.
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import date, datetime
from pathlib import Path

import psycopg2
from psycopg2 import errorcodes

from . import admin_store
from .customer_store import FeedbackError, _cursor, _iso, _parse_date, india_today
from .store import connection

logger = logging.getLogger("backend.feedback_rtm")

_SEED_PATH = Path(__file__).resolve().parent / "data" / "rtm_seed.json"
_seed_lock = threading.Lock()
_seeded = False

_SORTS = {
    "rtm_no": "i.rtm_no",
    "feature": "lower(i.feature)",
    "category": "lower(i.category)",
    "phase": "p.sort_order",
    "status": "lower(i.development_status)",
    "deadline": "i.deadline_date",
    "started": "i.status_started_on",
}

_TEXT_LIMITS = {
    "rsqr_ref": 120,
    "feature": 500,
    "category": 40,
    "requirement_text": 20000,
    "delivery_notes": 20000,
    "developer_remarks": 20000,
    "general_remarks": 20000,
    "test_cases": 4000,
}


def completion_days(opened_on: date | None, closed_on: date | None) -> int | None:
    """Calendar days from the day the row was opened to the day it was closed."""
    if opened_on is None or closed_on is None:
        return None
    return max(0, (closed_on - opened_on).days)


def ensure_seed() -> None:
    """Insert the compliance-matrix rows when the table has never been filled."""
    global _seeded
    if _seeded:
        return
    with _seed_lock:
        if _seeded:
            return
        payload = json.loads(_SEED_PATH.read_text(encoding="utf-8"))
        items = payload.get("items") or []
        with connection() as conn, _cursor(conn) as cur:
            cur.execute("SELECT COUNT(*) AS n FROM rtm_items")
            if int(cur.fetchone()["n"]) > 0:
                _seeded = True
                return
            cur.execute("SELECT id, code FROM rtm_phases")
            phases = {row["code"]: int(row["id"]) for row in cur.fetchall()}
            today = india_today()
            inserted = 0
            for item in items:
                phase_code = item.get("phase")
                phase_id = phases.get(phase_code) if phase_code else None
                cur.execute(
                    """
                    INSERT INTO rtm_items (
                        rtm_no, rsqr_ref, feature, category, requirement_text, delivery_notes,
                        phase_id, development_status, status_started_on, opened_on,
                        developer_remarks, general_remarks
                    )
                    SELECT %s, %s, %s, %s, %s, %s, %s, 'Open', %s, %s, %s, %s
                    WHERE NOT EXISTS (SELECT 1 FROM rtm_items WHERE rtm_no = %s)
                    RETURNING id
                    """,
                    (
                        int(item["rtm_no"]),
                        item.get("rsqr_ref") or "",
                        item.get("feature") or "",
                        item.get("category") or "",
                        item.get("requirement_text") or "",
                        item.get("delivery_notes") or "",
                        phase_id,
                        today,
                        today,
                        item.get("developer_remarks") or "",
                        item.get("general_remarks") or "",
                        int(item["rtm_no"]),
                    ),
                )
                row = cur.fetchone()
                if not row:
                    continue
                inserted += 1
                _write_history(
                    cur,
                    int(row["id"]),
                    status="Open",
                    previous=None,
                    remarks=item.get("developer_remarks") or "",
                    started_on=today,
                    user={"id": None, "username": "import"},
                )
            admin_store.audit(cur, {"id": None, "username": "import"}, "rtm.imported", "rtm_item", None, None, {
                "count": inserted,
                "source": payload.get("source") or "rtm_seed.json",
            })
            logger.info("seeded %s RTM rows", inserted)
        _seeded = True


def list_phases(*, status: str | None = None) -> list[dict]:
    ensure_seed()
    filt = (status or "active").strip().lower()
    if filt not in ("active", "archived", "all"):
        raise FeedbackError(400, "status must be active, archived, or all")
    with connection() as conn, _cursor(conn) as cur:
        sql = """
            SELECT id, code, name, description, status, sort_order, created_at, updated_at
            FROM rtm_phases
        """
        params: list = []
        if filt != "all":
            sql += " WHERE status = %s"
            params.append(filt)
        sql += " ORDER BY sort_order, code"
        cur.execute(sql, params)
        return [_phase_out(row) for row in cur.fetchall()]


def create_phase(user: dict, code: str, name: str, description: str, status: str, sort_order: int) -> dict:
    cleaned, label, record_status = _phase_fields(code, name, status)
    try:
        with connection() as conn, _cursor(conn) as cur:
            cur.execute(
                """
                INSERT INTO rtm_phases (code, name, description, status, sort_order, created_by_id)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id, code, name, description, status, sort_order, created_at, updated_at
                """,
                (cleaned, label, (description or "").strip(), record_status, int(sort_order or 0), user.get("id")),
            )
            row = cur.fetchone()
            admin_store.audit(cur, user, "rtm_phase.created", "rtm_phase", int(row["id"]), None, {
                "code": row["code"],
                "name": row["name"],
                "status": row["status"],
            })
            return _phase_out(row)
    except psycopg2.Error as exc:
        if exc.pgcode == errorcodes.UNIQUE_VIOLATION:
            raise FeedbackError(400, "Phase code must be unique") from exc
        raise


def update_phase(user: dict, phase_id: int, data: dict) -> dict:
    with connection() as conn, _cursor(conn) as cur:
        cur.execute(
            """
            SELECT id, code, name, description, status, sort_order, created_at, updated_at
            FROM rtm_phases WHERE id = %s
            """,
            (phase_id,),
        )
        existing = cur.fetchone()
        if not existing:
            raise FeedbackError(404, "Phase not found")
        code = data.get("code", existing["code"])
        name = data.get("name", existing["name"])
        description = data.get("description", existing["description"])
        status = data.get("status", existing["status"])
        sort_order = data.get("sort_order", existing["sort_order"])
        cleaned, label, record_status = _phase_fields(code, name, status)
        try:
            cur.execute(
                """
                UPDATE rtm_phases
                SET code = %s, name = %s, description = %s, status = %s,
                    sort_order = %s, updated_at = now()
                WHERE id = %s
                RETURNING id, code, name, description, status, sort_order, created_at, updated_at
                """,
                (cleaned, label, (description or "").strip(), record_status, int(sort_order or 0), phase_id),
            )
        except psycopg2.Error as exc:
            if exc.pgcode == errorcodes.UNIQUE_VIOLATION:
                raise FeedbackError(400, "Phase code must be unique") from exc
            raise
        row = cur.fetchone()
        changes = {}
        for key, label_key in (("code", "code"), ("name", "name"), ("description", "description"), ("status", "status"), ("sort_order", "sort_order")):
            before = existing[key]
            after = row[key]
            if before != after:
                changes[label_key] = {"from": before, "to": after}
        admin_store.audit(cur, user, "rtm_phase.updated", "rtm_phase", phase_id, None, {
            "code": row["code"],
            "changes": changes,
        })
        return _phase_out(row)


def archive_phase(user: dict, phase_id: int) -> dict:
    return update_phase(user, phase_id, {"status": "archived"})


def list_items(
    *,
    search: str = "",
    categories: list[str] | None = None,
    phases: list[str] | None = None,
    statuses: list[str] | None = None,
    deadline_from: date | None = None,
    deadline_to: date | None = None,
    sort: str = "rtm_no",
    order: str = "asc",
    page: int = 1,
    page_size: int = 25,
    unpaged: bool = False,
) -> dict:
    ensure_seed()
    where = ["1=1"]
    params: list = []
    text = (search or "").strip()
    if text:
        like = f"%{text}%"
        where.append(
            "("
            "i.rtm_no::text ILIKE %s OR i.rsqr_ref ILIKE %s OR i.feature ILIKE %s "
            "OR i.category ILIKE %s OR i.requirement_text ILIKE %s OR i.delivery_notes ILIKE %s "
            "OR i.developer_remarks ILIKE %s OR i.general_remarks ILIKE %s OR i.test_cases ILIKE %s "
            "OR COALESCE(p.code, '') ILIKE %s"
            ")"
        )
        params.extend([like] * 10)
    cats = [c.strip() for c in (categories or []) if str(c).strip()]
    if cats:
        where.append("i.category = ANY(%s)")
        params.append(cats)
    phase_ids, unassigned = _phase_filter(phases or [])
    if phase_ids and unassigned:
        where.append("(i.phase_id = ANY(%s) OR i.phase_id IS NULL)")
        params.append(phase_ids)
    elif phase_ids:
        where.append("i.phase_id = ANY(%s)")
        params.append(phase_ids)
    elif unassigned:
        where.append("i.phase_id IS NULL")
    names = [s.strip() for s in (statuses or []) if str(s).strip()]
    if names:
        where.append("i.development_status = ANY(%s)")
        params.append(names)
    if deadline_from:
        where.append("i.deadline_date >= %s")
        params.append(deadline_from)
    if deadline_to:
        where.append("i.deadline_date <= %s")
        params.append(deadline_to)
    sort_sql = _SORTS.get((sort or "").strip().lower(), _SORTS["rtm_no"])
    direction = "DESC" if (order or "").strip().lower() == "desc" else "ASC"
    where_sql = " AND ".join(where)
    with connection() as conn, _cursor(conn) as cur:
        cur.execute(f"SELECT COUNT(*) AS n FROM rtm_items i LEFT JOIN rtm_phases p ON p.id = i.phase_id WHERE {where_sql}", params)
        total = int(cur.fetchone()["n"])
        if unpaged:
            size = total or 1
            number = 1
            pages = 1
            cur.execute(
                _SELECT + f" WHERE {where_sql} ORDER BY {sort_sql} {direction}, i.rtm_no ASC",
                params,
            )
        else:
            size = max(1, min(int(page_size or 25), 100))
            number = max(1, int(page or 1))
            pages = max(1, (total + size - 1) // size)
            number = min(number, pages)
            cur.execute(
                _SELECT + f" WHERE {where_sql} ORDER BY {sort_sql} {direction}, i.rtm_no ASC LIMIT %s OFFSET %s",
                [*params, size, (number - 1) * size],
            )
        items = [_item_out(row) for row in cur.fetchall()]
        cur.execute(
            """
            SELECT DISTINCT category FROM rtm_items
            WHERE btrim(category) <> '' ORDER BY category
            """
        )
        categories_out = [row["category"] for row in cur.fetchall()]
        cur.execute(
            """
            SELECT DISTINCT development_status FROM rtm_items
            WHERE btrim(development_status) <> '' ORDER BY development_status
            """
        )
        statuses_out = [row["development_status"] for row in cur.fetchall()]
    return {
        "items": items,
        "total": total,
        "page": number,
        "page_size": size,
        "pages": pages,
        "categories": categories_out,
        "statuses": statuses_out,
    }


_EXPORT_COLUMNS = (
    ("RTM #", "rtm_no", 12, False),
    ("RSQR ref", "rsqr_ref", 16, False),
    ("Feature / capability", "feature", 36, False),
    ("Category", "category", 14, False),
    ("Requirement", "requirement_text", 50, False),
    ("Delivery notes", "delivery_notes", 40, False),
    ("Phase", "phase_code", 12, False),
    ("Status", "development_status", 20, False),
    ("Status start", "status_started_on", 16, True),
    ("Deadline", "deadline_date", 16, True),
    ("Developer remarks", "developer_remarks", 40, False),
    ("General remarks", "general_remarks", 40, False),
    ("Test cases", "test_cases", 28, False),
)


def _sheet_text(value) -> str:
    text = "" if value is None else str(value)
    if text[:1] in ("=", "+", "-", "@"):
        return "'" + text
    return text


def _sheet_date(value) -> str:
    text = str(value or "").strip()
    if len(text) >= 10 and text[4:5] == "-" and text[7:8] == "-":
        return f"{text[8:10]}/{text[5:7]}/{text[0:4]}"
    return text


def build_workbook(items: list[dict]) -> tuple[bytes, str]:
    """Excel of the RTM grid columns, one row per requirement."""
    import io

    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
        from openpyxl.utils import get_column_letter
    except ImportError as exc:
        raise FeedbackError(503, "Excel support is not installed (openpyxl).") from exc

    wb = Workbook()
    ws = wb.active
    ws.title = "RTM"
    header_fill = PatternFill("solid", fgColor="0D61AE")
    header_font = Font(color="FFFFFF", bold=True)
    thin = Border(
        left=Side(style="thin", color="D0D7DE"),
        right=Side(style="thin", color="D0D7DE"),
        top=Side(style="thin", color="D0D7DE"),
        bottom=Side(style="thin", color="D0D7DE"),
    )
    wrap = Alignment(vertical="top", wrap_text=True)
    for col, (title, _key, width, _is_date) in enumerate(_EXPORT_COLUMNS, start=1):
        cell = ws.cell(1, col, title)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = thin
        ws.column_dimensions[get_column_letter(col)].width = width
    for index, item in enumerate(items or [], start=2):
        for col, (_title, key, _width, is_date) in enumerate(_EXPORT_COLUMNS, start=1):
            raw = item.get(key)
            if key == "rtm_no":
                value = int(raw) if raw not in (None, "") else ""
            elif is_date:
                value = _sheet_date(raw)
            else:
                value = _sheet_text(raw or "")
            cell = ws.cell(index, col, value)
            cell.border = thin
            cell.alignment = wrap
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(_EXPORT_COLUMNS))}{max(1, len(items or []) + 1)}"
    ws.row_dimensions[1].height = 22
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), f"rtm_{india_today().strftime('%d-%m-%Y')}.xlsx"


def create_item(user: dict, data: dict) -> dict:
    ensure_seed()
    with connection() as conn, _cursor(conn) as cur:
        values = _prepare(cur, data, current=None)
        try:
            cur.execute(
                """
                INSERT INTO rtm_items (
                    rtm_no, rsqr_ref, feature, category, requirement_text, delivery_notes,
                    phase_id, development_status, status_started_on, opened_on, deadline_date,
                    developer_remarks, general_remarks, test_cases, closed_on, created_by_id
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    values["rtm_no"], values["rsqr_ref"], values["feature"], values["category"],
                    values["requirement_text"], values["delivery_notes"], values["phase_id"],
                    values["development_status"], values["status_started_on"], values["opened_on"],
                    values["deadline_date"], values["developer_remarks"], values["general_remarks"],
                    values["test_cases"], values["closed_on"], user.get("id"),
                ),
            )
        except psycopg2.Error as exc:
            if exc.pgcode == errorcodes.UNIQUE_VIOLATION:
                raise FeedbackError(400, "RTM number is already in use") from exc
            raise
        item_id = int(cur.fetchone()["id"])
        _write_history(
            cur, item_id,
            status=values["development_status"],
            previous=None,
            remarks=values["developer_remarks"],
            started_on=values["status_started_on"],
            user=user,
        )
        row = _fetch(cur, item_id)
        admin_store.audit(cur, user, "rtm.created", "rtm_item", item_id, None, {
            "rtm_no": row["rtm_no"],
            "feature": row["feature"],
            "phase": row["phase_code"],
            "development_status": row["development_status"],
        })
        return _item_out(row)


def update_item(user: dict, item_id: int, data: dict) -> dict:
    with connection() as conn, _cursor(conn) as cur:
        current = _fetch(cur, item_id)
        if not current:
            raise FeedbackError(404, "RTM row not found")
        values = _prepare(cur, data, current=current)
        try:
            cur.execute(
                """
                UPDATE rtm_items
                SET rtm_no = %s, rsqr_ref = %s, feature = %s, category = %s,
                    requirement_text = %s, delivery_notes = %s, phase_id = %s,
                    development_status = %s, status_started_on = %s, opened_on = %s,
                    deadline_date = %s, developer_remarks = %s, general_remarks = %s,
                    test_cases = %s, closed_on = %s, updated_at = now()
                WHERE id = %s
                """,
                (
                    values["rtm_no"], values["rsqr_ref"], values["feature"], values["category"],
                    values["requirement_text"], values["delivery_notes"], values["phase_id"],
                    values["development_status"], values["status_started_on"], values["opened_on"],
                    values["deadline_date"], values["developer_remarks"], values["general_remarks"],
                    values["test_cases"], values["closed_on"], item_id,
                ),
            )
        except psycopg2.Error as exc:
            if exc.pgcode == errorcodes.UNIQUE_VIOLATION:
                raise FeedbackError(400, "RTM number is already in use") from exc
            raise
        if (
            values["development_status"] != current["development_status"]
            or values["developer_remarks"] != (current["developer_remarks"] or "")
            or values["status_started_on"] != current["status_started_on"]
        ):
            _write_history(
                cur, item_id,
                status=values["development_status"],
                previous=current["development_status"],
                remarks=values["developer_remarks"],
                started_on=values["status_started_on"],
                user=user,
            )
        row = _fetch(cur, item_id)
        admin_store.audit(cur, user, "rtm.updated", "rtm_item", item_id, None, {
            "rtm_no": row["rtm_no"],
            "changes": _item_changes(current, row),
        })
        return _item_out(row)


def item_history(item_id: int) -> dict:
    with connection() as conn, _cursor(conn) as cur:
        if not _fetch(cur, item_id):
            raise FeedbackError(404, "RTM row not found")
        cur.execute(
            """
            SELECT status, previous_status, developer_remarks, started_on,
                   actor_username, created_at
            FROM rtm_status_history
            WHERE rtm_item_id = %s
            ORDER BY created_at DESC, id DESC
            """,
            (item_id,),
        )
        history = []
        for row in cur.fetchall():
            history.append({
                "at": _iso(row["created_at"]),
                "status": row["status"] or "",
                "previous_status": row["previous_status"] or "",
                "remarks": row["developer_remarks"] or "",
                "started_on": _iso(row["started_on"]),
                "actor": row["actor_username"] or "",
            })
        return {"history": history}


def report() -> dict:
    ensure_seed()
    today = india_today()
    with connection() as conn, _cursor(conn) as cur:
        cur.execute(
            """
            SELECT i.rtm_no, i.feature, i.category, i.development_status,
                   i.opened_on, i.closed_on, i.deadline_date, i.status_started_on,
                   p.code AS phase_code, s.is_closed
            FROM rtm_items i
            LEFT JOIN rtm_phases p ON p.id = i.phase_id
            LEFT JOIN feedback_statuses s ON s.name = i.development_status
            """
        )
        rows = cur.fetchall()
        cur.execute(
            """
            SELECT code, name, sort_order FROM rtm_phases
            WHERE status <> 'archived'
            ORDER BY sort_order, code
            """
        )
        phase_rows = cur.fetchall()
    by_phase = {
        row["code"]: {
            "code": row["code"],
            "name": row["name"] or row["code"],
            "total": 0,
            "closed": 0,
            "days": [],
        }
        for row in phase_rows
    }
    unassigned = {"code": "", "name": "No phase", "total": 0, "closed": 0, "days": []}
    by_status: dict[str, int] = {}
    by_category: dict[str, int] = {}
    completed = []
    overdue = 0
    for row in rows:
        closed_flag = bool(row["is_closed"]) or row["closed_on"] is not None
        bucket = by_phase.get(row["phase_code"]) if row["phase_code"] else None
        if bucket is None:
            bucket = unassigned
        bucket["total"] += 1
        status_name = row["development_status"] or "Open"
        by_status[status_name] = by_status.get(status_name, 0) + 1
        category = row["category"] or "—"
        by_category[category] = by_category.get(category, 0) + 1
        days = completion_days(row["opened_on"], row["closed_on"])
        if closed_flag:
            bucket["closed"] += 1
            if days is not None:
                bucket["days"].append(days)
                completed.append({
                    "rtm_no": int(row["rtm_no"]),
                    "feature": row["feature"] or "",
                    "phase": row["phase_code"] or "",
                    "status": status_name,
                    "opened_on": _iso(row["opened_on"]),
                    "closed_on": _iso(row["closed_on"]),
                    "days_to_complete": days,
                })
        elif row["deadline_date"] and row["deadline_date"] < today:
            overdue += 1
    completed.sort(key=lambda item: (-item["days_to_complete"], item["rtm_no"]))
    all_days = [item["days_to_complete"] for item in completed]

    def _pack(bucket):
        days = bucket["days"]
        return {
            "code": bucket["code"],
            "name": bucket["name"],
            "total": bucket["total"],
            "closed": bucket["closed"],
            "open": bucket["total"] - bucket["closed"],
            "avg_days": _avg(days),
        }

    phases_out = [_pack(by_phase[row["code"]]) for row in phase_rows if row["code"] in by_phase]
    if unassigned["total"]:
        phases_out.append(_pack(unassigned))
    return {
        "total": len(rows),
        "closed": sum(1 for row in rows if bool(row["is_closed"]) or row["closed_on"] is not None),
        "overdue": overdue,
        "avg_days_to_complete": _avg(all_days),
        "median_days_to_complete": _median(all_days),
        "by_phase": phases_out,
        "by_status": [{"status": name, "count": count} for name, count in sorted(by_status.items())],
        "by_category": [{"category": name, "count": count} for name, count in sorted(by_category.items())],
        "completed": completed,
    }


_SELECT = """
    SELECT i.id, i.rtm_no, i.rsqr_ref, i.feature, i.category, i.requirement_text,
           i.delivery_notes, i.phase_id, p.code AS phase_code, p.name AS phase_name,
           i.development_status, i.status_started_on, i.opened_on, i.deadline_date,
           i.developer_remarks, i.general_remarks, i.test_cases, i.closed_on, i.created_at, i.updated_at,
           s.is_closed, s.deadline_mandatory, s.resolution_remarks_required
    FROM rtm_items i
    LEFT JOIN rtm_phases p ON p.id = i.phase_id
    LEFT JOIN feedback_statuses s ON s.name = i.development_status
"""


def _fetch(cur, item_id: int):
    cur.execute(_SELECT + " WHERE i.id = %s", (item_id,))
    return cur.fetchone()


def _phase_out(row) -> dict:
    return {
        "id": int(row["id"]),
        "code": row["code"],
        "name": row["name"] or "",
        "description": row["description"] or "",
        "status": row["status"],
        "sort_order": int(row["sort_order"] or 0),
        "created_at": _iso(row["created_at"]),
        "updated_at": _iso(row["updated_at"]),
    }


def _item_out(row) -> dict:
    today = india_today()
    opened = row["opened_on"]
    closed = row["closed_on"]
    started = row["status_started_on"]
    is_closed = bool(row.get("is_closed")) or closed is not None
    days = completion_days(opened, closed if is_closed else None)
    in_status = None
    if started:
        end = closed if is_closed and closed else today
        in_status = max(0, (end - started).days)
    deadline = row["deadline_date"]
    return {
        "id": int(row["id"]),
        "rtm_no": int(row["rtm_no"]),
        "rsqr_ref": row["rsqr_ref"] or "",
        "feature": row["feature"] or "",
        "category": row["category"] or "",
        "requirement_text": row["requirement_text"] or "",
        "delivery_notes": row["delivery_notes"] or "",
        "phase_id": int(row["phase_id"]) if row["phase_id"] is not None else None,
        "phase_code": row.get("phase_code") or "",
        "phase_name": row.get("phase_name") or "",
        "development_status": row["development_status"] or "",
        "status_started_on": _iso(started),
        "opened_on": _iso(opened),
        "deadline_date": _iso(deadline),
        "developer_remarks": row["developer_remarks"] or "",
        "general_remarks": row["general_remarks"] or "",
        "test_cases": row.get("test_cases") or "",
        "closed_on": _iso(closed),
        "is_closed": is_closed,
        "is_overdue": bool(deadline and not is_closed and deadline < today),
        "days_to_complete": days,
        "days_in_status": in_status,
        "created_at": _iso(row["created_at"]),
        "updated_at": _iso(row["updated_at"]),
    }


def _prepare(cur, data: dict, current) -> dict:
    rtm_no = data.get("rtm_no", current["rtm_no"] if current else None)
    try:
        rtm_no = int(rtm_no)
    except (TypeError, ValueError) as exc:
        raise FeedbackError(400, "RTM number is required") from exc
    if rtm_no < 1 or rtm_no > 1_000_000:
        raise FeedbackError(400, "RTM number must be between 1 and 1000000")
    feature = _clip(data.get("feature", current["feature"] if current else ""), "feature", "Feature / capability")
    if not feature:
        raise FeedbackError(400, "Feature / capability is required")
    status_name = str(data.get("development_status", current["development_status"] if current else "Open") or "").strip()
    if not status_name:
        status_name = "Open"
    rule = _status_rule(cur, status_name)
    same_status = current is not None and status_name == current["development_status"]
    if rule is None and not same_status:
        raise FeedbackError(400, "Choose a status from the status master")
    if rule is not None and rule["status"] == "archived" and not same_status:
        raise FeedbackError(400, "That status is archived")
    if rule is not None and not rule["applies_to_rtm"] and not same_status:
        raise FeedbackError(400, "That status is not marked applicable to RTM management")
    started = _parse_date(data.get("status_started_on")) if "status_started_on" in data else None
    if started is None:
        started = current["status_started_on"] if current and "status_started_on" not in data else None
    if started is None:
        started = india_today()
    if current and status_name != current["development_status"] and data.get("status_started_on") in (None, ""):
        started = india_today()
    deadline = _parse_date(data.get("deadline_date")) if "deadline_date" in data else (current["deadline_date"] if current else None)
    remarks = _clip(
        data.get("developer_remarks", current["developer_remarks"] if current else ""),
        "developer_remarks",
        "Developer remarks",
    )
    if rule and rule["deadline_mandatory"] and deadline is None:
        raise FeedbackError(400, f'Deadline date is required for status "{status_name}"')
    if rule and rule["resolution_remarks_required"] and not remarks:
        raise FeedbackError(400, f'Developer remarks are required for status "{status_name}"')
    phase_id = data.get("phase_id", current["phase_id"] if current else None)
    if phase_id in ("", None):
        phase_id = None
    else:
        try:
            phase_id = int(phase_id)
        except (TypeError, ValueError) as exc:
            raise FeedbackError(400, "Phase was not found") from exc
        cur.execute("SELECT id, status FROM rtm_phases WHERE id = %s", (phase_id,))
        phase = cur.fetchone()
        if not phase:
            raise FeedbackError(404, "Phase was not found")
        same_phase = current is not None and phase_id == current["phase_id"]
        if phase["status"] == "archived" and not same_phase:
            raise FeedbackError(400, "That phase is archived")
    is_closed = bool(rule["is_closed"]) if rule else bool(current and current["closed_on"])
    # Opened day is the earliest status start. Backdating the start pulls it
    # earlier; a later status does not move it forward, so "days to complete"
    # stays the span from first start to close.
    opened = current["opened_on"] if current and current["opened_on"] else started
    if current is None or opened is None:
        opened = started
    elif started and started < opened:
        opened = started
    closed_on = current["closed_on"] if current else None
    if is_closed:
        status_changed = current and status_name != current["development_status"]
        start_changed = current and started != current["status_started_on"]
        if closed_on is None or status_changed or start_changed:
            closed_on = started
    else:
        closed_on = None
    return {
        "rtm_no": rtm_no,
        "rsqr_ref": _clip(data.get("rsqr_ref", current["rsqr_ref"] if current else ""), "rsqr_ref", "RSQR ref"),
        "feature": feature,
        "category": _clip(data.get("category", current["category"] if current else ""), "category", "Category"),
        "requirement_text": _clip(data.get("requirement_text", current["requirement_text"] if current else ""), "requirement_text", "Requirement"),
        "delivery_notes": _clip(data.get("delivery_notes", current["delivery_notes"] if current else ""), "delivery_notes", "Delivery notes"),
        "phase_id": phase_id,
        "development_status": status_name,
        "status_started_on": started,
        "opened_on": opened,
        "deadline_date": deadline,
        "developer_remarks": remarks,
        "general_remarks": _clip(data.get("general_remarks", current["general_remarks"] if current else ""), "general_remarks", "General remarks"),
        "test_cases": _test_cases(data.get("test_cases", (current or {}).get("test_cases", ""))),
        "closed_on": closed_on,
    }


def _status_rule(cur, name: str):
    cur.execute(
        """
        SELECT name, status, is_closed, applies_to_rtm,
               deadline_mandatory, resolution_remarks_required
        FROM feedback_statuses
        WHERE name = %s
        """,
        (name,),
    )
    return cur.fetchone()


def _test_cases(value) -> str:
    """Keep a comma-separated list, with each value trimmed and empty slots dropped."""
    parts = [part.strip() for part in str(value or "").split(",")]
    text = ", ".join(part for part in parts if part)
    limit = _TEXT_LIMITS["test_cases"]
    if len(text) > limit:
        raise FeedbackError(400, f"Test cases must be at most {limit} characters")
    return text


def _clip(value, key: str, label: str) -> str:
    text = str(value or "").strip()
    limit = _TEXT_LIMITS[key]
    if len(text) > limit:
        raise FeedbackError(400, f"{label} must be at most {limit} characters")
    return text


def _phase_fields(code: str, name: str, status: str) -> tuple[str, str, str]:
    cleaned = (code or "").strip()
    if not cleaned:
        raise FeedbackError(400, "Phase code is required")
    if len(cleaned) > 20:
        raise FeedbackError(400, "Phase code must be at most 20 characters")
    label = (name or "").strip() or cleaned
    if len(label) > 200:
        raise FeedbackError(400, "Phase name must be at most 200 characters")
    record_status = (status or "active").strip()
    if record_status not in ("active", "archived"):
        raise FeedbackError(400, "Status must be active or archived")
    return cleaned, label, record_status


def _phase_filter(raw: list[str]) -> tuple[list[int], bool]:
    ids: list[int] = []
    unassigned = False
    for value in raw:
        text = str(value).strip()
        if not text:
            continue
        if text.lower() == "none":
            unassigned = True
            continue
        try:
            ids.append(int(text))
        except ValueError as exc:
            raise FeedbackError(400, "Phase filter must be an id") from exc
    return ids, unassigned


def _write_history(cur, item_id: int, *, status: str, previous, remarks: str, started_on, user: dict) -> None:
    cur.execute(
        """
        INSERT INTO rtm_status_history
            (rtm_item_id, status, previous_status, developer_remarks, started_on, actor_user_id, actor_username)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        """,
        (
            item_id,
            status,
            previous,
            remarks or "",
            started_on,
            user.get("id"),
            (user.get("username") or user.get("full_name") or "")[:200] or None,
        ),
    )


def _item_changes(before, after) -> dict:
    fields = (
        ("rtm_no", "rtm_no"),
        ("rsqr_ref", "rsqr_ref"),
        ("feature", "feature"),
        ("category", "category"),
        ("requirement_text", "requirement_text"),
        ("delivery_notes", "delivery_notes"),
        ("phase_code", "phase"),
        ("development_status", "development_status"),
        ("status_started_on", "status_started_on"),
        ("deadline_date", "deadline_date"),
        ("developer_remarks", "developer_remarks"),
        ("general_remarks", "general_remarks"),
        ("test_cases", "test_cases"),
    )
    changes = {}
    for key, label in fields:
        left = before.get(key)
        right = after.get(key)
        if isinstance(left, (date, datetime)):
            left = _iso(left)
        if isinstance(right, (date, datetime)):
            right = _iso(right)
        if (left or "") == (right or "") and left == right:
            continue
        if left == right:
            continue
        changes[label] = {"from": left if left is not None else "", "to": right if right is not None else ""}
    return changes


def _avg(values: list[int]):
    if not values:
        return None
    return round(sum(values) / len(values), 1)


def _median(values: list[int]):
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return round((ordered[mid - 1] + ordered[mid]) / 2, 1)
