"""Survey subgroups and questions for the feedback form and App Survey.

Groups and questions are archived rather than removed, so answers already
stored on a submission keep a row to point at. Every create, edit, and
archive writes a feedback_audit_log row in the same transaction.

Answers hang off either feedback_items or app_feedback (exactly one parent).
"""

from __future__ import annotations

import json
from datetime import date, datetime

import psycopg2
import psycopg2.extras
from psycopg2 import errorcodes
from psycopg2.extras import Json

from . import admin_store
from .store import connection

_MAX_NAME = 120
_MAX_DESCRIPTION = 500
_MAX_TITLE = 120
_MAX_PROMPT = 500
_MAX_OPTION = 200
_MAX_OPTIONS = 12
_MAX_ANSWER = 4000
_STATUSES = ("active", "archived")
_TYPES = ("choice", "rating", "text")


def _error(status_code: int, detail: str):
    from .customer_store import FeedbackError

    raise FeedbackError(status_code, detail)


def _cursor(conn):
    return conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)


def _iso(value):
    return value.isoformat() if isinstance(value, (date, datetime)) else value


def _load_options(value, question_type: str = "choice"):
    if isinstance(value, str):
        try:
            value = json.loads(value or "[]")
        except json.JSONDecodeError:
            return []
    if not isinstance(value, list):
        return []
    if question_type == "rating":
        out = []
        for item in value:
            if not isinstance(item, dict):
                continue
            try:
                score = int(item.get("value"))
            except (TypeError, ValueError):
                continue
            label = str(item.get("label") or "").strip()
            if not label:
                continue
            out.append({"value": score, "label": label})
        return out
    return [str(item) for item in value]


def _clean_name(name: str) -> str:
    cleaned = (name or "").strip()
    if not cleaned:
        _error(400, "Subgroup name is required")
    if len(cleaned) > _MAX_NAME:
        _error(400, f"Subgroup name must be at most {_MAX_NAME} characters")
    return cleaned


def _clean_description(description: str) -> str:
    cleaned = (description or "").strip()
    if len(cleaned) > _MAX_DESCRIPTION:
        _error(400, f"Description must be at most {_MAX_DESCRIPTION} characters")
    return cleaned


def _clean_status(status: str) -> str:
    cleaned = (status or "active").strip()
    if cleaned not in _STATUSES:
        _error(400, "Status must be active or archived")
    return cleaned


def _clean_sort(value) -> int:
    try:
        number = int(value if value is not None else 0)
    except (TypeError, ValueError):
        _error(400, "Sort order must be a whole number")
    if number < 0 or number > 9999:
        _error(400, "Sort order must be between 0 and 9999")
    return number


def _clean_title(title: str, question_type: str) -> str:
    cleaned = (title or "").strip()
    if len(cleaned) > _MAX_TITLE:
        _error(400, f"Title must be at most {_MAX_TITLE} characters")
    if question_type == "rating" and not cleaned:
        _error(400, "A rating question needs a short title")
    return cleaned


def _clean_prompt(prompt: str) -> str:
    cleaned = (prompt or "").strip()
    if not cleaned:
        _error(400, "Question text is required")
    if len(cleaned) > _MAX_PROMPT:
        _error(400, f"Question text must be at most {_MAX_PROMPT} characters")
    return cleaned


def _clean_type(question_type: str) -> str:
    cleaned = (question_type or "choice").strip()
    if cleaned not in _TYPES:
        _error(400, "Question type must be choice, rating, or text")
    return cleaned


def _clean_options(raw, question_type: str):
    if question_type == "text":
        return []
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        _error(400, "Options must be a list")
    if question_type == "rating":
        out = []
        seen_values: set[int] = set()
        seen_labels: set[str] = set()
        for item in raw:
            if not isinstance(item, dict):
                _error(400, "Each rating option needs a score and a label")
            try:
                score = int(item.get("value"))
            except (TypeError, ValueError):
                _error(400, "Each rating option needs a whole-number score")
            if score < 1 or score > 99:
                _error(400, "Rating scores must be between 1 and 99")
            label = str(item.get("label") or "").strip()
            if not label:
                _error(400, "Each rating option needs a label")
            if len(label) > _MAX_OPTION:
                _error(400, f"Each option must be at most {_MAX_OPTION} characters")
            if score in seen_values:
                _error(400, f"Duplicate rating score: {score}")
            if label in seen_labels:
                _error(400, f"Duplicate option: {label}")
            seen_values.add(score)
            seen_labels.add(label)
            out.append({"value": score, "label": label})
        if len(out) > _MAX_OPTIONS:
            _error(400, f"A question can have at most {_MAX_OPTIONS} options")
        if len(out) < 2:
            _error(400, "A rating question needs at least two options")
        out.sort(key=lambda opt: opt["value"], reverse=True)
        return out

    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, dict):
            text = str(item.get("label") or item.get("value") or "").strip()
        else:
            text = str(item or "").strip()
        if not text:
            continue
        if len(text) > _MAX_OPTION:
            _error(400, f"Each option must be at most {_MAX_OPTION} characters")
        if text in seen:
            _error(400, f"Duplicate option: {text}")
        seen.add(text)
        out.append(text)
    if len(out) > _MAX_OPTIONS:
        _error(400, f"A question can have at most {_MAX_OPTIONS} options")
    if len(out) < 2:
        _error(400, "A choice question needs at least two options")
    return out


def _group_out(row, questions: list | None = None) -> dict:
    return {
        "id": int(row["id"]),
        "name": row["name"],
        "description": row["description"] or "",
        "sort_order": int(row["sort_order"]),
        "status": row["status"],
        "created_at": _iso(row["created_at"]),
        "updated_at": _iso(row["updated_at"]),
        "questions": questions if questions is not None else [],
    }


def _question_out(row) -> dict:
    qtype = row["question_type"]
    return {
        "id": int(row["id"]),
        "group_id": int(row["group_id"]),
        "code": row.get("code") or None,
        "title": row.get("title") or "",
        "prompt": row["prompt"],
        "question_type": qtype,
        "options": _load_options(row["options"], qtype),
        "sort_order": int(row["sort_order"]),
        "status": row["status"],
        "created_at": _iso(row["created_at"]),
        "updated_at": _iso(row["updated_at"]),
    }


_QUESTION_SELECT = """
    SELECT id, group_id, code, title, prompt, question_type, options, sort_order, status,
           created_at, updated_at
    FROM feedback_questions
"""


def list_groups(*, include_archived: bool = False) -> list[dict]:
    with connection() as conn, _cursor(conn) as cur:
        group_sql = """
            SELECT id, name, description, sort_order, status, created_at, updated_at
            FROM feedback_question_groups
        """
        if not include_archived:
            group_sql += " WHERE status = 'active'"
        group_sql += " ORDER BY sort_order, lower(name), id"
        cur.execute(group_sql)
        groups = list(cur.fetchall())
        if not groups:
            return []
        ids = [int(row["id"]) for row in groups]
        question_sql = _QUESTION_SELECT + " WHERE group_id = ANY(%s)"
        if not include_archived:
            question_sql += " AND status = 'active'"
        question_sql += " ORDER BY sort_order, id"
        cur.execute(question_sql, (ids,))
        by_group: dict[int, list] = {gid: [] for gid in ids}
        for row in cur.fetchall():
            by_group[int(row["group_id"])].append(_question_out(row))
        return [_group_out(row, by_group[int(row["id"])]) for row in groups]


def _require_group(cur, group_id: int):
    cur.execute(
        """
        SELECT id, name, status
        FROM feedback_question_groups
        WHERE id = %s
        """,
        (group_id,),
    )
    row = cur.fetchone()
    if not row:
        _error(404, "Subgroup not found")
    return row


def create_group(user: dict, name: str, description: str, sort_order: int, status: str) -> dict:
    cleaned_name = _clean_name(name)
    cleaned_description = _clean_description(description)
    cleaned_sort = _clean_sort(sort_order)
    cleaned_status = _clean_status(status)
    try:
        with connection() as conn, _cursor(conn) as cur:
            cur.execute(
                """
                INSERT INTO feedback_question_groups
                    (name, description, sort_order, status, created_by_id)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id, name, description, sort_order, status, created_at, updated_at
                """,
                (cleaned_name, cleaned_description, cleaned_sort, cleaned_status, user.get("id")),
            )
            row = cur.fetchone()
            admin_store.audit(cur, user, "question_group.created", "question_group", int(row["id"]), None, {
                "name": row["name"],
                "description": row["description"],
                "sort_order": int(row["sort_order"]),
                "status": row["status"],
            })
            return _group_out(row)
    except psycopg2.Error as exc:
        if exc.pgcode == errorcodes.UNIQUE_VIOLATION:
            _error(400, "Subgroup name must be unique")
        raise


def update_group(
    user: dict,
    group_id: int,
    name: str | None,
    description: str | None,
    sort_order: int | None,
    status: str | None,
    *,
    action: str = "question_group.updated",
) -> dict:
    with connection() as conn, _cursor(conn) as cur:
        cur.execute(
            """
            SELECT id, name, description, sort_order, status, created_at, updated_at
            FROM feedback_question_groups
            WHERE id = %s
            """,
            (group_id,),
        )
        current = cur.fetchone()
        if not current:
            _error(404, "Subgroup not found")
        next_name = _clean_name(name) if name is not None else current["name"]
        next_description = _clean_description(description) if description is not None else (current["description"] or "")
        next_sort = _clean_sort(sort_order) if sort_order is not None else int(current["sort_order"])
        next_status = _clean_status(status) if status is not None else current["status"]
        try:
            cur.execute(
                """
                UPDATE feedback_question_groups
                SET name = %s, description = %s, sort_order = %s, status = %s, updated_at = now()
                WHERE id = %s
                RETURNING id, name, description, sort_order, status, created_at, updated_at
                """,
                (next_name, next_description, next_sort, next_status, group_id),
            )
            row = cur.fetchone()
        except psycopg2.Error as exc:
            if exc.pgcode == errorcodes.UNIQUE_VIOLATION:
                _error(400, "Subgroup name must be unique")
            raise
        admin_store.audit(cur, user, action, "question_group", group_id, None, {
            "name": row["name"],
            "description": row["description"],
            "sort_order": int(row["sort_order"]),
            "status": row["status"],
            "previous": {
                "name": current["name"],
                "description": current["description"] or "",
                "sort_order": int(current["sort_order"]),
                "status": current["status"],
            },
        })
        return _group_out(row)


def archive_group(user: dict, group_id: int) -> dict:
    return update_group(user, group_id, None, None, None, "archived", action="question_group.deleted")


def _insert_question(
    cur,
    user: dict,
    group_id: int,
    title: str,
    prompt: str,
    question_type: str,
    options,
    sort_order: int,
    status: str,
):
    group = _require_group(cur, group_id)
    cur.execute(
        """
        INSERT INTO feedback_questions
            (group_id, title, prompt, question_type, options, sort_order, status, created_by_id)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id, group_id, code, title, prompt, question_type, options, sort_order, status,
                  created_at, updated_at
        """,
        (group_id, title, prompt, question_type, Json(options), sort_order, status, user.get("id")),
    )
    row = cur.fetchone()
    payload = _question_out(row)
    payload["group_name"] = group["name"]
    return payload


def create_question(
    user: dict,
    group_id: int,
    prompt: str,
    question_type: str,
    options,
    sort_order: int,
    status: str,
    title: str = "",
) -> dict:
    cleaned_type = _clean_type(question_type)
    cleaned = {
        "group_id": int(group_id),
        "title": _clean_title(title, cleaned_type),
        "prompt": _clean_prompt(prompt),
        "question_type": cleaned_type,
        "options": _clean_options(options, cleaned_type),
        "sort_order": _clean_sort(sort_order),
        "status": _clean_status(status),
    }
    with connection() as conn, _cursor(conn) as cur:
        row = _insert_question(cur, user, **cleaned)
        admin_store.audit(cur, user, "question.created", "question", int(row["id"]), None, {
            "group_id": row["group_id"],
            "group_name": row["group_name"],
            "title": row["title"],
            "prompt": row["prompt"],
            "question_type": row["question_type"],
            "options": row["options"],
            "sort_order": row["sort_order"],
            "status": row["status"],
        })
        return row


def update_question(
    user: dict,
    question_id: int,
    group_id: int | None,
    prompt: str | None,
    question_type: str | None,
    options,
    sort_order: int | None,
    status: str | None,
    title: str | None = None,
    *,
    action: str = "question.updated",
) -> dict:
    with connection() as conn, _cursor(conn) as cur:
        cur.execute(_QUESTION_SELECT + " WHERE id = %s", (question_id,))
        current = cur.fetchone()
        if not current:
            _error(404, "Question not found")
        next_type = _clean_type(question_type) if question_type is not None else current["question_type"]
        if options is not None:
            next_options = _clean_options(options, next_type)
        elif next_type == "text":
            next_options = []
        else:
            next_options = _load_options(current["options"], next_type)
            if len(next_options) < 2:
                _error(400, f"A {next_type} question needs at least two options")
        next_group_id = int(group_id) if group_id is not None else int(current["group_id"])
        group = _require_group(cur, next_group_id)
        next_title = (
            _clean_title(title, next_type)
            if title is not None
            else _clean_title(current.get("title") or "", next_type)
        )
        next_prompt = _clean_prompt(prompt) if prompt is not None else current["prompt"]
        next_sort = _clean_sort(sort_order) if sort_order is not None else int(current["sort_order"])
        next_status = _clean_status(status) if status is not None else current["status"]
        cur.execute(
            """
            UPDATE feedback_questions
            SET group_id = %s, title = %s, prompt = %s, question_type = %s, options = %s,
                sort_order = %s, status = %s, updated_at = now()
            WHERE id = %s
            RETURNING id, group_id, code, title, prompt, question_type, options, sort_order, status,
                      created_at, updated_at
            """,
            (
                next_group_id, next_title, next_prompt, next_type, Json(next_options),
                next_sort, next_status, question_id,
            ),
        )
        row = cur.fetchone()
        payload = _question_out(row)
        payload["group_name"] = group["name"]
        admin_store.audit(cur, user, action, "question", question_id, None, {
            "group_id": payload["group_id"],
            "group_name": group["name"],
            "title": payload["title"],
            "prompt": payload["prompt"],
            "question_type": payload["question_type"],
            "options": payload["options"],
            "sort_order": payload["sort_order"],
            "status": payload["status"],
            "previous": {
                "group_id": int(current["group_id"]),
                "title": current.get("title") or "",
                "prompt": current["prompt"],
                "question_type": current["question_type"],
                "options": _load_options(current["options"], current["question_type"]),
                "sort_order": int(current["sort_order"]),
                "status": current["status"],
            },
        })
        return payload


def archive_question(user: dict, question_id: int) -> dict:
    return update_question(
        user, question_id, None, None, None, None, None, "archived", None, action="question.deleted",
    )


def _resolve_rating_answer(options: list[dict], raw_answer) -> tuple[str, int, int]:
    """Map a submitted label or score onto (label, score, score_max)."""
    if not options:
        _error(400, "Rating question has no options")
    score_max = max(int(opt["value"]) for opt in options)
    by_label = {opt["label"]: int(opt["value"]) for opt in options}
    by_value = {int(opt["value"]): opt["label"] for opt in options}

    if isinstance(raw_answer, dict):
        label = str(raw_answer.get("label") or raw_answer.get("answer") or "").strip()
        value = raw_answer.get("value")
        if value is not None and value != "":
            try:
                score = int(value)
            except (TypeError, ValueError):
                _error(400, "Rating score must be a whole number")
            label = by_value.get(score) or label
        elif label in by_label:
            score = by_label[label]
        else:
            _error(400, "Answer is not a valid option for this rating question")
    else:
        text = str(raw_answer).strip() if raw_answer is not None else ""
        if text in by_label:
            score = by_label[text]
            label = text
        else:
            try:
                score = int(text)
            except (TypeError, ValueError):
                _error(400, "Answer is not a valid option for this rating question")
            label = by_value.get(score)
            if not label:
                _error(400, "Answer is not a valid option for this rating question")
    if score not in by_value:
        _error(400, "Answer is not a valid option for this rating question")
    return label, score, score_max


def save_answers(
    cur,
    raw,
    *,
    item_id: int | None = None,
    app_feedback_id: int | None = None,
    allow_inactive: bool = False,
) -> list[dict]:
    """Store survey answers for one parent row. Uses the caller's cursor."""
    if (item_id is None) == (app_feedback_id is None):
        _error(400, "Each answer set needs exactly one parent")
    if raw is None or raw == "":
        return []
    if not isinstance(raw, list):
        _error(400, "answers must be a list")
    wanted: dict[int, object] = {}
    for entry in raw:
        if not isinstance(entry, dict):
            _error(400, "Each answer must be an object")
        try:
            question_id = int(entry.get("question_id"))
        except (TypeError, ValueError):
            _error(400, "Each answer needs a question")
        answer = entry.get("answer")
        if answer is None or answer == "":
            # Allow rating submissions that send value instead of answer text.
            if entry.get("value") is None or entry.get("value") == "":
                continue
            answer = entry
        elif isinstance(answer, str):
            answer = answer.strip()
            if not answer:
                continue
        wanted[question_id] = answer if not isinstance(answer, str) else (
            {"label": answer, "value": entry.get("value")} if entry.get("value") is not None else answer
        )
    if not wanted:
        return []
    cur.execute(
        """
        SELECT q.id, q.code, q.title, q.prompt, q.question_type, q.options,
               q.status AS question_status, g.name AS group_name, g.status AS group_status
        FROM feedback_questions q
        JOIN feedback_question_groups g ON g.id = q.group_id
        WHERE q.id = ANY(%s)
        """,
        (list(wanted),),
    )
    found = {int(row["id"]): row for row in cur.fetchall()}
    saved: list[dict] = []
    for question_id, raw_answer in wanted.items():
        row = found.get(question_id)
        if not row:
            _error(400, "A survey question in this submission is no longer available")
        if not allow_inactive and (row["question_status"] != "active" or row["group_status"] != "active"):
            _error(400, "A survey question in this submission is no longer available")
        qtype = row["question_type"]
        score = None
        score_max = None
        if qtype == "text":
            answer = str(raw_answer if not isinstance(raw_answer, dict) else raw_answer.get("label") or "").strip()
            if not answer:
                continue
            if len(answer) > _MAX_ANSWER:
                _error(400, "An answer is too long")
        elif qtype == "choice":
            options = _load_options(row["options"], "choice")
            answer = str(raw_answer if not isinstance(raw_answer, dict) else raw_answer.get("label") or "").strip()
            if answer not in options:
                _error(400, f"Answer is not a valid option for: {row['prompt']}")
        elif qtype == "rating":
            options = _load_options(row["options"], "rating")
            answer, score, score_max = _resolve_rating_answer(options, raw_answer)
        else:
            _error(400, f"Unsupported question type: {qtype}")
        if item_id is not None:
            cur.execute(
                """
                INSERT INTO feedback_question_answers (item_id, question_id, answer, score, score_max)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (item_id, question_id, answer, score, score_max),
            )
        else:
            cur.execute(
                """
                INSERT INTO feedback_question_answers
                    (app_feedback_id, question_id, answer, score, score_max)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (app_feedback_id, question_id, answer, score, score_max),
            )
        saved.append({
            "question_id": question_id,
            "code": row.get("code"),
            "group": row["group_name"],
            "title": row.get("title") or "",
            "prompt": row["prompt"],
            "question_type": qtype,
            "answer": answer,
            "score": score,
            "score_max": score_max,
        })
    return saved


def save_item_answers(cur, item_id: int, raw) -> list[dict]:
    """Back-compat wrapper used by batch create."""
    return save_answers(cur, raw, item_id=item_id)
