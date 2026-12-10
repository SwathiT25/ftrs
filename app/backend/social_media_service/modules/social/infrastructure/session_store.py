"""Persistent (Postgres-backed) conversation session store for the social pipeline.

Independently implemented from news_backend/services/session_store.py.  Uses
the ``shaktidb_social`` database (configured via ``PG_*`` environment
variables).  Every request outcome is persisted including failures.  Only
turns whose assistant message exists (successful pipeline runs) are returned
as model context; failed turns are available via the history endpoint for
debugging/audit.

The store is concurrency-safe via per-session row-level locking
(SELECT FOR UPDATE) and a primary key (session_id, turn_id) so concurrent
requests for the same session are serialised at the database level.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from pathlib import Path

import psycopg2
import psycopg2.pool
import psycopg2.extras

from social_media_service.platform.config import PG

logger = logging.getLogger(__name__)


def _dsn_kwargs() -> dict:
    """Validate and return connection parameters from the social PG config."""
    return PG.as_dsn_kwargs()


_pool: psycopg2.pool.ThreadedConnectionPool | None = None
_pool_lock: threading.Lock | None = None
_schema_lock = threading.Lock()
_schema_applied = False
# social_media_service/modules/social/infrastructure/session_store.py -> up
# three levels to social_media_service/, then into its migrations/ directory.
_MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "migrations"


class SessionOwnershipError(Exception):
    """Raised when a caller tries to read, write, or delete a session owned
    by a different caller. Ported from Revamp's owner-scoped SessionStore —
    the legacy store had no such concept at all."""

    def __init__(self, session_id: str) -> None:
        super().__init__(f"session {session_id} is owned by a different caller")
        self.session_id = session_id


def _get_pool() -> psycopg2.pool.ThreadedConnectionPool:
    """Lazily initialise a per-process ThreadedConnectionPool for the social DB."""
    global _pool, _pool_lock
    if _pool is None:
        if _pool_lock is None:
            _pool_lock = threading.Lock()
        with _pool_lock:
            if _pool is None:
                _pool = psycopg2.pool.ThreadedConnectionPool(
                    minconn=1, maxconn=16, **_dsn_kwargs()
                )
    return _pool


def _safe_rollback(conn) -> None:
    """Roll back, tolerating a connection the remote server already dropped.

    A connection idle-disconnected by the DB server (or a network blip)
    raises ``psycopg2.InterfaceError: connection already closed`` from the
    very first operation attempted on it -- including this rollback, called
    from an ``except`` block that is already handling that same error. Left
    unguarded, that second exception replaces the original one and the real
    failure is never logged."""
    try:
        conn.rollback()
    except Exception:  # noqa: BLE001 - the connection is unusable either way
        pass


def _release(pool: psycopg2.pool.ThreadedConnectionPool, conn) -> None:
    """Return a connection to the pool -- or discard it, if it is broken.

    ``pool.putconn(conn)`` alone recycles whatever it is handed, dead or not.
    A connection the server dropped (idle timeout, restart, network blip)
    stays broken forever; putting it back anyway means the *next* request
    that draws it fails the exact same way, and the one after that, until
    every connection in the pool has been poisoned. Closing it here instead
    tells the pool to open a fresh replacement next time one is needed."""
    try:
        broken = conn.closed
    except Exception:
        broken = True
    pool.putconn(conn, close=bool(broken))


def _get_conn(pool: psycopg2.pool.ThreadedConnectionPool):
    """Check out a connection verified live, not just previously idle.

    A connection sitting unused in the pool can be silently dropped by the
    network path (NAT/firewall idle-session eviction -- PG_HOST is a LAN
    address, not local to this container) without either endpoint finding
    out; psycopg2 only discovers this the next time the connection is
    actually used. A cheap SELECT 1 here turns that into "transparently draw
    a fresh connection" instead of surfacing as an OperationalError to a
    caller that may have already done real work (e.g. a chat request whose
    answer is ready and is only now trying to persist it).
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
    """Apply every idempotent migration under migrations/ once per process,
    in filename order (000_social_history.sql, 001_..., 002_...).

    The database is external to the container, so migrations must be safe to
    run on every startup.  Keeping this at the store boundary prevents a fresh
    deployment from serving a history endpoint before its tables exist.
    """
    global _schema_applied
    if _schema_applied:
        return
    with _schema_lock:
        if _schema_applied:
            return
        migration_files = sorted(_MIGRATIONS_DIR.glob("*.sql"))
        if not migration_files:
            raise RuntimeError(f"no migrations found under {_MIGRATIONS_DIR}")
        pool = _get_pool()
        conn = _get_conn(pool)
        try:
            with conn.cursor() as cur:
                for path in migration_files:
                    cur.execute(path.read_text(encoding="utf-8"))
            conn.commit()
            _schema_applied = True
            logger.info("social conversation schema ready (%d migrations applied)",
                        len(migration_files))
        except Exception:
            _safe_rollback(conn)
            logger.exception("social conversation schema migration failed")
            raise
        finally:
            _release(pool, conn)


def _assert_owner(cur, session_id: str, owner_id: str | None) -> None:
    """Deny authenticated access to existing legacy rows without an owner.

    A missing row is allowed so a genuinely new request can create its first
    turn. Existing NULL-owner rows are deliberately inaccessible and are not
    claimed or deleted by ordinary callers.
    """
    if owner_id is None:
        return
    cur.execute("SELECT owner_id FROM social_sessions WHERE session_id = %s", (session_id,))
    row = cur.fetchone()
    if row and (row["owner_id"] is None or row["owner_id"] != owner_id):
        raise SessionOwnershipError(session_id)


def _next_sequence(conn, session_id: str) -> int:
    """Return the next logical turn number for a session, starting at 1."""
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            "SELECT COALESCE(MAX(sequence), 0) + 1 AS next_sequence FROM social_turns "
            "WHERE session_id = %s",
            (session_id,),
        )
        row = cur.fetchone()
        return int(row["next_sequence"]) if row else 1


class SessionStore:
    """Thread-safe, Postgres-backed conversation history store.

    record_turn() is the single atomic entry point for every request:
    it allocates a positive T<number> turn_id, inserts the logical turn
    (one row with user_message, optional assistant_message, outcome fields)
    plus any citations and notable quotes — all in a single commit.
    Both success and failure requests are handled by the same method.
    """

    def __init__(self, *, max_turns: int = 3) -> None:
        if not isinstance(max_turns, int) or isinstance(max_turns, bool) or max_turns < 1:
            raise ValueError("max_turns must be a positive integer")
        self.max_turns = max_turns

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    def get_history(self, session_id: str, *, owner_id: str | None = None) -> list[dict]:
        """Return *all* stored turns (one per logical request) with outcome metadata.

        Used by the public API so the client sees every request and response
        ever persisted.  Failed turns are also available for auditing.

        Raises SessionOwnershipError if ``owner_id`` is given and the session
        is recorded as owned by someone else.
        """
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id must be a non-empty string")
        pool = _get_pool()
        conn = _get_conn(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                _assert_owner(cur, session_id, owner_id)
                cur.execute(
                    """
                    SELECT turn_id, sequence, user_message, assistant_message,
                           success, failed_stage, error_text, error_id, run_stats,
                           created_at
                    FROM social_turns
                    WHERE session_id = %s
                    ORDER BY sequence ASC
                    """,
                    (session_id,),
                )
                return _row_to_messages(cur.fetchall())
        finally:
            _release(pool, conn)

    def list_sessions(self, owner_id: str | None, limit: int = 50) -> list[dict]:
        """List the caller's conversations, newest activity first (one query).

        Exact owner match only: NULL-owner legacy rows never match. Sessions
        without any stored turn are omitted (inner join), consistent with
        what the history endpoint can show. ``updated_at`` is the last turn's
        time.
        """
        if not isinstance(owner_id, str) or not owner_id.strip():
            return []
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 50
        limit = max(1, min(200, limit))
        pool = _get_pool()
        conn = _get_conn(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT s.session_id,
                           s.created_at,
                           MAX(t.created_at) AS updated_at,
                           COUNT(*) AS turn_count,
                           LEFT((array_agg(t.user_message ORDER BY t.sequence ASC))[1], 120) AS title,
                           LEFT((array_agg(t.user_message ORDER BY t.sequence DESC))[1], 200) AS last_question
                    FROM social_sessions s
                    JOIN social_turns t ON t.session_id = s.session_id
                    WHERE s.owner_id = %s
                    GROUP BY s.session_id, s.created_at
                    ORDER BY MAX(t.created_at) DESC, s.session_id ASC
                    LIMIT %s
                    """,
                    (owner_id, limit),
                )
                return [dict(r) for r in cur.fetchall()]
        finally:
            _release(pool, conn)

    def get_context(self, session_id: str, *, owner_id: str | None = None) -> list[dict]:
        """Return bounded successful turns for model context (latest N).

        Selects the latest N successful logical turns, then returns their
        reconstructed user/assistant message pairs in chronological order.
        """
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id must be a non-empty string")
        pool = _get_pool()
        conn = _get_conn(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                _assert_owner(cur, session_id, owner_id)
                cur.execute(
                    """
                    SELECT t.turn_id, t.session_id, t.sequence,
                           t.user_message,
                           t.assistant_message
                    FROM social_turns t
                    INNER JOIN (
                        SELECT turn_id
                        FROM social_turns
                        WHERE session_id = %s
                          AND assistant_message IS NOT NULL
                          AND success = true
                        ORDER BY sequence DESC
                        LIMIT %s
                    ) AS recent ON t.turn_id = recent.turn_id
                    WHERE t.session_id = %s
                      AND (user_message IS NOT NULL OR assistant_message IS NOT NULL)
                    ORDER BY t.sequence ASC
                    """,
                    (session_id, self.max_turns, session_id),
                )
                return _row_to_messages(cur.fetchall())
        finally:
            _release(pool, conn)

    def record_turn(
        self, session_id: str, user_message: str,
        assistant_message: str | None, *,
        owner_id: str | None = None,
        citations: list[dict] | None = None,
        quotes: list[dict] | None = None,
        success: bool = True,
        error: str | None = None,
        error_id: str | None = None,
        elapsed_seconds: float | None = None,
        stage: str | None = None,
        run_stats: dict | None = None,
        volume_trend: dict | None = None,
    ) -> str:
        """Persist one conversation turn atomically in a single transaction.

        Allocates a positive T<number> turn_id, inserts one row in
        social_turns (user_message, optional assistant_message, outcome fields),
        the outcome record, citations (if any), and notable quotes (if any) —
        all before one commit.

        On failure assistant_message is None but the outcome is still persisted.

        ``owner_id``, when given, is recorded on first creation of the session
        and enforced on every later turn: a different owner_id on an existing
        session raises SessionOwnershipError before anything is written.
        """
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id must be a non-empty string")

        pool = _get_pool()
        conn = _get_conn(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                # Check ownership BEFORE any write, so a hijack attempt on an
                # existing session never gets a chance to touch updated_at.
                _assert_owner(cur, session_id, owner_id)

                # Create only if absent. A concurrent first writer may have
                # created it after the precheck; never update or claim that row.
                cur.execute(
                    """
                    INSERT INTO social_sessions (session_id, owner_id) VALUES (%s, %s)
                    ON CONFLICT (session_id) DO NOTHING
                    """,
                    (session_id, owner_id),
                )
                # Recheck the actual owner under the lock before timestamps,
                # sequence allocation, or any turn writes. Keep the existing
                # owner_id=None dev policy without claiming an existing owner.
                cur.execute(
                    "SELECT session_id, owner_id FROM social_sessions WHERE session_id = %s FOR UPDATE",
                    (session_id,),
                )
                session = cur.fetchone()
                if not session:
                    raise RuntimeError(f"session {session_id} disappeared after insert")
                if owner_id is not None and (session["owner_id"] is None or session["owner_id"] != owner_id):
                    raise SessionOwnershipError(session_id)
                cur.execute(
                    "UPDATE social_sessions SET updated_at = now() WHERE session_id = %s",
                    (session_id,),
                )

                # Allocate a positive logical turn number (starts at 1).
                seq = _next_sequence(conn, session_id)
                turn_id = f"T{seq}"

                # Insert ONE row per logical turn with outcome metadata.
                cur.execute(
                    """
                    INSERT INTO social_turns
                        (turn_id, session_id, sequence, user_message,
                         assistant_message, success, failed_stage,
                         error_text, error_id, run_stats)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        turn_id, session_id, seq,
                        user_message, assistant_message,
                        success, stage, error, error_id,
                        psycopg2.extras.Json(run_stats) if run_stats else None,
                    ),
                )

                # Persist outcome metadata for *every* request (success or failure).
                cur.execute(
                    """
                    INSERT INTO social_turn_outcomes
                        (session_id, turn_id, success, answer, error, error_id,
                         elapsed_seconds, stage, run_stats, volume_trend)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        session_id, turn_id, success,
                        assistant_message, error, error_id,
                        elapsed_seconds, stage,
                        psycopg2.extras.Json(run_stats) if run_stats else None,
                        psycopg2.extras.Json(volume_trend) if volume_trend else None,
                    ),
                )

                # Persist citations for successful turns.
                #
                # Citation objects (application/schemas.py::Citation) carry
                # platform/pk/url/author/timestamp/quote_or_summary — NOT
                # id/title/snippet. The legacy app/ store read the wrong
                # field names here (c.get("id", "")/"title"/"snippet"), which
                # silently dropped id, author, timestamp and quote text on
                # every persisted citation; only url/platform happened to
                # share a name and survived. citation_id/title/snippet are
                # still written, as legacy aliases, for any older reader.
                if citations:
                    for c in citations:
                        pk = c.get("pk", "")
                        quote_or_summary = c.get("quote_or_summary")
                        cur.execute(
                            """
                            INSERT INTO social_citations
                                (session_id, turn_id, citation_id, url, title, snippet,
                                 platform, pk, author, timestamp, quote_or_summary)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            (
                                session_id, turn_id,
                                pk, c.get("url"), quote_or_summary, quote_or_summary,
                                c.get("platform"),
                                pk, c.get("author"), c.get("timestamp"), quote_or_summary,
                            ),
                        )

                # Persist notable quotes for successful turns.
                if quotes:
                    for q in quotes:
                        ts = q.get("timestamp")
                        if isinstance(ts, str) and ts:
                            try:
                                ts = datetime.fromisoformat(ts)
                            except (ValueError, TypeError):
                                ts = None
                        cur.execute(
                            """
                            INSERT INTO social_notable_quotes
                                (session_id, turn_id, quote, reason, platform, author, url, timestamp)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            (
                                session_id, turn_id,
                                q.get("quote", ""),
                                q.get("reason"),
                                q.get("platform"),
                                q.get("author"),
                                q.get("url"),
                                ts,
                            ),
                        )

                conn.commit()
            return turn_id
        except Exception:
            _safe_rollback(conn)
            logger.exception("error persisting turn for session %s", session_id)
            raise
        finally:
            _release(pool, conn)

    def get_turn_outcome(
        self, session_id: str, turn_id: str, *, owner_id: str | None = None
    ) -> dict | None:
        """Return the latest outcome metadata for a specific turn, or None."""
        pool = _get_pool()
        conn = _get_conn(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                _assert_owner(cur, session_id, owner_id)
                cur.execute(
                    """
                    SELECT success, answer, error, error_id, elapsed_seconds,
                           stage, run_stats, volume_trend
                    FROM social_turn_outcomes
                    WHERE session_id = %s AND turn_id = %s
                    ORDER BY id DESC LIMIT 1
                    """,
                    (session_id, turn_id),
                )
                row = cur.fetchone()
                if not row:
                    return None
                return dict(row)
        finally:
            _release(pool, conn)

    def get_turn_notable_quotes(
        self, session_id: str, turn_id: str, *, owner_id: str | None = None
    ) -> list[dict] | None:
        """Return the notable quotes for a specific turn, or None if none exist."""
        pool = _get_pool()
        conn = _get_conn(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                _assert_owner(cur, session_id, owner_id)
                cur.execute(
                    """
                    SELECT quote, reason, platform, author, url, timestamp
                    FROM social_notable_quotes
                    WHERE session_id = %s AND turn_id = %s
                    ORDER BY id
                    """,
                    (session_id, turn_id),
                )
                rows = cur.fetchall()
                if not rows:
                    return None
                return [
                    {
                        "quote": r["quote"],
                        "reason": r.get("reason"),
                        "platform": r.get("platform"),
                        "author": r.get("author"),
                        "url": r.get("url"),
                        "timestamp": r.get("timestamp"),
                    }
                    for r in rows
                ]
        finally:
            _release(pool, conn)

    def get_turn_citations(
        self, session_id: str, turn_id: str, *, owner_id: str | None = None
    ) -> list[dict] | None:
        """Return the citations for a specific turn, or None if none exist.

        Selects the real Citation fields (platform, pk, url, author,
        timestamp, quote_or_summary) written by record_turn — not the
        citation_id/title/snippet legacy aliases, which are kept for older
        readers but are stale copies, not the field a caller wants back.
        Returns None when the turn has no persisted citations.
        """
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id must be a non-empty string")
        if not isinstance(turn_id, str) or not turn_id.strip():
            raise ValueError("turn_id must be a non-empty string")

        pool = _get_pool()
        conn = _get_conn(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                _assert_owner(cur, session_id, owner_id)
                cur.execute(
                    """
                    SELECT platform, pk, url, author, timestamp, quote_or_summary
                    FROM social_citations
                    WHERE session_id = %s AND turn_id = %s
                    ORDER BY id
                    """,
                    (session_id, turn_id),
                )
                rows = cur.fetchall()
                if not rows:
                    return None
                return [
                    {
                        "platform": r["platform"],
                        "pk": r["pk"],
                        "url": r["url"],
                        "author": r["author"],
                        "timestamp": r["timestamp"],
                        "quote_or_summary": r["quote_or_summary"],
                    }
                    for r in rows
                ]
        finally:
            _release(pool, conn)

    def clear(self, session_id: str, *, owner_id: str | None = None) -> bool:
        """Drop a session entirely (cascade deletes turns, outcomes, citations, quotes)."""
        pool = _get_pool()
        conn = _get_conn(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                _assert_owner(cur, session_id, owner_id)
                cur.execute(
                    "DELETE FROM social_sessions WHERE session_id = %s RETURNING session_id",
                    (session_id,),
                )
                deleted = cur.fetchone() is not None
                conn.commit()
                return deleted
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            _release(pool, conn)

    def delete_turn(
        self, session_id: str, turn_id: str, *, owner_id: str | None = None
    ) -> bool:
        """Drop one logical turn (cascade deletes its outcomes, citations, quotes).

        Leaves the session row and every other turn untouched, unlike clear().
        """
        pool = _get_pool()
        conn = _get_conn(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                _assert_owner(cur, session_id, owner_id)
                cur.execute(
                    "DELETE FROM social_turns WHERE session_id = %s AND turn_id = %s "
                    "RETURNING turn_id",
                    (session_id, turn_id),
                )
                deleted = cur.fetchone() is not None
                conn.commit()
                return deleted
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            _release(pool, conn)

    # ------------------------------------------------------------------ #
    # Legacy helpers — removed from public contract to prevent non-atomic writes
    # ------------------------------------------------------------------ #

    def remember_turn(self, session_id: str, user_message: str,
                      assistant_message: str | None, *,
                      success: bool = True, error: str | None = None,
                      error_id: str | None = None,
                      elapsed_seconds: float | None = None,
                      stage: str | None = None) -> str:
        """Legacy alias — delegates to record_turn without citations/quotes.

        Deprecated: use record_turn(citations=..., quotes=...) for
        atomic persistence of response metadata.
        """
        return self.record_turn(
            session_id, user_message, assistant_message,
            success=success, error=error, error_id=error_id,
            elapsed_seconds=elapsed_seconds, stage=stage,
        )


def _row_to_messages(rows: list[dict]) -> list[dict]:
    """Convert social_turns rows to the message format expected by the API.

    Each row represents ONE logical turn.  We emit:
      - one user message (turn_id, role="user", content=user_message)
      - one assistant message (turn_id, role="assistant", content=assistant_message)
        only when assistant_message is not NULL.
    Outcome metadata (ok, failed_stage, error_text, error_id) is included on
    the assistant row when present so the history response exposes it.
    """
    msgs: list[dict] = []
    for r in rows:
        turn_id = r["turn_id"]
        created_at = r["created_at"].isoformat() if r.get("created_at") else ""
        # User message
        msgs.append({
            "turn_id": turn_id,
            "role": "user",
            "content": r["user_message"],
            "ok": True,
            "failed_stage": None,
            "error_text": "",
            "error_id": "",
            "created_at": created_at,
        })
        # Assistant message (only when present — NULL on failure)
        assistant_msg = r.get("assistant_message")
        if assistant_msg is not None:
            msgs.append({
                "turn_id": turn_id,
                "role": "assistant",
                "content": assistant_msg,
                "ok": True,
                "failed_stage": None,
                "error_text": "",
                "error_id": "",
                "created_at": created_at,
            })
        else:
            # Failed turn — expose failure metadata on the assistant row
            msgs.append({
                "turn_id": turn_id,
                "role": "assistant",
                "content": "",
                "ok": False,
                "failed_stage": r.get("failed_stage") or "",
                "error_text": r.get("error_text") or "",
                "error_id": r.get("error_id") or "",
                "created_at": created_at,
            })
    return msgs


# One process-wide store, imported by api.py.
session_store = SessionStore()
