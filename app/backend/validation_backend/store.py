"""Postgres store for analyst article validations.

Same shape as ``feedback_backend/store.py``: a small lazily-built
ThreadedConnectionPool on ``NEWS_PG`` (the database that already holds
``app_users``), parameterised SQL only, the idempotent migration applied once per
process. Every function is synchronous; async handlers call them through
``asyncio.to_thread``.

One row per ``(article_url, user_id)``. Each wizard step writes only its own
columns, and every step after relevance is refused unless the saved relevance is
``relevant`` -- the same rule the UI shows, enforced here so it cannot be bypassed.
"""

from __future__ import annotations

import logging
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import psycopg2
import psycopg2.extras
import psycopg2.pool

from app.config import NEWS_PG

from .schemas import STEP_NUMBER

logger = logging.getLogger("backend.validation_store")

_SCHEMA_PATH = Path(__file__).resolve().parent / "migrations" / "article_validation.sql"

_schema_lock = threading.Lock()
_schema_applied = False

_pool: psycopg2.pool.ThreadedConnectionPool | None = None
_pool_lock = threading.Lock()
_POOL_MIN = 1
_POOL_MAX = 3

MAX_LIST_LIMIT = 500

_ROW_COLUMNS = (
    "id, article_url, user_id, username, globaleventid, category_id_at_review, hybrid_w_at_review, "
    "hybrid_band_at_review, grid_band_at_review, relevance, relevance_reason, location_ok, location_corrected, "
    "taxonomy_is_correct, taxonomy_suggested, metrics_original, metrics_edited, expected_colour, "
    "expected_event_colour, preview_w, preview_band, notes, completed_step, created_at, updated_at"
)


class StepLocked(Exception):
    """A step was saved before relevance was answered, or after the article was marked not relevant."""

    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code = code
        self.detail = detail


def _get_pool() -> psycopg2.pool.ThreadedConnectionPool:
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = psycopg2.pool.ThreadedConnectionPool(
                    minconn=_POOL_MIN, maxconn=_POOL_MAX, **NEWS_PG.as_dsn_kwargs()
                )
    return _pool


def ensure_schema() -> None:
    """Apply the idempotent article_validation migration once per process."""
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
            logger.info("article_validation schema ready")
        except Exception:
            conn.rollback()
            logger.exception("article_validation schema migration failed")
            raise
        finally:
            pool.putconn(conn)


@contextmanager
def connection():
    """Borrow a connection, commit on success, roll back on failure."""
    ensure_schema()
    pool = _get_pool()
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            cur.execute("SET TIME ZONE 'Asia/Kolkata'")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        pool.putconn(conn)


def _json(value: Any):
    return None if value is None else psycopg2.extras.Json(value)


def step_columns(payload: dict[str, Any]) -> dict[str, Any]:
    """The columns one step is allowed to write, from an already-validated payload."""
    step = payload["step"]
    if step == "relevance":
        # A reason only explains a not-relevant answer; never keep one beside "relevant".
        reason = payload.get("relevance_reason", "") if payload["relevance"] == "not_relevant" else ""
        return {"relevance": payload["relevance"], "relevance_reason": reason}
    if step == "location":
        ok = payload["location_ok"]
        corrected = payload.get("location_corrected")
        return {"location_ok": ok, "location_corrected": _json(None if ok else corrected)}
    if step == "taxonomy":
        ok = payload["taxonomy_is_correct"]
        return {"taxonomy_is_correct": ok, "taxonomy_suggested": "" if ok else payload.get("taxonomy_suggested", "")}
    if step == "severity":
        return {
            "metrics_original": _json(payload.get("metrics_original")),
            "metrics_edited": _json(payload.get("metrics_edited")),
            "expected_colour": payload["expected_colour"],
            "expected_event_colour": payload.get("expected_event_colour") or "",
            "preview_w": payload.get("preview_w"),
            "preview_band": payload.get("preview_band", ""),
        }
    if step == "review":
        return {"notes": payload.get("notes", "")}
    raise ValueError(f"unknown step {step!r}")


def upsert_step(user_id: int, username: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Save one step for ``(payload['article_url'], user_id)`` and return the whole row."""
    step = payload["step"]
    number = STEP_NUMBER[step]
    cols = step_columns(payload)
    url = payload["article_url"]
    with connection() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                "SELECT relevance FROM article_validation WHERE article_url = %s AND user_id = %s FOR UPDATE",
                (url, user_id),
            )
            existing = cur.fetchone()
            if step != "relevance":
                if existing is None or existing["relevance"] == "":
                    raise StepLocked("relevance_first", "Answer the relevance step first.")
                if existing["relevance"] != "relevant":
                    raise StepLocked("not_relevant", "This article was marked not relevant; there is nothing more to validate.")
            if existing is None:
                insert_cols = {
                    "article_url": url,
                    "user_id": user_id,
                    "username": username,
                    "globaleventid": payload.get("globaleventid"),
                    "category_id_at_review": payload.get("category_id_at_review", ""),
                    "hybrid_w_at_review": payload.get("hybrid_w_at_review"),
                    "hybrid_band_at_review": payload.get("hybrid_band_at_review", ""),
                    "grid_band_at_review": payload.get("grid_band_at_review", ""),
                    "completed_step": number,
                    **cols,
                }
                names = ", ".join(insert_cols)
                marks = ", ".join(["%s"] * len(insert_cols))
                cur.execute(
                    f"INSERT INTO article_validation ({names}) VALUES ({marks}) RETURNING {_ROW_COLUMNS}",
                    tuple(insert_cols.values()),
                )
            else:
                sets = ", ".join(f"{name} = %s" for name in cols)
                cur.execute(
                    f"UPDATE article_validation SET {sets}, username = %s, "
                    f"completed_step = GREATEST(completed_step, %s), updated_at = now() "
                    f"WHERE article_url = %s AND user_id = %s RETURNING {_ROW_COLUMNS}",
                    (*cols.values(), username, number, url, user_id),
                )
            return dict(cur.fetchone())


# What a not-relevant submission leaves in the steps it skipped. Clearing (rather than keeping) earlier answers
# means a row never claims a location or colour for an article the analyst has since rejected.
_CLEARED = {
    "location_ok": None, "location_corrected": None, "taxonomy_is_correct": None, "taxonomy_suggested": "",
    "metrics_original": None, "metrics_edited": None, "expected_colour": "", "expected_event_colour": "",
    "preview_w": None, "preview_band": "",
}


def submit_all(user_id: int, username: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Save the whole review for ``(payload['article_url'], user_id)`` in one statement; returns the row.

    A single INSERT .. ON CONFLICT, so either every answer is stored or none is. The context captured when the
    row was first created (event id, category, stored score) is kept on an update, like the per-step path.
    """
    relevant = payload["relevance"] == "relevant"
    cols: dict[str, Any] = {}
    for step in ("relevance", "location", "taxonomy", "severity", "review"):
        if relevant or step in ("relevance", "review"):
            cols.update(step_columns({**payload, "step": step}))
    if not relevant:
        cols.update(_CLEARED)
    insert_cols = {
        "article_url": payload["article_url"],
        "user_id": user_id,
        "username": username,
        "globaleventid": payload.get("globaleventid"),
        "category_id_at_review": payload.get("category_id_at_review", ""),
        "hybrid_w_at_review": payload.get("hybrid_w_at_review"),
        "hybrid_band_at_review": payload.get("hybrid_band_at_review", ""),
        "grid_band_at_review": payload.get("grid_band_at_review", ""),
        "completed_step": STEP_NUMBER["review"],
        **cols,
    }
    names = ", ".join(insert_cols)
    marks = ", ".join(["%s"] * len(insert_cols))
    updates = ", ".join(f"{name} = EXCLUDED.{name}" for name in (*cols, "username", "completed_step"))
    with connection() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                f"INSERT INTO article_validation ({names}) VALUES ({marks}) "
                f"ON CONFLICT (article_url, user_id) DO UPDATE SET {updates}, updated_at = now() "
                f"RETURNING {_ROW_COLUMNS}",
                tuple(insert_cols.values()),
            )
            return dict(cur.fetchone())


def get_mine(url: str, user_id: int) -> dict[str, Any] | None:
    with connection() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                f"SELECT {_ROW_COLUMNS} FROM article_validation WHERE article_url = %s AND user_id = %s",
                (url, user_id),
            )
            row = cur.fetchone()
            return dict(row) if row else None


def mine_summary(urls: list[str], user_id: int) -> dict[str, dict[str, Any]]:
    """{url: {relevance, completed_step}} for the caller's own rows among ``urls``."""
    if not urls:
        return {}
    with connection() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                "SELECT article_url, relevance, completed_step FROM article_validation "
                "WHERE user_id = %s AND article_url = ANY(%s)",
                (user_id, urls),
            )
            return {
                r["article_url"]: {"relevance": r["relevance"], "completed_step": r["completed_step"]}
                for r in cur.fetchall()
            }


def list_all(limit: int, offset: int, url: str | None = None) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit), MAX_LIST_LIMIT))
    offset = max(0, int(offset))
    where, params = ("WHERE article_url = %s", [url]) if url else ("", [])
    with connection() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                f"SELECT {_ROW_COLUMNS} FROM article_validation {where} "
                "ORDER BY updated_at DESC, id DESC LIMIT %s OFFSET %s",
                (*params, limit, offset),
            )
            return [dict(r) for r in cur.fetchall()]
