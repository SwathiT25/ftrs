"""Meeting Notes staging store.

Notes live outside ``feedback_items`` until an admin pushes them. Only
``description`` is required on create/update. Push allocates the next shared
feedback serial and writes ``source='meeting_notes'`` so Manage Feedback can
bifurcate when needed. ``dry_run=True`` on push validates and previews serials
without touching ``feedback_items`` or changing note status.
"""

from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import admin_store, customer_store
from .customer_store import (
    FeedbackError,
    MEETING_NOTE_SOURCE,
    MAX_IMAGE_BYTES,
    MAX_IMAGES,
    _cursor,
    _ensure_common_module,
    _iso,
    _module_lead,
    _next_serial,
    _parse_date,
    _reject_future_entry_date,
    account_name,
    india_today,
    sniff_image_type,
)
from .store import connection

logger = logging.getLogger("backend.feedback_meeting_notes")

_RASTER_TYPES = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}
_NOTE_UPLOAD_DIR = Path(__file__).resolve().parent / "uploads" / "meeting_notes"
_NOTE_DATA_UPLOAD_DIR = Path(__file__).resolve().parents[1] / "data" / "meeting_note_uploads"


def _is_admin(user: dict) -> bool:
    return customer_store._is_admin(user)


def _note_image_roots() -> list[Path]:
    roots = []
    if _NOTE_DATA_UPLOAD_DIR.parent.is_dir():
        roots.append(_NOTE_DATA_UPLOAD_DIR)
    roots.append(_NOTE_UPLOAD_DIR)
    return roots


def _write_note_image(note_id: int, stored_filename: str, content: bytes) -> None:
    name = os.path.basename(stored_filename or "")
    if not name:
        return
    for root in _note_image_roots():
        try:
            dest = root / str(note_id)
            dest.mkdir(parents=True, exist_ok=True)
            (dest / name).write_bytes(content)
            return
        except OSError:
            continue


def _save_note_image(cur, note_id: int, slot: int, upload: dict, user_id: int) -> None:
    content = upload.get("content") or b""
    if not content:
        return
    if len(content) > MAX_IMAGE_BYTES:
        raise FeedbackError(400, "Each image must be 8 MB or smaller")
    content_type = sniff_image_type(content)
    if content_type is None:
        raise FeedbackError(400, "Only PNG, JPEG, GIF or WebP images can be attached")
    original = os.path.basename(upload.get("filename") or "") or f"image_{slot}"
    ext = _RASTER_TYPES[content_type]
    stored = f"{slot}_{uuid.uuid4().hex}{ext}"
    _write_note_image(note_id, stored, content)
    cur.execute(
        """
        INSERT INTO feedback_meeting_note_images
            (note_id, slot, original_filename, stored_filename, content_type, file_size, uploaded_by, content)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (note_id, slot, original[:300], stored, content_type, len(content), user_id, content),
    )


def _load_note_images(cur, note_ids: list[int]) -> dict[int, list[dict]]:
    if not note_ids:
        return {}
    cur.execute(
        """
        SELECT id, note_id, slot, original_filename, stored_filename, content_type, file_size
        FROM feedback_meeting_note_images
        WHERE note_id = ANY(%s)
        ORDER BY note_id, slot, id
        """,
        (note_ids,),
    )
    out: dict[int, list[dict]] = {nid: [] for nid in note_ids}
    for row in cur.fetchall():
        note_id = int(row["note_id"])
        out.setdefault(note_id, []).append({
            "id": int(row["id"]),
            "slot": int(row["slot"]),
            "original_filename": row["original_filename"],
            "stored_filename": row["stored_filename"],
            "content_type": row["content_type"],
            "file_size": row["file_size"],
            "url": f"/api/feedback/meeting-notes/{note_id}/images/{row['id']}",
        })
    return out


def _note_out(row, images: list | None = None) -> dict:
    return {
        "id": int(row["id"]),
        "note_date": _iso(row.get("note_date")),
        "description": (row.get("description") or "").strip(),
        "given_by": row.get("given_by") or "",
        "deadline_date": _iso(row.get("deadline_date")),
        "action_by_owner": row.get("action_by_owner") or "",
        "module_id": int(row["module_id"]) if row.get("module_id") is not None else None,
        "module_name": row.get("module_name") or "",
        "meeting_name_id": (
            int(row["meeting_name_id"]) if row.get("meeting_name_id") is not None else None
        ),
        "meeting_name": (row.get("meeting_name") or "").strip(),
        "status": row.get("status") or "pending",
        "feedback_item_id": (
            int(row["feedback_item_id"]) if row.get("feedback_item_id") is not None else None
        ),
        "feedback_serial_no": row.get("feedback_serial_no"),
        "entered_by_id": int(row["entered_by_id"]) if row.get("entered_by_id") is not None else None,
        "entered_by": customer_store._display_name(
            row.get("entered_full_name"), row.get("entered_username")
        ),
        "created_at": _iso(row.get("created_at")),
        "updated_at": _iso(row.get("updated_at")),
        "images": images or [],
    }


def _ensure_meeting_name(cur, name, user_id: int | None):
    """Return master row for ``name``, creating it when missing. Empty → None."""
    text = (name or "").strip()
    if not text:
        return None
    if len(text) > 500:
        raise FeedbackError(400, "Meeting name is too long")
    cur.execute(
        """
        SELECT id, name
        FROM feedback_meeting_names
        WHERE lower(btrim(name)) = lower(btrim(%s))
        """,
        (text,),
    )
    existing = cur.fetchone()
    if existing:
        return existing
    cur.execute(
        """
        INSERT INTO feedback_meeting_names (name, created_by_id)
        SELECT %s, %s
        WHERE NOT EXISTS (
            SELECT 1 FROM feedback_meeting_names
            WHERE lower(btrim(name)) = lower(btrim(%s))
        )
        RETURNING id, name
        """,
        (text, user_id, text),
    )
    created = cur.fetchone()
    if created:
        return created
    cur.execute(
        """
        SELECT id, name
        FROM feedback_meeting_names
        WHERE lower(btrim(name)) = lower(btrim(%s))
        """,
        (text,),
    )
    return cur.fetchone()


def list_meeting_names(user: dict) -> list[dict]:
    if not _is_admin(user):
        raise FeedbackError(403, "This action requires the admin role.")
    with connection() as conn, _cursor(conn) as cur:
        cur.execute(
            """
            SELECT id, name, created_at, updated_at
            FROM feedback_meeting_names
            ORDER BY lower(btrim(name)), id
            """
        )
        return [
            {
                "id": int(row["id"]),
                "name": (row["name"] or "").strip(),
                "created_at": _iso(row.get("created_at")),
                "updated_at": _iso(row.get("updated_at")),
            }
            for row in cur.fetchall()
        ]


_NOTE_SELECT = """
    n.id, n.note_date, n.description, n.given_by, n.deadline_date,
    n.action_by_owner, n.module_id, n.meeting_name_id, n.status,
    n.feedback_item_id, n.feedback_serial_no, n.entered_by_id,
    n.created_at, n.updated_at,
    m.name AS module_name,
    mn.name AS meeting_name,
    eu.full_name AS entered_full_name,
    eu.username AS entered_username
"""

_NOTE_FROM = """
    FROM feedback_meeting_notes n
    LEFT JOIN feedback_modules m ON m.id = n.module_id
    LEFT JOIN feedback_meeting_names mn ON mn.id = n.meeting_name_id
    LEFT JOIN app_users eu ON eu.id = n.entered_by_id
"""


def _resolve_optional_module(cur, module_id):
    if module_id in (None, ""):
        return None
    try:
        mid = int(module_id)
    except (TypeError, ValueError) as exc:
        raise FeedbackError(400, "Invalid module") from exc
    cur.execute(
        "SELECT id, name, status FROM feedback_modules WHERE id = %s",
        (mid,),
    )
    module = cur.fetchone()
    if not module or module["status"] == "archived":
        raise FeedbackError(404, "Module not found")
    return module


def create_note(user: dict, spec: dict, uploads: list | None = None) -> dict:
    """Create one meeting note. Only description is required."""
    if not _is_admin(user):
        raise FeedbackError(403, "This action requires the admin role.")
    description = (spec.get("description") or "").strip()
    if not description:
        raise FeedbackError(400, "Description is required")
    if len(description) > 20000:
        raise FeedbackError(400, "Description is too long")
    note_date = _reject_future_entry_date(
        _parse_date(spec.get("note_date") or spec.get("date")),
        label="Meeting date",
    )
    deadline = _parse_date(spec.get("deadline_date") or spec.get("deadline"))
    given_by = (spec.get("given_by") or spec.get("raised_by") or "").strip() or None
    owner = (spec.get("action_by_owner") or spec.get("owner") or "").strip() or None
    meeting_name_raw = spec.get("meeting_name") if "meeting_name" in spec else spec.get("meeting")
    uploads = list(uploads or [])[:MAX_IMAGES]

    with connection() as conn, _cursor(conn) as cur:
        module = _resolve_optional_module(cur, spec.get("module_id"))
        meeting = _ensure_meeting_name(cur, meeting_name_raw, user.get("id"))
        cur.execute(
            """
            INSERT INTO feedback_meeting_notes (
                note_date, description, given_by, deadline_date, action_by_owner,
                module_id, meeting_name_id, status, entered_by_id
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'pending', %s)
            RETURNING id
            """,
            (
                note_date or india_today(),
                description,
                given_by,
                deadline,
                owner,
                int(module["id"]) if module else None,
                int(meeting["id"]) if meeting else None,
                user["id"],
            ),
        )
        note_id = int(cur.fetchone()["id"])
        for slot, upload in enumerate(uploads, start=1):
            _save_note_image(cur, note_id, slot, upload, user["id"])
        admin_store.audit(
            cur, user, "meeting_note.created", "meeting_note", note_id,
            int(module["id"]) if module else None,
            {"description": description[:500], "status": "pending"},
        )
        return get_note(user, note_id, cur=cur)


def update_note(user: dict, note_id: int, spec: dict, uploads: list | None = None) -> dict:
    """Edit a pending note. Pushed notes stay read-only here."""
    if not _is_admin(user):
        raise FeedbackError(403, "This action requires the admin role.")
    with connection() as conn, _cursor(conn) as cur:
        cur.execute(
            """
            SELECT id, status, module_id, description
            FROM feedback_meeting_notes
            WHERE id = %s
            """,
            (note_id,),
        )
        existing = cur.fetchone()
        if not existing:
            raise FeedbackError(404, "Meeting note not found")
        if existing["status"] == "pushed":
            raise FeedbackError(400, "This note was already pushed to feedback")

        sets: list[str] = []
        params: list = []
        if "description" in spec:
            description = (spec.get("description") or "").strip()
            if not description:
                raise FeedbackError(400, "Description is required")
            if len(description) > 20000:
                raise FeedbackError(400, "Description is too long")
            sets.append("description = %s")
            params.append(description)
        if "note_date" in spec or "date" in spec:
            sets.append("note_date = %s")
            params.append(_reject_future_entry_date(
                _parse_date(spec.get("note_date") or spec.get("date")),
                label="Meeting date",
            ))
        if "deadline_date" in spec or "deadline" in spec:
            sets.append("deadline_date = %s")
            params.append(_parse_date(spec.get("deadline_date") or spec.get("deadline")))
        if "given_by" in spec or "raised_by" in spec:
            sets.append("given_by = %s")
            params.append(
                (spec.get("given_by") or spec.get("raised_by") or "").strip() or None
            )
        if "action_by_owner" in spec or "owner" in spec:
            sets.append("action_by_owner = %s")
            params.append(
                (spec.get("action_by_owner") or spec.get("owner") or "").strip() or None
            )
        if "module_id" in spec:
            module = _resolve_optional_module(cur, spec.get("module_id"))
            sets.append("module_id = %s")
            params.append(int(module["id"]) if module else None)
        if "meeting_name" in spec or "meeting" in spec:
            meeting = _ensure_meeting_name(
                cur,
                spec.get("meeting_name") if "meeting_name" in spec else spec.get("meeting"),
                user.get("id"),
            )
            sets.append("meeting_name_id = %s")
            params.append(int(meeting["id"]) if meeting else None)

        if sets:
            sets.append("updated_at = now()")
            params.append(note_id)
            cur.execute(
                f"UPDATE feedback_meeting_notes SET {', '.join(sets)} WHERE id = %s",
                params,
            )

        uploads = list(uploads or [])[:MAX_IMAGES]
        if uploads:
            cur.execute(
                "SELECT COALESCE(MAX(slot), 0) AS n FROM feedback_meeting_note_images WHERE note_id = %s",
                (note_id,),
            )
            start = int(cur.fetchone()["n"]) + 1
            for offset, upload in enumerate(uploads):
                _save_note_image(cur, note_id, start + offset, upload, user["id"])

        admin_store.audit(
            cur, user, "meeting_note.updated", "meeting_note", note_id,
            existing.get("module_id"),
            {"fields": [s.split(" = ")[0] for s in sets if s != "updated_at = now()"]},
        )
        return get_note(user, note_id, cur=cur)


def get_note(user: dict, note_id: int, *, cur=None) -> dict:
    if not _is_admin(user):
        raise FeedbackError(403, "This action requires the admin role.")

    def _load(active_cur):
        active_cur.execute(
            f"""
            SELECT {_NOTE_SELECT}
            {_NOTE_FROM}
            WHERE n.id = %s
            """,
            (note_id,),
        )
        row = active_cur.fetchone()
        if not row:
            raise FeedbackError(404, "Meeting note not found")
        images = _load_note_images(active_cur, [note_id]).get(note_id, [])
        return _note_out(row, images)

    if cur is not None:
        return _load(cur)
    with connection() as conn, _cursor(conn) as active:
        return _load(active)


def list_notes(
    user: dict,
    *,
    status: str | None = None,
    page: int = 1,
    page_size: int = 10,
    search: str | None = None,
    meeting_name_id: int | None = None,
) -> dict:
    if not _is_admin(user):
        raise FeedbackError(403, "This action requires the admin role.")
    status_key = (status or "pending").strip().lower()
    if status_key == "all":
        status_filter = None
    elif status_key in ("pending", "pushed", "pushed_to_feedback"):
        status_filter = "pushed" if status_key.startswith("pushed") else "pending"
    else:
        raise FeedbackError(400, "status must be pending, pushed, or all")

    size = max(1, min(int(page_size or 10), 100))
    page_num = max(1, int(page or 1))
    where = ["TRUE"]
    params: list = []
    if status_filter:
        where.append("n.status = %s")
        params.append(status_filter)
    if meeting_name_id not in (None, ""):
        try:
            mid = int(meeting_name_id)
        except (TypeError, ValueError) as exc:
            raise FeedbackError(400, "Invalid meeting name") from exc
        where.append("n.meeting_name_id = %s")
        params.append(mid)
    needle = (search or "").strip()
    if needle:
        where.append(
            "(n.description ILIKE %s OR COALESCE(n.given_by, '') ILIKE %s "
            "OR COALESCE(n.action_by_owner, '') ILIKE %s OR COALESCE(m.name, '') ILIKE %s "
            "OR COALESCE(mn.name, '') ILIKE %s)"
        )
        like = f"%{needle}%"
        params.extend([like, like, like, like, like])
    where_sql = " AND ".join(where)

    with connection() as conn, _cursor(conn) as cur:
        cur.execute(
            f"""
            SELECT COUNT(*) AS n
            {_NOTE_FROM}
            WHERE {where_sql}
            """,
            params,
        )
        total = int(cur.fetchone()["n"])
        pages = max(1, (total + size - 1) // size) if total else 1
        if page_num > pages:
            page_num = pages
        offset = (page_num - 1) * size
        cur.execute(
            f"""
            SELECT {_NOTE_SELECT}
            {_NOTE_FROM}
            WHERE {where_sql}
            ORDER BY n.id DESC
            LIMIT %s OFFSET %s
            """,
            [*params, size, offset],
        )
        rows = cur.fetchall()
        note_ids = [int(row["id"]) for row in rows]
        images_by_note = _load_note_images(cur, note_ids)
        items = [_note_out(row, images_by_note.get(int(row["id"]), [])) for row in rows]
        return {
            "items": items,
            "total": total,
            "page": page_num,
            "page_size": size,
            "pages": pages,
        }


def get_note_image(user: dict, note_id: int, image_id: int) -> dict:
    if not _is_admin(user):
        raise FeedbackError(403, "This action requires the admin role.")
    with connection() as conn, _cursor(conn) as cur:
        cur.execute(
            """
            SELECT id, note_id, original_filename, stored_filename, content_type, content
            FROM feedback_meeting_note_images
            WHERE id = %s AND note_id = %s
            """,
            (image_id, note_id),
        )
        row = cur.fetchone()
        if not row:
            raise FeedbackError(404, "Image not found")
        content = row.get("content")
        if not content:
            name = os.path.basename(row["stored_filename"] or "")
            for root in _note_image_roots():
                path = root / str(note_id) / name
                if path.is_file():
                    content = path.read_bytes()
                    break
        if not content:
            raise FeedbackError(404, "Image file missing")
        return {
            "content": bytes(content),
            "content_type": row["content_type"] or "application/octet-stream",
            "filename": row["original_filename"] or "image",
        }


def _load_note_image_bytes(cur, note_id: int) -> list[dict]:
    cur.execute(
        """
        SELECT slot, original_filename, stored_filename, content_type, content
        FROM feedback_meeting_note_images
        WHERE note_id = %s
        ORDER BY slot, id
        """,
        (note_id,),
    )
    uploads = []
    for row in cur.fetchall():
        content = row.get("content")
        if not content:
            name = os.path.basename(row["stored_filename"] or "")
            for root in _note_image_roots():
                path = root / str(note_id) / name
                if path.is_file():
                    content = path.read_bytes()
                    break
        if not content:
            continue
        uploads.append({
            "filename": row["original_filename"],
            "content_type": row["content_type"],
            "content": bytes(content),
        })
    return uploads


def push_to_feedback(user: dict, note_ids: list[int], *, dry_run: bool = False) -> dict:
    """Promote pending meeting notes into feedback_items.

    Uses the shared serial continuum. Sets ``source='meeting_notes'`` and
    ``meeting_note_id`` so Manage Feedback can filter them. When ``dry_run``
    is true, validates and returns the serials that would be assigned without
    writing any feedback rows or marking notes pushed.
    """
    if not _is_admin(user):
        raise FeedbackError(403, "This action requires the admin role.")
    ids: list[int] = []
    seen: set[int] = set()
    for raw in note_ids or []:
        try:
            value = int(raw)
        except (TypeError, ValueError) as exc:
            raise FeedbackError(400, "note_ids must be integers") from exc
        if value in seen:
            continue
        seen.add(value)
        ids.append(value)
    if not ids:
        raise FeedbackError(400, "Select at least one meeting note")

    with connection() as conn, _cursor(conn) as cur:
        cur.execute(
            """
            SELECT
                n.id, n.note_date, n.description, n.given_by, n.deadline_date,
                n.action_by_owner, n.module_id, n.status, n.feedback_item_id,
                m.name AS module_name
            FROM feedback_meeting_notes n
            LEFT JOIN feedback_modules m ON m.id = n.module_id
            WHERE n.id = ANY(%s)
            ORDER BY n.id
            """,
            (ids,),
        )
        rows = cur.fetchall()
        found = {int(row["id"]): row for row in rows}
        missing = [nid for nid in ids if nid not in found]
        if missing:
            raise FeedbackError(404, f"Meeting note(s) not found: {', '.join(map(str, missing))}")
        already = [nid for nid in ids if found[nid]["status"] == "pushed"]
        if already:
            raise FeedbackError(
                400,
                f"Already pushed to feedback: {', '.join(map(str, already))}",
            )
        for nid in ids:
            if not (found[nid].get("description") or "").strip():
                raise FeedbackError(400, f"Meeting note #{nid} has no description")

        # Preview the next shared serials (same lock as live allocation).
        first_serial = _next_serial(cur, MEETING_NOTE_SOURCE)
        preview = []
        for index, nid in enumerate(ids):
            serial = first_serial if index == 0 else first_serial + index
            row = found[nid]
            module = None
            if row.get("module_id") is not None:
                cur.execute(
                    "SELECT id, name, status FROM feedback_modules WHERE id = %s",
                    (int(row["module_id"]),),
                )
                module = cur.fetchone()
            if not module or module.get("status") == "archived":
                module = _ensure_common_module(cur)
            preview.append({
                "note_id": nid,
                "serial_no": serial,
                "module_id": int(module["id"]),
                "module_name": module["name"],
                "description": (row["description"] or "").strip(),
                "given_by": (row.get("given_by") or "").strip() or account_name(user),
                "action_by_owner": (row.get("action_by_owner") or "").strip() or None,
                "deadline_date": _iso(row.get("deadline_date")),
                "note_date": _iso(row.get("note_date")),
                "source": MEETING_NOTE_SOURCE,
            })

        if dry_run:
            # Release the advisory lock by rolling back — connection() would
            # commit otherwise. Caller still gets the preview; no feedback rows.
            conn.rollback()
            return {
                "dry_run": True,
                "pushed": False,
                "count": len(preview),
                "items": preview,
                "message": (
                    f"Would push {len(preview)} note(s) as feedback "
                    f"#{preview[0]['serial_no']}"
                    + (f"–#{preview[-1]['serial_no']}" if len(preview) > 1 else "")
                    + " without writing to feedback."
                ),
            }

        now = datetime.now(timezone.utc)
        today = india_today()
        reviewer = account_name(user)
        initial_status = customer_store._default_dev_status(cur)
        created = []
        for index, nid in enumerate(ids):
            row = found[nid]
            module = None
            if row.get("module_id") is not None:
                cur.execute(
                    "SELECT id, name, status FROM feedback_modules WHERE id = %s",
                    (int(row["module_id"]),),
                )
                module = cur.fetchone()
            if not module or module.get("status") == "archived":
                module = _ensure_common_module(cur)
            given_by = (row.get("given_by") or "").strip() or account_name(user)
            owner = (row.get("action_by_owner") or "").strip() or None
            if not owner:
                lead = _module_lead(cur, int(module["id"]))
                owner = lead["lead_name"] if lead else None
            note_date = row.get("note_date") or today
            description = (row["description"] or "").strip()
            serial = first_serial if index == 0 else _next_serial(cur, MEETING_NOTE_SOURCE)

            cur.execute(
                """
                INSERT INTO feedback_batches (
                    serial_no, entered_by_id, submitted_at, given_by, status, workflow_stage,
                    development_status, customer_submitted_at, customer_submitted_by_id,
                    received_date, reviewed_by, action_by_owner
                )
                VALUES (%s, %s, %s, %s, 'Received', 'submitted_to_vendor', %s,
                        %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    serial,
                    user["id"],
                    now,
                    given_by,
                    initial_status,
                    now,
                    user["id"],
                    today,
                    reviewer,
                    owner,
                ),
            )
            batch_id = int(cur.fetchone()["id"])
            cur.execute(
                """
                INSERT INTO feedback_items (
                    batch_id, serial_no, module_id, feedback_date, description,
                    priority, source, given_by, entered_by_id, submitted_at,
                    development_status, action_by_owner, received_date, reviewed_by,
                    deadline_date, meeting_note_id
                )
                VALUES (
                    %s, %s, %s, %s, %s, 'Medium', %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s
                )
                RETURNING id
                """,
                (
                    batch_id,
                    serial,
                    int(module["id"]),
                    note_date,
                    description,
                    MEETING_NOTE_SOURCE,
                    given_by,
                    user["id"],
                    now,
                    initial_status,
                    owner,
                    today,
                    reviewer,
                    row.get("deadline_date"),
                    nid,
                ),
            )
            item_id = int(cur.fetchone()["id"])
            for slot, upload in enumerate(_load_note_image_bytes(cur, nid), start=1):
                customer_store._save_image(cur, item_id, slot, upload, user["id"])
            cur.execute(
                """
                UPDATE feedback_meeting_notes
                SET status = 'pushed',
                    feedback_item_id = %s,
                    feedback_serial_no = %s,
                    updated_at = now()
                WHERE id = %s
                """,
                (item_id, serial, nid),
            )
            admin_store.audit(
                cur, user, "meeting_note.pushed", "meeting_note", nid,
                int(module["id"]),
                {
                    "feedback_item_id": item_id,
                    "serial_no": serial,
                    "source": MEETING_NOTE_SOURCE,
                },
            )
            admin_store.audit(
                cur, user, "feedback.created", "feedback_item", item_id,
                int(module["id"]),
                {
                    "batch_id": batch_id,
                    "serial_no": serial,
                    "source": MEETING_NOTE_SOURCE,
                    "meeting_note_id": nid,
                    "description": description[:500],
                },
            )
            created.append({
                "note_id": nid,
                "serial_no": serial,
                "feedback_item_id": item_id,
                "batch_id": batch_id,
                "module_id": int(module["id"]),
                "module_name": module["name"],
                "source": MEETING_NOTE_SOURCE,
            })

        return {
            "dry_run": False,
            "pushed": True,
            "count": len(created),
            "items": created,
            "message": (
                f"Pushed {len(created)} note(s) as feedback "
                f"#{created[0]['serial_no']}"
                + (f"–#{created[-1]['serial_no']}" if len(created) > 1 else "")
            ),
        }
