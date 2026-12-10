"""Postgres-backed store for analyst feedback submissions.

Deliberately the same shape as ``auth/user_store.py``: a module-private
ThreadedConnectionPool built lazily under a lock, one connection borrowed per
method, parameterised SQL only, and the schema migration applied once per
process. Feedback rows live in the same database as ``app_users``
(``NEWS_PG_*``) but keep their own tiny pool, so a burst of feedback reads can
never starve authentication of a connection.

Every method is synchronous and blocking. Callers in async handlers must wrap
them in ``await asyncio.to_thread(...)``.
"""

from __future__ import annotations

import logging
import threading
from contextlib import contextmanager
from pathlib import Path

import psycopg2
import psycopg2.extras
import psycopg2.pool

from app.config import NEWS_PG

logger = logging.getLogger("backend.feedback_store")

_COLUMNS = (
    "id, name, page, "
    "source_diversity, source_attribution, factuality, event_actor_accuracy, timeliness, "
    "consistency, bias_flagging, structure_clarity, completeness_depth, confidence_calibration, "
    "good_features, shortcomings, screenshot, "
    "ease_of_use, satisfaction, found_information, improvements, "
    "has_issue, issue, rating, submitted_by_username, created_at"
)

_SCHEMA_PATH = Path(__file__).resolve().parent / "migrations" / "app_feedback.sql"
_CUSTOMER_SCHEMA_PATH = Path(__file__).resolve().parent / "migrations" / "customer_feedback.sql"
_ADMIN_SCHEMA_PATH = Path(__file__).resolve().parent / "migrations" / "feedback_admin.sql"
_QUESTIONS_SCHEMA_PATH = Path(__file__).resolve().parent / "migrations" / "feedback_questions.sql"
_TRIM_ITEMS_SCHEMA_PATH = Path(__file__).resolve().parent / "migrations" / "003_trim_feedback_items.sql"
_DROP_WORKFLOW_SCHEMA_PATH = Path(__file__).resolve().parent / "migrations" / "004_drop_item_workflow_leftovers.sql"
_DROP_MODULE_SURVEY_SCHEMA_PATH = Path(__file__).resolve().parent / "migrations" / "005_drop_item_module_survey_cols.sql"
_STATUS_MANDATORY_SCHEMA_PATH = Path(__file__).resolve().parent / "migrations" / "006_status_mandatory_fields.sql"
_STATUS_AUTO_SCHEMA_PATH = Path(__file__).resolve().parent / "migrations" / "007_status_auto_transition.sql"
_MEETING_NOTES_SCHEMA_PATH = Path(__file__).resolve().parent / "migrations" / "008_meeting_notes.sql"
_DEFAULT_STATUS_OPEN_SCHEMA_PATH = Path(__file__).resolve().parent / "migrations" / "009_default_status_open.sql"
_MEETING_NAME_MASTER_SCHEMA_PATH = Path(__file__).resolve().parent / "migrations" / "010_meeting_name_master.sql"
_RTM_SCHEMA_PATH = Path(__file__).resolve().parent / "migrations" / "011_rtm.sql"

_schema_lock = threading.Lock()
_schema_applied = False
_customer_schema_applied = False

_pool: psycopg2.pool.ThreadedConnectionPool | None = None
_pool_lock = threading.Lock()

# The analyst survey only needs a couple of connections. The customer feedback
# screens (form, review, manage, reports) borrow from the same pool, so the
# ceiling is a little higher. Still small next to chat (16) and auth (4).
_POOL_MIN = 1
_POOL_MAX = 4

# Hard ceiling on the admin list. There is no pagination in the UI, so this is
# what stops an unbounded table from being serialised into one response.
MAX_LIST_LIMIT = 500


def _get_pool() -> psycopg2.pool.ThreadedConnectionPool:
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = psycopg2.pool.ThreadedConnectionPool(
                    minconn=_POOL_MIN, maxconn=_POOL_MAX, **NEWS_PG.as_dsn_kwargs()
                )
    return _pool


def ensure_feedback_schema() -> None:
    """Apply the idempotent app_feedback migration once per process."""
    global _schema_applied
    if _schema_applied:
        return
    with _schema_lock:
        if _schema_applied:
            return
        migration = _SCHEMA_PATH.read_text(encoding="utf-8")
        pool = _get_pool()
        conn = pool.getconn()
        try:
            with conn.cursor() as cur:
                cur.execute(migration)
            conn.commit()
            _schema_applied = True
            logger.info("app_feedback schema ready")
        except Exception:
            conn.rollback()
            logger.exception("app_feedback schema migration failed")
            raise
        finally:
            pool.putconn(conn)


def ensure_customer_schema() -> None:
    """Apply the customer-feedback tables once per process.

    Separate from :func:`ensure_feedback_schema` so a failure here cannot block
    the existing analyst survey, which only needs ``app_feedback``.
    """
    global _customer_schema_applied
    if _customer_schema_applied:
        return
    with _schema_lock:
        if _customer_schema_applied:
            return
        migration = "\n".join((
            _CUSTOMER_SCHEMA_PATH.read_text(encoding="utf-8"),
            _ADMIN_SCHEMA_PATH.read_text(encoding="utf-8"),
            _QUESTIONS_SCHEMA_PATH.read_text(encoding="utf-8"),
            _TRIM_ITEMS_SCHEMA_PATH.read_text(encoding="utf-8"),
            _DROP_WORKFLOW_SCHEMA_PATH.read_text(encoding="utf-8"),
            _DROP_MODULE_SURVEY_SCHEMA_PATH.read_text(encoding="utf-8"),
            _STATUS_MANDATORY_SCHEMA_PATH.read_text(encoding="utf-8"),
            _STATUS_AUTO_SCHEMA_PATH.read_text(encoding="utf-8"),
            _MEETING_NOTES_SCHEMA_PATH.read_text(encoding="utf-8"),
            _DEFAULT_STATUS_OPEN_SCHEMA_PATH.read_text(encoding="utf-8"),
            _MEETING_NAME_MASTER_SCHEMA_PATH.read_text(encoding="utf-8"),
            _RTM_SCHEMA_PATH.read_text(encoding="utf-8"),
        ))
        pool = _get_pool()
        conn = pool.getconn()
        try:
            with conn.cursor() as cur:
                cur.execute(migration)
            conn.commit()
            _customer_schema_applied = True
            logger.info("customer feedback schema ready")
        except Exception:
            conn.rollback()
            logger.exception("customer feedback schema migration failed")
            raise
        finally:
            pool.putconn(conn)


@contextmanager
def connection():
    """Borrow a connection, commit on success, roll back on failure."""
    ensure_customer_schema()
    pool = _get_pool()
    conn = pool.getconn()
    try:
        # Feedback times are India time (GMT+5:30) for every caller of this pool.
        with conn.cursor() as cur:
            cur.execute("SET TIME ZONE 'Asia/Kolkata'")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        pool.putconn(conn)


def create(
    *,
    name: str,
    page: str,
    has_issue: bool,
    issue: str,
    screenshot: str,
    submitted_by_user_id: int | None,
    submitted_by_username: str,
    answers: list | None = None,
) -> tuple[int, list]:
    """Insert one App Survey submission and its catalogue answers.

    Returns ``(id, saved_answers)``.
    """
    ensure_feedback_schema()
    ensure_customer_schema()
    from .question_store import save_answers

    pool = _get_pool()
    conn = pool.getconn()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                """
                INSERT INTO app_feedback
                    (name, page, has_issue, issue, screenshot,
                     submitted_by_user_id, submitted_by_username)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    name, page, has_issue, issue, screenshot,
                    submitted_by_user_id, submitted_by_username,
                ),
            )
            new_id = int(cur.fetchone()["id"])
            saved = save_answers(cur, answers or [], app_feedback_id=new_id)
        conn.commit()
        return new_id, saved
    except Exception:
        conn.rollback()
        raise
    finally:
        pool.putconn(conn)


def list_recent(limit: int = 100, offset: int = 0, search: str = "") -> list[dict]:
    """Newest-first filtered page, bounded to :data:`MAX_LIST_LIMIT`."""
    ensure_feedback_schema()
    ensure_customer_schema()
    bounded = max(1, min(int(limit), MAX_LIST_LIMIT))
    bounded_offset = max(0, int(offset))
    term = search.strip()
    needle = f"%{term}%"
    pool = _get_pool()
    conn = pool.getconn()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM app_feedback WHERE (%s = '' OR name ILIKE %s OR page ILIKE %s OR issue ILIKE %s OR improvements ILIKE %s OR submitted_by_username ILIKE %s) ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
                (term, needle, needle, needle, needle, needle, bounded, bounded_offset),
            )
            rows = [dict(row) for row in cur.fetchall()]
            if not rows:
                return []
            ids = [int(row["id"]) for row in rows]
            cur.execute(
                """
                SELECT a.app_feedback_id, a.question_id, a.answer, a.score, a.score_max,
                       q.code, q.title, q.prompt, q.question_type, q.options, g.name AS group_name
                FROM feedback_question_answers a
                JOIN feedback_questions q ON q.id = a.question_id
                JOIN feedback_question_groups g ON g.id = q.group_id
                WHERE a.app_feedback_id = ANY(%s)
                ORDER BY g.sort_order, g.id, q.sort_order, q.id
                """,
                (ids,),
            )
            by_parent: dict[int, list] = {i: [] for i in ids}
            for answer in cur.fetchall():
                by_parent[int(answer["app_feedback_id"])].append(_survey_answer(answer))
            for row in rows:
                row["answers"] = by_parent.get(int(row["id"]), [])
            return rows
    finally:
        pool.putconn(conn)


def _survey_answer(answer) -> dict:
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


def _survey_admin(user: dict) -> bool:
    from .access import has_full_feedback_access

    return user.get("role") == "admin" or has_full_feedback_access(user)


def _owns_survey(user: dict, row: dict) -> bool:
    if _survey_admin(user):
        return True
    user_id = user.get("id")
    if user_id is not None and row.get("submitted_by_user_id") is not None:
        if int(row["submitted_by_user_id"]) == int(user_id):
            return True
    username = (user.get("username") or "").strip().lower()
    stored = (row.get("submitted_by_username") or "").strip().lower()
    return bool(username) and username == stored


def _survey_filters(
    user: dict,
    *,
    search: str | None,
    username: str | None,
    usernames: list[str] | None,
    module: str | None,
    modules: list[str] | None,
    date_from,
    date_to,
) -> tuple[str, list]:
    where = ["TRUE"]
    params: list = []
    if not _survey_admin(user):
        where.append(
            "(af.submitted_by_user_id = %s OR lower(af.submitted_by_username) = lower(%s))"
        )
        params.extend([user.get("id"), (user.get("username") or "").strip()])
    selected_users = [value.strip().lower() for value in (usernames or []) if value.strip()]
    if selected_users:
        where.append(
            "(lower(btrim(af.submitted_by_username)) = ANY(%s) OR lower(btrim(af.name)) = ANY(%s))"
        )
        params.extend([selected_users, selected_users])
    elif username and username.strip():
        where.append(
            "(lower(btrim(af.submitted_by_username)) = lower(btrim(%s)) OR lower(btrim(af.name)) = lower(btrim(%s)))"
        )
        params.extend([username.strip(), username.strip()])
    selected_modules = [value.strip() for value in (modules or []) if value.strip()]
    if selected_modules:
        where.append("af.page = ANY(%s)")
        params.append(selected_modules)
    elif module and module.strip():
        where.append("af.page = %s")
        params.append(module.strip())
    if date_from is not None:
        where.append("af.created_at::date >= %s")
        params.append(date_from)
    if date_to is not None:
        where.append("af.created_at::date <= %s")
        params.append(date_to)
    if search and search.strip():
        like = f"%{search.strip()}%"
        serial_sql = ""
        search_params = [like, like, like, like]
        if search.strip().isdigit():
            serial_sql = " OR af.id = %s"
            search_params.append(int(search.strip()))
        where.append(
            f"""(
                af.name ILIKE %s
                OR af.submitted_by_username ILIKE %s
                OR COALESCE(af.page, '') ILIKE %s
                OR COALESCE(af.issue, '') ILIKE %s
                {serial_sql}
                OR EXISTS (
                    SELECT 1 FROM feedback_question_answers a
                    WHERE a.app_feedback_id = af.id AND a.answer ILIKE %s
                )
            )"""
        )
        params.extend(search_params)
        params.append(like)
    return " AND ".join(where), params


def _attach_survey_answers(cur, rows: list[dict]) -> None:
    if not rows:
        return
    ids = [int(row["id"]) for row in rows]
    cur.execute(
        """
        SELECT a.app_feedback_id, a.question_id, a.answer, a.score, a.score_max,
               q.code, q.title, q.prompt, q.question_type, q.options, g.name AS group_name
        FROM feedback_question_answers a
        JOIN feedback_questions q ON q.id = a.question_id
        JOIN feedback_question_groups g ON g.id = q.group_id
        WHERE a.app_feedback_id = ANY(%s)
        ORDER BY g.sort_order, g.id, q.sort_order, q.id
        """,
        (ids,),
    )
    by_parent: dict[int, list] = {i: [] for i in ids}
    for answer in cur.fetchall():
        by_parent[int(answer["app_feedback_id"])].append(_survey_answer(answer))
    for row in rows:
        row["answers"] = by_parent.get(int(row["id"]), [])


def _survey_out(row: dict) -> dict:
    created = row.get("created_at")
    return {
        "id": int(row["id"]),
        "username": (row.get("submitted_by_username") or row.get("name") or "").strip(),
        "name": row.get("name") or "",
        "page": row.get("page") or "",
        "created_at": created.isoformat() if hasattr(created, "isoformat") else created,
        "feedback_id": int(row["feedback_id"]) if row.get("feedback_id") is not None else None,
        "feedback_serial": row.get("feedback_serial"),
        "answers": row.get("answers") or [],
    }


_SURVEY_SELECT = """
    SELECT
        af.id, af.name, af.page, af.created_at,
        af.submitted_by_user_id, af.submitted_by_username,
        NULL::bigint AS feedback_id, NULL::integer AS feedback_serial
    FROM app_feedback af
"""


def list_surveys(
    user: dict,
    *,
    search: str | None = None,
    username: str | None = None,
    usernames: list[str] | None = None,
    module: str | None = None,
    modules: list[str] | None = None,
    date_from=None,
    date_to=None,
    page: int | None = None,
    page_size: int | None = None,
) -> dict:
    """Paginated App Survey rows. A non-admin only receives their own."""
    ensure_feedback_schema()
    ensure_customer_schema()
    where_sql, params = _survey_filters(
        user,
        search=search,
        username=username,
        usernames=usernames,
        module=module,
        modules=modules,
        date_from=date_from,
        date_to=date_to,
    )
    size = max(1, min(int(page_size or 10), MAX_LIST_LIMIT))
    page_num = max(1, int(page or 1))
    pool = _get_pool()
    conn = pool.getconn()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(f"SELECT COUNT(*) AS n FROM app_feedback af WHERE {where_sql}", params)
            total = int(cur.fetchone()["n"])
            pages = max(1, (total + size - 1) // size) if total else 1
            if page_num > pages:
                page_num = pages
            offset = (page_num - 1) * size
            cur.execute(
                _SURVEY_SELECT + f" WHERE {where_sql} ORDER BY af.created_at DESC, af.id DESC LIMIT %s OFFSET %s",
                [*params, size, offset],
            )
            rows = [dict(row) for row in cur.fetchall()]
            _attach_survey_answers(cur, rows)
        return {
            "items": [_survey_out(row) for row in rows],
            "total": total,
            "page": page_num,
            "page_size": size,
            "pages": pages,
        }
    finally:
        pool.putconn(conn)


def get_survey(user: dict, survey_id: int) -> dict:
    """One App Survey. Owners can read their own; admins can read any."""
    ensure_feedback_schema()
    ensure_customer_schema()
    pool = _get_pool()
    conn = pool.getconn()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(_SURVEY_SELECT + " WHERE af.id = %s", (int(survey_id),))
            row = cur.fetchone()
            if not row:
                raise LookupError("App survey not found")
            row = dict(row)
            if not _owns_survey(user, row):
                raise PermissionError("You can only open your own app surveys.")
            _attach_survey_answers(cur, [row])
        return _survey_out(row)
    finally:
        pool.putconn(conn)
