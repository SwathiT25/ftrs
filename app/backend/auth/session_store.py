"""Postgres-backed store for login sessions (live/active-user tracking).

Same database as ``app_users`` (``NEWS_PG_*``), own small pool -- same
reasoning as ``user_store.py``: this must not compete with the chat-history
pool for a free connection, and vice versa.

Unlike ``user_store.py``, this module is touched on *every* authenticated
request across every child backend (``auth/deps.py``'s ``get_current_user``
calls ``touch_last_seen`` once per request), so it mirrors
``news_backend/services/session_store.py``'s stricter connection-liveness
pattern (``_get_conn`` verifies with ``SELECT 1`` before handing a pooled
connection back out) rather than ``user_store.py``'s simpler one.

Every public function is best-effort from the caller's point of view: session
tracking is telemetry, not a security boundary. Callers (login, logout, the
heartbeat in ``get_current_user``) catch and log any exception raised here
rather than letting a session-store hiccup break authentication itself.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, time, timedelta
from pathlib import Path

import psycopg2
import psycopg2.extras
import psycopg2.pool

from app.config import NEWS_PG

logger = logging.getLogger(__name__)

_SCHEMA_PATH = (
    Path(__file__).resolve().parents[1]
    / "news_backend"
    / "migrations"
    / "login_sessions.sql"
)
_schema_lock = threading.Lock()
_schema_applied = False

_pool: psycopg2.pool.ThreadedConnectionPool | None = None
_pool_lock: threading.Lock | None = None


def _dsn_kwargs() -> dict:
    return NEWS_PG.as_dsn_kwargs()


def _get_pool() -> psycopg2.pool.ThreadedConnectionPool:
    """Lazily initialise a per-process pool for login_sessions.

    Matches ``user_store.py``'s sizing and the same reason it was raised from
    4 to 10: this pool takes one checkout per authenticated request too (the
    heartbeat touch in get_current_user), on top of the live-user-tracking
    dashboard's own concurrent reads (roster/active/history fired together
    every poll) -- a burst that occasionally doubles under React's dev-mode
    double-invoke. A 4-connection pool measurably exhausted under that load
    (``psycopg2.pool.PoolError: connection pool exhausted``, surfaced to the
    client as a bare 500) even though the original "not heavy traffic"
    assumption held before this dashboard existed.
    """
    global _pool, _pool_lock
    if _pool is None:
        if _pool_lock is None:
            _pool_lock = threading.Lock()
        with _pool_lock:
            if _pool is None:
                _pool = psycopg2.pool.ThreadedConnectionPool(
                    minconn=1, maxconn=10, **_dsn_kwargs()
                )
    return _pool


def _safe_rollback(conn) -> None:
    try:
        conn.rollback()
    except Exception:  # noqa: BLE001 - the connection is unusable either way
        pass


def _release(pool: psycopg2.pool.ThreadedConnectionPool, conn) -> None:
    try:
        broken = conn.closed
    except Exception:
        broken = True
    pool.putconn(conn, close=bool(broken))


def _get_conn(pool: psycopg2.pool.ThreadedConnectionPool):
    """Check out a connection verified live, not just previously idle.

    See ``news_backend/services/session_store.py``'s twin of this function
    for why: NEWS_PG_HOST is a LAN address, not local to this container, so a
    pooled-idle connection can be silently dropped by the network path.
    """
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
        return conn
    except Exception:
        _release(pool, conn)
        return pool.getconn()


def ensure_schema() -> None:
    """Apply the idempotent login_sessions migration once per process."""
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
            logger.info("login_sessions schema ready")
        except Exception:
            _safe_rollback(conn)
            logger.exception("login_sessions schema migration failed")
            raise
        finally:
            _release(pool, conn)


def record_login(
    *, user_id: int, jti: str, ip_address: str, user_agent: str, expires_at: datetime
) -> None:
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO login_sessions
                    (user_id, jti, ip_address, user_agent, expires_at)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (jti) DO NOTHING
                """,
                (user_id, jti, ip_address, user_agent, expires_at),
            )
        conn.commit()
    except Exception:
        _safe_rollback(conn)
        logger.exception("failed to record login session for user_id=%s", user_id)
        raise
    finally:
        _release(pool, conn)


def touch_last_seen(jti: str) -> None:
    """Refresh a session's last-seen timestamp.

    Throttled to at most once per 15s per session (the WHERE clause below) so
    a client making many API calls per second doesn't turn into a write on
    every single one. A no-op, not an error, if *jti* has no open session row
    (token predates this feature, or the session was already closed).
    """
    if not jti:
        return
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE login_sessions
                SET last_seen_at = now()
                WHERE jti = %s
                  AND logged_out_at IS NULL
                  AND last_seen_at < now() - interval '15 seconds'
                """,
                (jti,),
            )
        conn.commit()
    except Exception:
        _safe_rollback(conn)
        logger.exception("failed to touch last_seen_at for a session")
        raise
    finally:
        _release(pool, conn)


def record_logout(jti: str) -> bool:
    """Close the session for *jti*. Returns whether an open row was found."""
    if not jti:
        return False
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE login_sessions
                SET logged_out_at = now()
                WHERE jti = %s AND logged_out_at IS NULL
                RETURNING id
                """,
                (jti,),
            )
            closed = cur.fetchone() is not None
        conn.commit()
        return closed
    except Exception:
        _safe_rollback(conn)
        logger.exception("failed to record logout for a session")
        raise
    finally:
        _release(pool, conn)


def is_session_active(jti: str) -> bool:
    """Fail-closed check used by the Social Monitor broker, not telemetry."""
    if not jti:
        return False
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT 1 FROM login_sessions
                WHERE jti = %s AND logged_out_at IS NULL AND expires_at > now()
                """,
                (jti,),
            )
            return cur.fetchone() is not None
    except Exception:
        _safe_rollback(conn)
        raise
    finally:
        _release(pool, conn)


def list_roster(active_window_seconds: int) -> list[dict]:
    """One row per app_users account with live status + concurrency count.

    ``active_session_count`` is how many of that account's sessions are open
    and have been seen within *active_window_seconds* -- greater than 1 means
    the same credentials are logged in from more than one place right now.

    Ordered by ``last_seen_at`` descending (an account never seen at all sorts
    last) -- the most recently/currently active account is always on top, and
    that ordering shifts on its own as usage changes since it re-derives from
    live data on every call rather than a fixed rank. A currently-online
    account's last_seen_at is, by construction, within active_window_seconds
    of now -- more recent than any truly-offline account's -- so this single
    sort key naturally keeps "online" accounts above "recently active" ones
    above "never active" ones, with no separate online-first tiebreak needed.
    """
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                """
                SELECT
                    u.id AS user_id,
                    u.username,
                    u.full_name,
                    u.role,
                    u.is_active AS account_enabled,
                    COUNT(s.id) FILTER (
                        WHERE s.logged_out_at IS NULL
                          AND s.expires_at > now()
                          AND s.last_seen_at > now() - make_interval(secs => %s)
                    ) AS active_session_count,
                    MAX(s.last_seen_at) AS last_seen_at
                FROM app_users u
                LEFT JOIN login_sessions s ON s.user_id = u.id
                GROUP BY u.id, u.username, u.full_name, u.role, u.is_active
                ORDER BY last_seen_at DESC NULLS LAST, u.username ASC
                """,
                (active_window_seconds,),
            )
            rows = cur.fetchall()
        return [
            {
                "user_id": r["user_id"],
                "username": r["username"],
                "full_name": r["full_name"],
                "role": r["role"],
                "account_enabled": r["account_enabled"],
                "active_session_count": int(r["active_session_count"] or 0),
                "is_online": int(r["active_session_count"] or 0) > 0,
                "last_seen_at": r["last_seen_at"].isoformat() if r["last_seen_at"] else None,
            }
            for r in rows
        ]
    finally:
        _release(pool, conn)


def list_active_sessions(active_window_seconds: int) -> list[dict]:
    """Raw per-session rows for the currently-active drill-down view.

    ``session_seq`` numbers each user's sessions 1, 2, 3... in the order they
    first logged in, over that user's *entire* history (not just the active
    window) -- so when the same credentials are used from two places at
    once, "Session 1" and "Session 2" are stable, distinct labels the UI can
    show side by side, and stay attached to the same login/logout pair as
    that specific session ages out of the active window or closes.

    ``current_module``/``current_path``/``module_updated_at`` are this
    session's last self-reported location (see ``record_module_visit``) --
    what that specific login is doing right now, not a history.
    """
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                """
                SELECT id, user_id, username, full_name, ip_address, user_agent,
                       login_at, last_seen_at, session_seq,
                       current_module, current_path, module_updated_at
                FROM (
                    SELECT s.id, s.user_id, u.username, u.full_name,
                           s.ip_address, s.user_agent, s.login_at, s.last_seen_at,
                           s.logged_out_at, s.expires_at,
                           s.current_module, s.current_path, s.module_updated_at,
                           ROW_NUMBER() OVER (
                               PARTITION BY s.user_id ORDER BY s.login_at ASC, s.id ASC
                           ) AS session_seq
                    FROM login_sessions s
                    JOIN app_users u ON u.id = s.user_id
                ) ranked
                WHERE logged_out_at IS NULL
                  AND expires_at > now()
                  AND last_seen_at > now() - make_interval(secs => %s)
                ORDER BY last_seen_at DESC
                """,
                (active_window_seconds,),
            )
            rows = cur.fetchall()
        return [
            {
                "id": r["id"],
                "user_id": r["user_id"],
                "username": r["username"],
                "full_name": r["full_name"],
                "session_seq": r["session_seq"],
                "ip_address": r["ip_address"],
                "user_agent": r["user_agent"],
                "login_at": r["login_at"].isoformat() if r["login_at"] else None,
                "last_seen_at": r["last_seen_at"].isoformat() if r["last_seen_at"] else None,
                "current_module": r["current_module"] or None,
                "current_path": r["current_path"] or None,
                "module_updated_at": r["module_updated_at"].isoformat()
                if r["module_updated_at"]
                else None,
            }
            for r in rows
        ]
    finally:
        _release(pool, conn)


def record_module_visit(*, jti: str, module: str, path: str) -> None:
    """Record that the session for *jti* navigated to *module*/*path*.

    Always refreshes login_sessions' "current location" columns, but only
    appends a new module_activity row when *module*/*path* actually differ
    from what was already recorded -- a no-op log-wise if *jti* has no open
    session (token predates this feature, or the session already closed).

    This distinction matters because router.jsx pings this on every route
    change AND on a 60s heartbeat while a tab just sits on one page (to keep
    last_seen_at fresh for an idle-but-open tab). Before this guard, that
    heartbeat inserted a new "still on the same page" row every single
    minute -- a handful of idle tabs left open for an hour could fill the
    admin dashboard's whole capped module-activity window with repeats of
    their own unchanged location, scrolling every other session's real
    navigation history out of view within minutes. The heartbeat's actual
    job (liveness) doesn't need a log entry; only an actual navigation does.
    """
    if not jti:
        return
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, user_id, current_module, current_path FROM login_sessions "
                "WHERE jti = %s AND logged_out_at IS NULL",
                (jti,),
            )
            row = cur.fetchone()
            if row is None:
                conn.commit()
                return
            session_id, user_id, old_module, old_path = row
            cur.execute(
                "UPDATE login_sessions SET current_module = %s, current_path = %s, "
                "module_updated_at = now() WHERE id = %s",
                (module, path, session_id),
            )
            if old_module != module or old_path != path:
                cur.execute(
                    "INSERT INTO module_activity (session_id, user_id, module, path) "
                    "VALUES (%s, %s, %s, %s)",
                    (session_id, user_id, module, path),
                )
        conn.commit()
    except Exception:
        _safe_rollback(conn)
        logger.exception("failed to record module visit")
        raise
    finally:
        _release(pool, conn)


def list_module_activity_filtered(
    *,
    user_id: int | None,
    date_from: str | None,
    date_to: str | None,
    limit: int,
) -> list[dict]:
    """list_module_activity, optionally scoped to one account and/or a visited_at date
    range (both endpoints inclusive) -- same optional/independent-filters shape as
    list_history_filtered, and for the same reason (one query, not a duplicate per
    scope). ``session_seq`` lets a caller group this log by user and then by which of
    that user's sessions did the navigating, rather than a single flat chronological
    list.
    """
    where = []
    params: list = []
    if user_id is not None:
        where.append("m.user_id = %s")
        params.append(user_id)
    if date_from:
        where.append("m.visited_at >= %s::date")
        params.append(date_from)
    if date_to:
        where.append("m.visited_at < (%s::date + interval '1 day')")
        params.append(date_to)
    where_sql = f"WHERE {' AND '.join(where)}" if where else ""

    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                f"""
                SELECT m.id, m.user_id, u.username, u.full_name, m.session_id,
                       ranked.session_seq, m.module, m.path, m.visited_at
                FROM module_activity m
                JOIN app_users u ON u.id = m.user_id
                JOIN (
                    SELECT id, user_id,
                           ROW_NUMBER() OVER (
                               PARTITION BY user_id ORDER BY login_at ASC, id ASC
                           ) AS session_seq
                    FROM login_sessions
                ) ranked ON ranked.id = m.session_id
                {where_sql}
                ORDER BY m.visited_at DESC
                LIMIT %s
                """,
                (*params, limit),
            )
            rows = cur.fetchall()
        return [
            {
                "id": r["id"],
                "user_id": r["user_id"],
                "username": r["username"],
                "full_name": r["full_name"],
                "session_id": r["session_id"],
                "session_seq": r["session_seq"],
                "module": r["module"],
                "path": r["path"],
                "visited_at": r["visited_at"].isoformat() if r["visited_at"] else None,
            }
            for r in rows
        ]
    finally:
        _release(pool, conn)


def list_module_activity(limit: int) -> list[dict]:
    """Most recent module/page navigations across every account, newest first, capped
    at *limit* -- the unfiltered case of list_module_activity_filtered."""
    return list_module_activity_filtered(
        user_id=None, date_from=None, date_to=None, limit=limit
    )


def _split_into_days(start: datetime, end: datetime):
    """Yield (date, minutes) for the portion of [start, end) on each calendar day it
    touches, so a segment spanning midnight attributes correctly to both days instead
    of all of it landing on whichever day it started."""
    cur = start
    while cur < end:
        day_end = datetime.combine(cur.date() + timedelta(days=1), time.min, tzinfo=cur.tzinfo)
        piece_end = min(end, day_end)
        minutes = (piece_end - cur).total_seconds() / 60.0
        if minutes > 0:
            yield cur.date(), minutes
        cur = piece_end


def module_time_breakdown(
    *, user_id: int | None, date_from: str, date_to: str
) -> list[dict]:
    """How many minutes each account spent on each module, per calendar day, within
    [date_from, date_to] (inclusive both ends).

    Derived, not stored: module_activity is raw point-events ("session X navigated to
    module Y at time T"), so time spent on a module is the gap until whatever the SAME
    session's next event says -- or, for a session's last event in view, until it went
    idle (last_seen_at) or logged out (logged_out_at), whichever bounds it. This has to
    be computed here rather than stored, since an open session's bound depends on "now"
    and would go stale the moment it was written down.

    Walking segments is done in Python, not SQL: the data volume per account/range is
    small (module_activity only grows on an actual navigation, never on the 60s
    heartbeat -- see record_module_visit), and the day-splitting logic reads far more
    clearly as a loop than as a recursive window-function query.

    ``user_id=None`` computes this across every account at once (the "export all
    users" case) -- the segment logic is identical either way, one session at a time;
    only the session set fetched changes. Each returned row also carries `user_id`/
    `username` (even in single-user mode) so callers don't need a second lookup.
    """
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            # Window bounds as real TIMESTAMPTZ values (not Python-side date parsing),
            # so they compare directly against everything else fetched below without
            # having to guess what timezone this connection resolves TIMESTAMPTZ into.
            cur.execute(
                "SELECT %s::date::timestamptz AS start_ts, "
                "(%s::date + interval '1 day')::timestamptz AS end_ts",
                (date_from, date_to),
            )
            bounds = cur.fetchone()
            window_start, window_end = bounds["start_ts"], bounds["end_ts"]

            # Sessions that overlap the window at all -- one that logged in earlier and
            # is still open (or closed after the window opened) still contributes
            # whatever slice of it falls inside [date_from, date_to].
            sess_where = [
                "s.login_at < (%s::date + interval '1 day')",
                "(s.logged_out_at IS NULL OR s.logged_out_at >= %s::date)",
            ]
            sess_params: list = [date_to, date_from]
            if user_id is not None:
                sess_where.append("s.user_id = %s")
                sess_params.append(user_id)
            cur.execute(
                f"""
                SELECT s.id AS session_id, s.user_id, u.username,
                       s.login_at, s.logged_out_at, s.last_seen_at, s.expires_at
                FROM login_sessions s
                JOIN app_users u ON u.id = s.user_id
                WHERE {' AND '.join(sess_where)}
                """,
                tuple(sess_params),
            )
            sessions = {r["session_id"]: r for r in cur.fetchall()}
            if not sessions:
                return []
            session_ids = list(sessions.keys())

            # The module each of those sessions was already on AT window start -- the
            # latest navigation strictly before date_from, if any ("carry-in" state).
            cur.execute(
                """
                SELECT DISTINCT ON (session_id) session_id, module
                FROM module_activity
                WHERE session_id = ANY(%s) AND visited_at < %s::date
                ORDER BY session_id, visited_at DESC
                """,
                (session_ids, date_from),
            )
            carry_in = {r["session_id"]: r["module"] for r in cur.fetchall()}

            # Every navigation actually inside the window.
            cur.execute(
                """
                SELECT session_id, module, visited_at
                FROM module_activity
                WHERE session_id = ANY(%s)
                  AND visited_at >= %s::date AND visited_at < (%s::date + interval '1 day')
                ORDER BY session_id, visited_at ASC
                """,
                (session_ids, date_from, date_to),
            )
            in_window: dict[int, list] = {}
            for r in cur.fetchall():
                in_window.setdefault(r["session_id"], []).append(r)

        agg: dict[tuple, float] = {}  # (user_id, username, date, module) -> minutes
        for session_id, sess in sessions.items():
            points = []
            if session_id in carry_in:
                points.append((window_start, carry_in[session_id]))
            points.extend((r["visited_at"], r["module"]) for r in in_window.get(session_id, []))
            if not points:
                continue

            session_end_bound = sess["logged_out_at"] or sess["last_seen_at"] or window_end
            segment_cap = min(window_end, session_end_bound)

            for i, (start, module) in enumerate(points):
                end = points[i + 1][0] if i + 1 < len(points) else segment_cap
                if end <= start:
                    continue
                for day, minutes in _split_into_days(start, end):
                    key = (sess["user_id"], sess["username"], day, module)
                    agg[key] = agg.get(key, 0.0) + minutes

        return [
            {
                "user_id": uid,
                "username": uname,
                "date": d.isoformat(),
                "module": module,
                "minutes": round(mins, 1),
            }
            for (uid, uname, d, module), mins in agg.items()
        ]
    finally:
        _release(pool, conn)


def list_history_filtered(
    *,
    user_id: int | None,
    date_from: str | None,
    date_to: str | None,
    limit: int,
    active_window_seconds: int,
) -> list[dict]:
    """list_history, optionally scoped to one account and/or a login_at date range
    (both endpoints inclusive). Every filter is independent and optional -- passing
    none of them reproduces list_history's own unfiltered result exactly (that
    function is now a thin wrapper over this one), so the existing dashboard poll and
    the new per-user/date-range timeline share one query instead of two copies drifting
    apart.

    Filtering happens in the OUTER query only, never inside the session_seq subquery,
    so a user's session numbering always reflects their entire history regardless of
    which slice of it this call asks for -- "session #3" means the same thing whether
    you're looking at all of it or just one day of it.

    ``is_active`` uses the EXACT SAME predicate as list_roster/list_active_sessions
    (open, not expired, seen within active_window_seconds) -- without this, a session
    with no logout row yet but a stale last_seen_at reads as "Signed in" here while
    being invisible from the active-sessions/roster counts, which looks like the two
    views disagree. It's a real third state (open but idle/gone dark), not a bug in
    either query -- surfacing it explicitly is the fix.
    """
    where = []
    params: list = []
    if user_id is not None:
        where.append("user_id = %s")
        params.append(user_id)
    if date_from:
        where.append("login_at >= %s::date")
        params.append(date_from)
    if date_to:
        where.append("login_at < (%s::date + interval '1 day')")
        params.append(date_to)
    where_sql = f"WHERE {' AND '.join(where)}" if where else ""

    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                f"""
                SELECT id, user_id, username, full_name, ip_address, user_agent,
                       login_at, last_seen_at, logged_out_at, session_seq,
                       (logged_out_at IS NULL
                        AND expires_at > now()
                        AND last_seen_at > now() - make_interval(secs => %s)) AS is_active
                FROM (
                    SELECT s.id, s.user_id, u.username, u.full_name,
                           s.ip_address, s.user_agent,
                           s.login_at, s.last_seen_at, s.logged_out_at, s.expires_at,
                           ROW_NUMBER() OVER (
                               PARTITION BY s.user_id ORDER BY s.login_at ASC, s.id ASC
                           ) AS session_seq
                    FROM login_sessions s
                    JOIN app_users u ON u.id = s.user_id
                ) ranked
                {where_sql}
                ORDER BY login_at DESC
                LIMIT %s
                """,
                (active_window_seconds, *params, limit),
            )
            rows = cur.fetchall()
        return [
            {
                "id": r["id"],
                "user_id": r["user_id"],
                "username": r["username"],
                "full_name": r["full_name"],
                "session_seq": r["session_seq"],
                "ip_address": r["ip_address"],
                "user_agent": r["user_agent"],
                "login_at": r["login_at"].isoformat() if r["login_at"] else None,
                "last_seen_at": r["last_seen_at"].isoformat() if r["last_seen_at"] else None,
                "logged_out_at": r["logged_out_at"].isoformat() if r["logged_out_at"] else None,
                "is_active": bool(r["is_active"]),
            }
            for r in rows
        ]
    finally:
        _release(pool, conn)


def list_history(limit: int, active_window_seconds: int) -> list[dict]:
    """Most recent login/logout events across every account, newest first, capped at
    *limit* -- the unfiltered case of list_history_filtered, kept as its own function
    since it's the one the fast unfiltered dashboard poll calls every 5s."""
    return list_history_filtered(
        user_id=None,
        date_from=None,
        date_to=None,
        limit=limit,
        active_window_seconds=active_window_seconds,
    )


def record_chat_question(*, jti: str, chatbot: str, question: str) -> int | None:
    """Record that the session for *jti* asked *question* of *chatbot*.

    Returns the new row's id (needed by the caller to later call
    mark_chat_answered once the RAG pipeline actually responds -- that's what
    turns this row from "live/processing" into "answered"), or None if *jti*
    has no open session (token predates this feature, or the session already
    closed) -- same reasoning as record_module_visit.
    """
    if not jti:
        return None
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                WITH sess AS (
                    SELECT id, user_id FROM login_sessions
                    WHERE jti = %s AND logged_out_at IS NULL
                )
                INSERT INTO chat_activity (session_id, user_id, chatbot, question)
                SELECT id, user_id, %s, %s FROM sess
                RETURNING id
                """,
                (jti, chatbot, question),
            )
            row = cur.fetchone()
        conn.commit()
        return row[0] if row else None
    except Exception:
        _safe_rollback(conn)
        logger.exception("failed to record chat activity")
        raise
    finally:
        _release(pool, conn)


def mark_chat_answered(activity_id: int) -> None:
    """Close out a chat_activity row once ChatbotPanel.jsx's request settles
    (success or failure -- "still processing" is what "live" means, not "got
    a good answer"). A no-op if *activity_id* is falsy or already closed."""
    if not activity_id:
        return
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE chat_activity SET answered_at = now() "
                "WHERE id = %s AND answered_at IS NULL",
                (activity_id,),
            )
        conn.commit()
    except Exception:
        _safe_rollback(conn)
        logger.exception("failed to mark chat activity answered")
        raise
    finally:
        _release(pool, conn)


def chat_live_counts(window_seconds: int = 90, min_display_seconds: int = 6) -> list[dict]:
    """One row per chatbot with at least one question currently "live" right
    now: either genuinely still in flight (asked, not yet answered, within
    *window_seconds* -- a safety net so a crashed tab that never gets to
    report "done" doesn't leave a phantom count stuck forever), OR answered
    so quickly that it would otherwise never overlap a poll tick at all.

    The live-user-tracking dashboard polls this on a fixed interval (5s by
    default) -- a question that both starts and finishes inside one gap
    between polls is, from the dashboard's point of view, invisible: not
    "wrong", just too short to ever land inside a poll window. Counting
    anything asked within the last *min_display_seconds* regardless of
    answered_at gives every question a real chance to be seen "live" at least
    once, at the cost of it staying lit a few seconds after it's actually
    done -- a live *indicator* whose whole point is being seen, not a
    perfectly precise "still processing" flag.
    """
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                """
                SELECT chatbot, COUNT(*) AS live_count
                FROM chat_activity
                WHERE (answered_at IS NULL AND asked_at > now() - make_interval(secs => %s))
                   OR asked_at > now() - make_interval(secs => %s)
                GROUP BY chatbot
                """,
                (window_seconds, min_display_seconds),
            )
            rows = cur.fetchall()
        return [{"chatbot": r["chatbot"], "live_count": int(r["live_count"])} for r in rows]
    finally:
        _release(pool, conn)


def list_chat_activity(limit: int) -> list[dict]:
    """Most recent chatbot questions, newest first, capped at *limit*.

    ``session_seq`` -- the same per-user 1, 2, 3... numbering used by
    list_module_activity/list_history -- distinguishes which of that user's
    concurrent sessions actually asked this, the same way it does everywhere
    else in this dashboard.
    """
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                """
                SELECT c.id, c.user_id, u.username, u.full_name, c.session_id,
                       ranked.session_seq, c.chatbot, c.question, c.asked_at
                FROM chat_activity c
                JOIN app_users u ON u.id = c.user_id
                JOIN (
                    SELECT id, user_id,
                           ROW_NUMBER() OVER (
                               PARTITION BY user_id ORDER BY login_at ASC, id ASC
                           ) AS session_seq
                    FROM login_sessions
                ) ranked ON ranked.id = c.session_id
                ORDER BY c.asked_at DESC
                LIMIT %s
                """,
                (limit,),
            )
            rows = cur.fetchall()
        return [
            {
                "id": r["id"],
                "user_id": r["user_id"],
                "username": r["username"],
                "full_name": r["full_name"],
                "session_id": r["session_id"],
                "session_seq": r["session_seq"],
                "chatbot": r["chatbot"],
                "question": r["question"],
                "asked_at": r["asked_at"].isoformat() if r["asked_at"] else None,
            }
            for r in rows
        ]
    finally:
        _release(pool, conn)


def chat_usage_summary() -> list[dict]:
    """One row per chatbot: how many questions today, how many all-time, and the most
    recent question. "Today" is the database's own now()::date -- whatever local
    calendar day this connection resolves to, same as every other date-bucketed query
    in this module."""
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                """
                SELECT chatbot,
                       COUNT(*) FILTER (WHERE asked_at >= now()::date) AS questions_today,
                       COUNT(*) AS total_questions,
                       MAX(asked_at) AS last_asked_at
                FROM chat_activity
                GROUP BY chatbot
                ORDER BY total_questions DESC
                """
            )
            rows = cur.fetchall()
        return [
            {
                "chatbot": r["chatbot"],
                "questions_today": int(r["questions_today"]),
                "total_questions": int(r["total_questions"]),
                "last_asked_at": r["last_asked_at"].isoformat() if r["last_asked_at"] else None,
            }
            for r in rows
        ]
    finally:
        _release(pool, conn)


def chat_usage_daily(*, chatbot: str, date_from: str, date_to: str) -> list[dict]:
    """Query count per day for one chatbot, within [date_from, date_to] (inclusive both
    ends) -- the day-by-day history behind chat_usage_summary's questions_today/
    total_questions figures, for the "view history" drill-down on the chat usage
    panel."""
    pool = _get_pool()
    conn = _get_conn(pool)
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                """
                SELECT asked_at::date AS date, COUNT(*) AS questions
                FROM chat_activity
                WHERE chatbot = %s
                  AND asked_at >= %s::date AND asked_at < (%s::date + interval '1 day')
                GROUP BY asked_at::date
                ORDER BY date DESC
                """,
                (chatbot, date_from, date_to),
            )
            rows = cur.fetchall()
        return [
            {"date": r["date"].isoformat(), "questions": int(r["questions"])}
            for r in rows
        ]
    finally:
        _release(pool, conn)
