"""Postgres-backed persistence for the daily digest subscription (settings) and run history.

Same database as ``app_users``/``alert_sessions`` (``NEWS_PG_*``), own small pool -- same
reasoning as ``alert_session_store.py``. Every user gets their own settings row and history,
keyed by ``user_id``, so one account's digest is never visible to or editable by another --
this replaced a single global JSON file (``backend/data/digest_settings.json`` /
``digest_history.json``) that had no per-user concept at all and doesn't survive a fresh
container/deploy.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime
from contextlib import contextmanager
import uuid
from pathlib import Path

import psycopg2
import psycopg2.pool

from app.config import NEWS_PG
import schema_guard

logger = logging.getLogger("backend.digest_store")

_SCHEMA_PATH = Path(__file__).resolve().parent.parent / "migrations" / "digest_schema.sql"
_MAX_HISTORY = 90

_schema_lock = threading.Lock()
_schema_applied = False

_pool: psycopg2.pool.ThreadedConnectionPool | None = None
_pool_lock: threading.Lock | None = None

# ``send_time`` was renamed in the shared database (backend/schema_guard.py) so that older code, which names it in its
# first query, fails before it can send. This code reads either name and always exposes a ``send_time`` key.
_SETTINGS_PRE = "keyword, to_emails, "
_SETTINGS_POST = ", timezone, enabled, countries, root_codes, event_codes, mode, taxonomy_codes, updated_at"
_HISTORY_COLUMNS = "id, date, keyword, count, status, error, sent_at"
# Per-run tracking columns (migrations/digest_schema.sql). Read and written only when the table has them.
_HISTORY_EXTRA = ("recipients", "scheduled_for", "run_type", "attempt", "error_kind")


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
    return _pool


def _release(pool: psycopg2.pool.ThreadedConnectionPool, conn) -> None:
    try:
        broken = conn.closed
    except Exception:
        broken = True
    pool.putconn(conn, close=bool(broken))


def _get_conn(pool: psycopg2.pool.ThreadedConnectionPool):
    """Check out a connection verified live, not just previously idle -- same reasoning as
    alert_session_store.py's twin of this function (NEWS_PG_HOST is a LAN address)."""
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
        return conn
    except Exception:
        _release(pool, conn)
        return pool.getconn()


def ensure_schema() -> None:
    """Apply the idempotent digest_schema migration once per process."""
    global _schema_applied
    if _schema_applied:
        return
    with _schema_lock:
        if _schema_applied:
            return
        migration = _SCHEMA_PATH.read_text(encoding="utf-8")
        pool = _get_pool()
        conn = _get_conn(pool)
        try:
            with conn.cursor() as cur:
                cur.execute(migration)
            conn.commit()
            _schema_applied = True
            logger.info("digest schema ready")
        except Exception:
            conn.rollback()
            logger.exception("digest schema migration failed")
            raise
        finally:
            _release(pool, conn)


_cols = schema_guard.ColumnCache(schema_guard.make_column_loader(lambda: _get_pool(), lambda p: _get_conn(p), lambda p, c: _release(p, c)))


def _send_time_column() -> str:
    return _cols.name("digest_settings", "send_time", "send_at_local")


def _settings_columns() -> str:
    return _SETTINGS_PRE + schema_guard.alias_select(_send_time_column(), "send_time") + _SETTINGS_POST


def _history_extra() -> list[str]:
    """The tracking columns this database actually has (all of them once the migration has run)."""
    cols = _cols.columns("digest_history")
    return [c for c in _HISTORY_EXTRA if c in cols]


def _history_columns() -> str:
    return ", ".join([_HISTORY_COLUMNS, *_history_extra()])


def _not_a_test_run() -> str:
    """SQL fragment that leaves 'Send Test Now' rows out of the "has today's digest gone out / how many attempts" checks.
    Without the run_type column (or for rows written before it) every row counts, as it always did."""
    return " AND run_type IS DISTINCT FROM 'test'" if "run_type" in _cols.columns("digest_history") else ""


_schema_retry = schema_guard.schema_retry(_cols)


def _row_to_dict(cur, row) -> dict | None:
    if row is None:
        return None
    columns = [d[0] for d in cur.description]
    return dict(zip(columns, row))


@_schema_retry
def load_settings(user_id: int) -> dict | None:
    ensure_schema()
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {_settings_columns()} FROM digest_settings WHERE user_id = %s", (user_id,)
            )
            row = cur.fetchone()
            settings = _row_to_dict(cur, row)
            if settings is not None:
                settings["updated_at"] = settings["updated_at"].isoformat()
            return settings
    finally:
        _release(pool, conn)


@_schema_retry
def save_settings(user_id: int, settings: dict) -> None:
    ensure_schema()
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            st = _send_time_column()
            cur.execute(
                f"""
                INSERT INTO digest_settings
                    (user_id, keyword, to_emails, {st}, timezone, enabled,
                     countries, root_codes, event_codes, mode, taxonomy_codes, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
                ON CONFLICT (user_id) DO UPDATE SET
                    keyword = EXCLUDED.keyword, to_emails = EXCLUDED.to_emails,
                    {st} = EXCLUDED.{st}, timezone = EXCLUDED.timezone,
                    enabled = EXCLUDED.enabled, countries = EXCLUDED.countries,
                    root_codes = EXCLUDED.root_codes, event_codes = EXCLUDED.event_codes,
                    mode = EXCLUDED.mode, taxonomy_codes = EXCLUDED.taxonomy_codes,
                    updated_at = now()
                """,
                (
                    user_id, settings["keyword"], settings["to_emails"], settings["send_time"],
                    settings["timezone"], settings["enabled"], settings.get("countries") or [],
                    settings.get("root_codes") or [], settings.get("event_codes") or [],
                    settings.get("mode") or "current", settings.get("taxonomy_codes") or [],
                ),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(pool, conn)


@_schema_retry
def list_all_settings() -> list[dict]:
    """Every user's saved settings, for scheduling one cron job per user at process start."""
    ensure_schema()
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(f"SELECT user_id, {_settings_columns()} FROM digest_settings")
            rows = cur.fetchall()
            results = []
            for row in rows:
                d = _row_to_dict(cur, row)
                d["updated_at"] = d["updated_at"].isoformat()
                results.append(d)
            return results
    finally:
        _release(pool, conn)


@_schema_retry
def load_history(user_id: int) -> list[dict]:
    ensure_schema()
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {_history_columns()} FROM digest_history WHERE user_id = %s "
                "ORDER BY sent_at DESC",
                (user_id,),
            )
            rows = cur.fetchall()
            history = []
            for row in rows:
                entry = _row_to_dict(cur, row)
                entry["sent_at"] = entry["sent_at"].isoformat()
                if entry.get("scheduled_for") is not None:
                    entry["scheduled_for"] = entry["scheduled_for"].isoformat()
                history.append(entry)
            return history
    finally:
        _release(pool, conn)


@_schema_retry
def append_history(user_id: int, entry: dict) -> dict:
    """Returns the stored entry (with its generated `id`) so callers can hand it straight back
    as an API response instead of re-reading history."""
    ensure_schema()
    entry = {"id": uuid.uuid4().hex, **entry}
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            extra = _history_extra()
            cur.execute(
                f"INSERT INTO digest_history (id, user_id, date, keyword, count, status, error, sent_at"
                f"{''.join(', ' + c for c in extra)}) "
                f"VALUES (%s, %s, %s, %s, %s, %s, %s, %s{', %s' * len(extra)})",
                (
                    entry["id"], user_id, entry["date"], entry["keyword"], entry.get("count", 0),
                    entry["status"], entry.get("error"), entry["sent_at"],
                    *(entry.get(c) for c in extra),
                ),
            )
            # Keep only the most recent _MAX_HISTORY rows per user, same cap the old
            # JSON-file store enforced.
            cur.execute(
                "DELETE FROM digest_history WHERE user_id = %s AND id NOT IN ("
                "  SELECT id FROM digest_history WHERE user_id = %s "
                "  ORDER BY sent_at DESC LIMIT %s"
                ")",
                (user_id, user_id, _MAX_HISTORY),
            )
        conn.commit()
        return entry
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(pool, conn)


def delete_history_entry(user_id: int, entry_id: str) -> bool:
    """Returns True if an entry was actually removed."""
    ensure_schema()
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM digest_history WHERE id = %s AND user_id = %s", (entry_id, user_id)
            )
            deleted = cur.rowcount > 0
        conn.commit()
        return deleted
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(pool, conn)


_LOCK_NS_DIGEST = 73_02


@contextmanager
def digest_lock(user_id: int):
    """Non-blocking cross-process lock on one user's digest run (advisory lock on a dedicated
    connection). Every deployment registers the same cron job, so without this each one sent its
    own copy of the digest. Yields True when acquired."""
    conn = psycopg2.connect(**{"connect_timeout": 10, **_dsn_kwargs()})
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("SELECT pg_try_advisory_lock(%s, %s)", (_LOCK_NS_DIGEST, user_id))
            acquired = bool(cur.fetchone()[0])
        yield acquired
    finally:
        conn.close()


@_schema_retry
def claim_send(user_id: int, send_at: datetime, holder: str, *, stale_minutes: int = 20) -> bool:
    """The send flag, checked AFTER the digest is generated and BEFORE it is mailed: one atomic UPDATE claims today's send
    time for this process; every other process gets False and sends nothing. A claim left behind by a process that died
    before sending is taken over after ``stale_minutes``. Before the flag columns exist (backend/schema_guard.py FLAGS)
    it answers True, i.e. the earlier behaviour."""
    if not (_cols.has("digest_settings", "send_claimed_for") and _cols.has("digest_settings", "send_claimed_at")):
        return True
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE digest_settings SET send_claimed_for = %s, send_claimed_at = now() "
                "WHERE user_id = %s AND (send_claimed_for IS NULL OR send_claimed_for < %s "
                "  OR (send_claimed_for = %s AND send_claimed_at < now() - make_interval(mins => %s))) "
                "RETURNING user_id", (send_at, user_id, send_at, send_at, stale_minutes))
            claimed = cur.fetchone() is not None
        conn.commit()
        return claimed
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(pool, conn)


@_schema_retry
def release_send(user_id: int, send_at: datetime) -> None:
    """Give today's claim back after a FAILED send, so the retry logic can try again."""
    if not (_cols.has("digest_settings", "send_claimed_for") and _cols.has("digest_settings", "send_claimed_at")):
        return
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE digest_settings SET send_claimed_for = NULL, send_claimed_at = NULL "
                        "WHERE user_id = %s AND send_claimed_for = %s", (user_id, send_at))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(pool, conn)


def already_ran(user_id: int, since: datetime) -> bool:
    """True when a digest run completed (sent, or nothing to send) at or after `since` -- today's
    send time. Keyed on the send time, not the calendar day, so moving the time later in the day
    (after today's digest already went out) still sends at the new time, while the same send
    time can never go out twice."""
    ensure_schema()
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM digest_history WHERE user_id = %s AND sent_at >= %s "
                "AND status IN ('sent', 'no_results')" + _not_a_test_run() + " LIMIT 1",
                (user_id, since),
            )
            return cur.fetchone() is not None
    finally:
        _release(pool, conn)


def today_attempts(user_id: int, since: datetime) -> tuple[bool, int, datetime | None]:
    """(completed since `since`, failed attempts since `since`, time of the last failed
    attempt) where `since` is today's send time -- what the digest ticker needs to decide
    whether to (re)try today's digest."""
    ensure_schema()
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT bool_or(status IN ('sent', 'no_results')), "
                "count(*) FILTER (WHERE status = 'failed'), "
                "max(sent_at) FILTER (WHERE status = 'failed') "
                "FROM digest_history WHERE user_id = %s AND sent_at >= %s" + _not_a_test_run(),
                (user_id, since),
            )
            done, failed, last_failed = cur.fetchone()
            return bool(done), int(failed or 0), last_failed
    finally:
        _release(pool, conn)


@_schema_retry
def set_enabled(user_id: int, enabled: bool) -> bool:
    """Pause or resume the digest without touching the rest of the settings (the card's switch must not save a
    half-edited form). Returns False when the user has no digest configured."""
    ensure_schema()
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE digest_settings SET enabled = %s, updated_at = now() WHERE user_id = %s",
                        (bool(enabled), user_id))
            changed = cur.rowcount > 0
        conn.commit()
        return changed
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(pool, conn)
