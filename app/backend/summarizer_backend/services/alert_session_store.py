"""Postgres-backed CRUD for Alert Sessions and their runs.

Same database as ``app_users``/``login_sessions`` (``NEWS_PG_*``), own small pool -- same
reasoning as ``auth/session_store.py``: independent of the chat-history and login-session pools.

Every public function here is a thin, individually monkeypatchable unit (no business logic) --
``alert_session_runner.py`` calls these by name, and tests monkeypatch them directly the same
way ``test_s2grid_tiering.py`` monkeypatches ``service.q``/``service.write_q``, so the runner's
window/idempotency/snapshot logic is testable with no live Postgres.
"""

from __future__ import annotations

import json
import logging
import threading
from contextlib import contextmanager
from datetime import datetime

import psycopg2
import psycopg2.errors
import psycopg2.extras
import psycopg2.pool

from app.config import NEWS_PG
import schema_guard

from . import taxonomy_store

logger = logging.getLogger("backend.alert_session_store")

_pool: psycopg2.pool.ThreadedConnectionPool | None = None
_pool_lock: threading.Lock | None = None

# The schedule watermark column was renamed in the shared database (backend/schema_guard.py: older code, which still
# names it ``last_window_end`` in its first query, then fails before it can search or mail). This code reads either
# name and always hands the rest of the program a dict key called ``last_window_end``.
_SESSION_COLUMNS_PRE = "id, name, keywords, mode, interval_hours, custom_times, timezone, status, "
_SESSION_COLUMNS_POST = ", created_by, created_at, updated_at"


_cols = schema_guard.ColumnCache(
    schema_guard.make_column_loader(lambda: _get_pool(), lambda p: _get_conn(p), lambda p, c: _release(p, c)))
_schema_retry = schema_guard.schema_retry(_cols)


def _watermark_column() -> str:
    return _cols.name("alert_sessions", "last_window_end", "window_watermark")


def _session_columns() -> str:
    return _SESSION_COLUMNS_PRE + schema_guard.alias_select(_watermark_column(), "last_window_end") + _SESSION_COLUMNS_POST



_RUN_COLUMNS = (
    "id, session_id, run_at, window_start, window_end, status, article_count, summary, error, "
    "matched_topic_codes, config_snapshot"
)


def _dsn_kwargs() -> dict:
    return NEWS_PG.as_dsn_kwargs()


def _get_pool() -> psycopg2.pool.ThreadedConnectionPool:
    global _pool, _pool_lock
    if _pool is None:
        if _pool_lock is None:
            _pool_lock = threading.Lock()
        with _pool_lock:
            if _pool is None:
                _pool = psycopg2.pool.ThreadedConnectionPool(minconn=1, maxconn=10, **_dsn_kwargs())
                _ensure_sources_table(_pool)
    return _pool


def _release(pool: psycopg2.pool.ThreadedConnectionPool, conn) -> None:
    try:
        broken = conn.closed
    except Exception:
        broken = True
    pool.putconn(conn, close=bool(broken))


def _get_conn(pool: psycopg2.pool.ThreadedConnectionPool):
    """Check out a connection verified live, not just previously idle -- same reasoning as
    auth/session_store.py's twin of this function (NEWS_PG_HOST is a LAN address)."""
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
        return conn
    except Exception:
        _release(pool, conn)
        return pool.getconn()


def _row_to_dict(cur, row, columns=None) -> dict:
    """`columns`, when given, is used instead of `cur.description` -- needed by callers that
    loop over multiple rows sharing one cursor (list_sessions/list_active_sessions below):
    _session_row_to_dict's own join-table sub-queries overwrite `cur.description` after the
    first row, so a caller processing row N>0 must pass in the SELECT's original column list
    rather than re-reading it fresh off the (by then stale) cursor."""
    if columns is None:
        columns = [d[0] for d in cur.description]
    return dict(zip(columns, row))


# (session dict key, join table, value column) -- one row per list each session carries.
_JOIN_LISTS = (
    ("domain_codes", "alert_session_domains", "domain_code"),
    ("category_codes", "alert_session_categories", "category_code"),
    ("topic_codes", "alert_session_topics", "topic_code"),
    ("recipients", "alert_session_recipients", "email"),
    ("taxonomy_codes", "alert_session_taxonomy_v4", "code"),
    ("countries", "alert_session_countries", "country_code"),
    ("sources", "alert_session_sources", "source"),
)

# The News "Source" filter (services/sources.py): one row per picked source, 'all' for no restriction. A session with
# no rows (created before the filter existed) reads as ["all"]. Created idempotently when the pool is first built, so
# the Alert Sessions page works whether or not the full schema migration has run in this process yet.
_SOURCES_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS alert_session_sources (
    session_id BIGINT NOT NULL REFERENCES alert_sessions(id) ON DELETE CASCADE,
    source     TEXT NOT NULL CHECK (source IN ('all', 'gdelt', 'satp', 'trusted')),
    PRIMARY KEY (session_id, source)
)"""


def _ensure_sources_table(pool) -> None:
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            cur.execute(_SOURCES_TABLE_SQL)
        conn.commit()
    except Exception:
        conn.rollback()
        logger.exception("could not ensure alert_session_sources")
    finally:
        pool.putconn(conn)


def _with_default_sources(d: dict) -> dict:
    if not d.get("sources"):
        d["sources"] = ["all"]
    return d


def _session_row_to_dict(session_id: int, cur, row, columns=None) -> dict:
    d = _row_to_dict(cur, row, columns=columns)
    for key, table, column in _JOIN_LISTS:
        d[key] = _fetch_codes(cur, table, column, session_id)
    return _with_default_sources(d)


def _sessions_from_rows(cur, rows, columns) -> list[dict]:
    """Many sessions at once: one SELECT per join table (``session_id = ANY(...)``) instead of six per session.
    Same dicts, same (sorted) list order as ``_session_row_to_dict``."""
    sessions = [_row_to_dict(cur, row, columns=columns) for row in rows]
    if not sessions:
        return sessions
    ids = [d["id"] for d in sessions]
    for key, table, column in _JOIN_LISTS:
        cur.execute(f"SELECT session_id, {column} FROM {table} WHERE session_id = ANY(%s) ORDER BY {column}", (ids,))
        grouped: dict[int, list[str]] = {}
        for sid, value in cur.fetchall():
            grouped.setdefault(sid, []).append(value)
        for d in sessions:
            d[key] = grouped.get(d["id"], [])
    return [_with_default_sources(d) for d in sessions]


def _fetch_codes(cur, table: str, column: str, session_id: int) -> list[str]:
    cur.execute(f"SELECT {column} FROM {table} WHERE session_id = %s ORDER BY {column}", (session_id,))
    return [r[0] for r in cur.fetchall()]


def _replace_sources(cur, session_id: int, sources) -> None:
    """The session's picked sources ('all' when none given): a handful of rows, so plain INSERTs."""
    cur.execute("DELETE FROM alert_session_sources WHERE session_id = %s", (session_id,))
    for value in sorted(set(sources or ["all"])):
        cur.execute("INSERT INTO alert_session_sources (session_id, source) VALUES (%s, %s)", (session_id, value))


def _replace_join_rows(cur, table: str, column: str, session_id: int, values) -> None:
    cur.execute(f"DELETE FROM {table} WHERE session_id = %s", (session_id,))
    values = sorted(set(values or []))
    if values:
        psycopg2.extras.execute_values(
            cur, f"INSERT INTO {table} (session_id, {column}) VALUES %s",
            [(session_id, v) for v in values],
        )


# --- session CRUD ------------------------------------------------------------------------------

@_schema_retry
def create_session(
    *, name: str, keywords: str, mode: str, interval_hours: int | None,
    custom_times: list[str] | None, timezone: str, domain_codes, category_codes, topic_codes,
    recipients, created_by: int, taxonomy_codes=None, countries=None, sources=None,
) -> dict:
    taxonomy_store.ensure_taxonomy_loaded()
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO alert_sessions "
                "(name, keywords, mode, interval_hours, custom_times, timezone, created_by) "
                f"VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING {_session_columns()}",
                (name, keywords, mode, interval_hours, custom_times, timezone, created_by),
            )
            row = cur.fetchone()
            session_id = row[0]
            # cur.description reflects the RETURNING clause only until the next statement runs
            # on this cursor -- _row_to_dict must read it before _replace_join_rows below issues
            # its own DELETE/INSERT statements, or it raises on a None description.
            base = _row_to_dict(cur, row)
            _replace_join_rows(cur, "alert_session_domains", "domain_code", session_id, domain_codes)
            _replace_join_rows(cur, "alert_session_categories", "category_code", session_id, category_codes)
            _replace_join_rows(cur, "alert_session_topics", "topic_code", session_id, topic_codes)
            _replace_join_rows(cur, "alert_session_recipients", "email", session_id, recipients)
            _replace_join_rows(cur, "alert_session_taxonomy_v4", "code", session_id, taxonomy_codes)
            _replace_join_rows(cur, "alert_session_countries", "country_code", session_id, countries)
            _replace_sources(cur, session_id, sources)
            result = {
                **base,
                "domain_codes": _fetch_codes(cur, "alert_session_domains", "domain_code", session_id),
                "category_codes": _fetch_codes(cur, "alert_session_categories", "category_code", session_id),
                "topic_codes": _fetch_codes(cur, "alert_session_topics", "topic_code", session_id),
                "recipients": _fetch_codes(cur, "alert_session_recipients", "email", session_id),
                "taxonomy_codes": _fetch_codes(cur, "alert_session_taxonomy_v4", "code", session_id),
                "countries": _fetch_codes(cur, "alert_session_countries", "country_code", session_id),
                "sources": _fetch_codes(cur, "alert_session_sources", "source", session_id),
            }
        conn.commit()
        return _with_default_sources(result)
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(pool, conn)


@_schema_retry
def get_session(session_id: int) -> dict | None:
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(f"SELECT {_session_columns()} FROM alert_sessions WHERE id = %s", (session_id,))
            row = cur.fetchone()
            if row is None:
                return None
            return _session_row_to_dict(session_id, cur, row)
    finally:
        _release(pool, conn)


@_schema_retry
def list_sessions(*, include_deleted: bool = False, created_by: int | None = None) -> list[dict]:
    """`created_by=None` returns every user's sessions (admin view); otherwise scoped to that
    one user's own sessions, per requirement that alerts are private to their creator."""
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            clauses, params = [], []
            if not include_deleted:
                clauses.append("status <> 'deleted'")
            if created_by is not None:
                clauses.append("created_by = %s")
                params.append(created_by)
            where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
            cur.execute(f"SELECT {_session_columns()} FROM alert_sessions{where} ORDER BY id", params)
            columns = [d[0] for d in cur.description]
            rows = cur.fetchall()
            return _sessions_from_rows(cur, rows, columns)
    finally:
        _release(pool, conn)


@_schema_retry
def list_active_sessions() -> list[dict]:
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(f"SELECT {_session_columns()} FROM alert_sessions WHERE status = 'active' ORDER BY id")
            columns = [d[0] for d in cur.description]
            rows = cur.fetchall()
            return _sessions_from_rows(cur, rows, columns)
    finally:
        _release(pool, conn)


@_schema_retry
def update_session(session_id: int, **fields) -> dict | None:
    """`fields` may include any of name/keywords/mode/interval_hours/custom_times/
    timezone/status (scalar columns), plus domain_codes/category_codes/topic_codes/recipients
    (join-table replacements, each a full new list). Only the keys actually present are touched
    -- editing one field never disturbs another. Never changes last_window_end or any existing
    run."""
    scalar_columns = {
        "name", "keywords", "mode", "interval_hours", "custom_times",
        "timezone", "status",
    }
    join_tables = {
        "domain_codes": ("alert_session_domains", "domain_code"),
        "category_codes": ("alert_session_categories", "category_code"),
        "topic_codes": ("alert_session_topics", "topic_code"),
        "recipients": ("alert_session_recipients", "email"),
        "taxonomy_codes": ("alert_session_taxonomy_v4", "code"),
        "countries": ("alert_session_countries", "country_code"),
    }
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            sets = [k for k in fields if k in scalar_columns]
            if sets:
                assignments = ", ".join(f"{k} = %s" for k in sets) + ", updated_at = now()"
                cur.execute(
                    f"UPDATE alert_sessions SET {assignments} WHERE id = %s",
                    [fields[k] for k in sets] + [session_id],
                )
            for key, (table, column) in join_tables.items():
                if key in fields:
                    _replace_join_rows(cur, table, column, session_id, fields[key])
            if "sources" in fields:
                _replace_sources(cur, session_id, fields["sources"])
            cur.execute(f"SELECT {_session_columns()} FROM alert_sessions WHERE id = %s", (session_id,))
            row = cur.fetchone()
            if row is None:
                conn.commit()
                return None
            result = _session_row_to_dict(session_id, cur, row)
        conn.commit()
        return result
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(pool, conn)


# Second advisory-lock namespace: serialises only the claim below (held for one short transaction). It must not reuse
# _LOCK_NS_ALERT_SESSION, whose (ns, session_id) key is held for a session's whole multi-minute run.
_LOCK_NS_ALERT_MAIL_CLAIM = 73_05

# A claim held by a run that never finished (its row is still the 'failed' pending marker) for this long is treated as
# abandoned: the process that took it died between claiming and finishing. A send takes seconds, so this is generous.
CLAIM_STALE_MINUTES = 30


@_schema_retry
def claim_run_mail(run_id: int, holder: str, *, stale_minutes: int = CLAIM_STALE_MINUTES) -> bool:
    """The mail flag, checked AFTER the report exists and BEFORE it is mailed. Exactly one run per WINDOW (session +
    window_start + window_end) can hold it, however many processes got this far.

    Keyed on the window, not on ``run_id``: each process works on its own pending row (status 'failed', which the
    unique window index ignores), so claiming only your own row let two processes both win and both mail every
    recipient. Here a transaction-scoped advisory lock on the session serialises concurrent claimers, and the UPDATE
    refuses when another run of the same window already holds the flag (the lock holder's commit is visible to the
    next claimer's statement under READ COMMITTED).

    Another run's claim blocks this one while that run is finished (status other than 'failed') or its claim is
    younger than ``stale_minutes``. A claim older than that, on a run that never finished, belongs to a sender that
    died after claiming; it is taken over here so the window is not silently lost. The caller must then skip the
    recipients already delivered (``delivered_emails``) so nobody gets it twice.

    Before the flag columns exist (backend/schema_guard.py FLAGS) it answers True, i.e. the earlier behaviour."""
    if not (_cols.has("alert_session_runs", "mail_claimed_at") and _cols.has("alert_session_runs", "mail_claimed_by")):
        return True
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT session_id FROM alert_session_runs WHERE id = %s", (run_id,))
            row = cur.fetchone()
            if row is None:
                conn.rollback()
                return False
            cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", (_LOCK_NS_ALERT_MAIL_CLAIM, row[0]))
            cur.execute(
                "UPDATE alert_session_runs r SET mail_claimed_at = now(), mail_claimed_by = %s "
                "WHERE r.id = %s AND r.mail_claimed_at IS NULL "
                "  AND NOT EXISTS (SELECT 1 FROM alert_session_runs o "
                "                   WHERE o.session_id = r.session_id AND o.window_start = r.window_start "
                "                     AND o.window_end = r.window_end AND o.id <> r.id "
                "                     AND o.mail_claimed_at IS NOT NULL "
                "                     AND (o.status <> 'failed' "
                "                          OR o.mail_claimed_at > now() - make_interval(mins => %s))) "
                "RETURNING r.id", (holder, run_id, stale_minutes))
            claimed = cur.fetchone() is not None
        conn.commit()
        return claimed
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(pool, conn)


def delivered_emails(session_id: int, window_start: datetime, window_end: datetime) -> set[str]:
    """Lower-cased addresses that already have a successful delivery recorded for this window, on ANY run of it. After a
    takeover of an abandoned claim these are skipped, so a sender that died half way through does not make the
    recipients it already reached get the alert a second time."""
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT DISTINCT lower(d.email) FROM alert_session_run_deliveries d "
                "JOIN alert_session_runs r ON r.id = d.run_id "
                "WHERE r.session_id = %s AND r.window_start = %s AND r.window_end = %s AND d.status = 'sent'",
                (session_id, window_start, window_end))
            return {row[0] for row in cur.fetchall()}
    finally:
        conn.rollback()
        _release(pool, conn)


@_schema_retry
def advance_watermark(session_id: int, window_end: datetime) -> None:
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"UPDATE alert_sessions SET {_watermark_column()} = %s, updated_at = now() WHERE id = %s",
                (window_end, session_id),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(pool, conn)


# --- runs ----------------------------------------------------------------------------------

def find_non_failed_run(session_id: int, window_start: datetime, window_end: datetime) -> dict | None:
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {_RUN_COLUMNS} FROM alert_session_runs "
                "WHERE session_id = %s AND window_start = %s AND window_end = %s AND status <> 'failed'",
                (session_id, window_start, window_end),
            )
            row = cur.fetchone()
            return _row_to_dict(cur, row) if row else None
    finally:
        _release(pool, conn)


def create_run(
    *, session_id: int, window_start: datetime, window_end: datetime, status: str,
    article_count: int = 0, summary: str | None = None, error: str | None = None,
    matched_topic_codes=None, config_snapshot: dict,
) -> tuple[dict, bool]:
    """Insert one run row; returns (run, created). If a concurrent attempt already inserted a
    non-failed row for this exact (session_id, window_start, window_end) -- the partial unique
    index's job -- the UniqueViolation is caught and (existing_run, False) is returned. The
    caller MUST check `created`: the race loser used to carry on and attach its own articles to
    the winner's run and email every recipient again (runs with 4-9x duplicated articles)."""
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            try:
                cur.execute(
                    "INSERT INTO alert_session_runs "
                    "(session_id, window_start, window_end, status, article_count, summary, "
                    "error, matched_topic_codes, config_snapshot) "
                    f"VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING {_RUN_COLUMNS}",
                    (session_id, window_start, window_end, status, article_count, summary, error,
                     list(matched_topic_codes or []), json.dumps(config_snapshot)),
                )
                row = cur.fetchone()
                result = _row_to_dict(cur, row)
                conn.commit()
                return result, True
            except psycopg2.errors.UniqueViolation:
                conn.rollback()
                existing = find_non_failed_run(session_id, window_start, window_end)
                if existing is not None:
                    return existing, False
                raise
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(pool, conn)


def update_run_status(run_id: int, status: str) -> None:
    """Reconciles a run's status after delivery attempts ('sent' <-> 'partial'). The row itself is
    created 'failed'/pending and promoted by ``finalize_run`` (see the state machine in
    alert_session_runner.py)."""
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE alert_session_runs SET status = %s WHERE id = %s", (status, run_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(pool, conn)


def finalize_run(run_id: int, status: str) -> bool:
    """Promotes a pending run (created with status 'failed' + a pending error) to its final status
    ('sent' / 'partial' / 'no_results') and clears the error. Guarded by ``status = 'failed'`` so only
    the owner of the pending row can promote it; returns False when the row is no longer pending or when
    a non-failed run for the same window already exists (the partial unique index), i.e. somebody else
    completed the window first."""
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            try:
                cur.execute(
                    "UPDATE alert_session_runs SET status = %s, error = NULL "
                    "WHERE id = %s AND status = 'failed' RETURNING id", (status, run_id))
                done = cur.fetchone() is not None
            except psycopg2.errors.UniqueViolation:
                conn.rollback()
                return False
        conn.commit()
        return done
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(pool, conn)


def fail_run(run_id: int, error: str) -> None:
    """Leaves a run 'failed' with the reason (the retry/back-off logic then picks its window up again)."""
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE alert_session_runs SET status = 'failed', error = %s WHERE id = %s",
                        (str(error)[:2000], run_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(pool, conn)


def latest_runs(session_ids: list[int]) -> dict[int, dict]:
    """The newest run of each session in ONE query (``list_runs(sid, limit=1)`` per session is N queries)."""
    if not session_ids:
        return {}
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT DISTINCT ON (session_id) {_RUN_COLUMNS} FROM alert_session_runs "
                "WHERE session_id = ANY(%s) ORDER BY session_id, run_at DESC", (list(session_ids),))
            columns = [d[0] for d in cur.description]
            return {r["session_id"]: r for r in (dict(zip(columns, row)) for row in cur.fetchall())}
    finally:
        _release(pool, conn)


@_schema_retry
def delivered_article_urls(session_id: int, prefix: str) -> set[str]:
    """URLs starting with ``prefix`` that an earlier, non-failed run of this session already delivered. Alert Sessions use
    it so a day-dated SATP record is not repeated in every window of its day."""
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT DISTINCT a.article_url FROM alert_session_run_articles a "
                "JOIN alert_session_runs r ON r.id = a.run_id "
                "WHERE r.session_id = %s AND r.status <> 'failed' AND a.article_url LIKE %s",
                (session_id, prefix.replace("%", r"\%").replace("_", r"\_") + "%"),
            )
            return {row[0] for row in cur.fetchall()}
    finally:
        conn.commit()
        _release(pool, conn)


def create_run_articles(run_id: int, articles: list[dict]) -> None:
    if not articles:
        return
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            # Lock the run row and refuse to attach a second article set -- a backstop for any
            # deployment still running the old runner, which appended one copy per process.
            cur.execute("SELECT id FROM alert_session_runs WHERE id = %s FOR UPDATE", (run_id,))
            cur.execute("SELECT 1 FROM alert_session_run_articles WHERE run_id = %s LIMIT 1", (run_id,))
            if cur.fetchone() is not None:
                conn.rollback()
                logger.warning("run %s already has articles; not inserting a duplicate set", run_id)
                return
            psycopg2.extras.execute_values(
                cur,
                "INSERT INTO alert_session_run_articles "
                "(run_id, article_url, headline, source, published_at, matched_topic_code, ordinal) "
                "VALUES %s",
                [
                    (run_id, a["article_url"], a.get("headline", ""), a.get("source", ""),
                     a.get("published_at"), a.get("matched_topic_code"), ordinal)
                    for ordinal, a in enumerate(articles)
                ],
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(pool, conn)


def record_delivery(run_id: int, email: str, status: str, error: str | None = None) -> None:
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO alert_session_run_deliveries (run_id, email, status, error) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT (run_id, email) DO UPDATE SET "
                "status = EXCLUDED.status, error = EXCLUDED.error, sent_at = now()",
                (run_id, email, status, error),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(pool, conn)


def list_runs(session_id: int, *, limit: int = 50) -> list[dict]:
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {_RUN_COLUMNS} FROM alert_session_runs WHERE session_id = %s "
                "ORDER BY run_at DESC LIMIT %s",
                (session_id, limit),
            )
            rows = cur.fetchall()
            return [_row_to_dict(cur, row) for row in rows]
    finally:
        _release(pool, conn)


def get_run(run_id: int) -> dict | None:
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(f"SELECT {_RUN_COLUMNS} FROM alert_session_runs WHERE id = %s", (run_id,))
            row = cur.fetchone()
            if row is None:
                return None
            result = _row_to_dict(cur, row)
            cur.execute(
                # DISTINCT ON (ordinal): runs written by the old racing runner hold the same 20
                # articles 2-9 times over. Existing rows are left untouched (nothing is deleted);
                # the first copy of each position is what is read back.
                "SELECT DISTINCT ON (ordinal) article_url, headline, source, published_at, "
                "matched_topic_code, ordinal "
                "FROM alert_session_run_articles WHERE run_id = %s ORDER BY ordinal, id",
                (run_id,),
            )
            result["articles"] = [_row_to_dict(cur, r) for r in cur.fetchall()]
            cur.execute(
                "SELECT email, status, error, sent_at FROM alert_session_run_deliveries "
                "WHERE run_id = %s ORDER BY email",
                (run_id,),
            )
            result["deliveries"] = [_row_to_dict(cur, r) for r in cur.fetchall()]
            return result
    finally:
        _release(pool, conn)


# --- cross-process coordination --------------------------------------------------------------

# First key of the two-int advisory lock; the second is the session id.
_LOCK_NS_ALERT_SESSION = 73_01


@contextmanager
def session_lock(session_id: int):
    """Non-blocking, cross-process lock on one session (Postgres advisory lock on a dedicated
    connection, so it spans the whole multi-minute search + LLM + SMTP run without holding a
    pool connection open). Yields True when acquired, False when another process -- another
    deployment's ticker, or a concurrent Run Now -- is already processing this session.
    Closing the connection releases the lock even if the process dies mid-run."""
    conn = psycopg2.connect(**{"connect_timeout": 10, **_dsn_kwargs()})
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("SELECT pg_try_advisory_lock(%s, %s)", (_LOCK_NS_ALERT_SESSION, session_id))
            acquired = bool(cur.fetchone()[0])
        yield acquired
    finally:
        conn.close()


def failed_attempts(session_id: int, window_start: datetime, window_end: datetime) -> tuple[int, datetime | None]:
    """(number of failed attempts, time of the latest) for one window -- drives the retry
    back-off, so an outage doesn't write a new FAILED row every 5 minutes."""
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT count(*), max(run_at) FROM alert_session_runs "
                "WHERE session_id = %s AND window_start = %s AND window_end = %s AND status = 'failed'",
                (session_id, window_start, window_end),
            )
            count, last = cur.fetchone()
            return int(count or 0), last
    finally:
        _release(pool, conn)


def list_retryable_deliveries(session_id: int, *, max_age_hours: int, min_gap_minutes: int) -> list[dict]:
    """Failed deliveries of this session's recent runs whose last attempt (sent_at is bumped on
    every attempt) is at least `min_gap_minutes` old -- the delivery-retry queue. Only runs from
    the last `max_age_hours` are considered, so a recipient is never mailed a stale alert."""
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT d.run_id, d.email, d.error, d.sent_at "
                "FROM alert_session_run_deliveries d JOIN alert_session_runs r ON r.id = d.run_id "
                "WHERE r.session_id = %s AND d.status = 'failed' "
                "AND r.status IN ('partial', 'sent') "
                "AND r.run_at > now() - make_interval(hours => %s) "
                "AND d.sent_at < now() - make_interval(mins => %s) "
                "ORDER BY d.run_id, d.email",
                (session_id, max_age_hours, min_gap_minutes),
            )
            columns = [d[0] for d in cur.description]
            return [dict(zip(columns, row)) for row in cur.fetchall()]
    finally:
        _release(pool, conn)


def count_failed_deliveries(run_id: int) -> int:
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM alert_session_run_deliveries WHERE run_id = %s AND status = 'failed'",
                (run_id,),
            )
            return int(cur.fetchone()[0])
    finally:
        _release(pool, conn)
