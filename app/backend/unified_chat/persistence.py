"""Owner-scoped unified-chat persistence; schema is installed manually.

This module never creates or migrates schema. Production connections reuse the
News session-store pool and are acquired only inside short repository calls;
no connection or transaction is held while the model/adapters run.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol

logger = logging.getLogger(__name__)


class RepositoryUnavailable(RuntimeError):
    pass


class RepositoryConflict(RuntimeError):
    pass


class SessionNotFound(RuntimeError):
    pass


@dataclass(frozen=True)
class Claim:
    session_id: str
    turn_id: str
    sequence: int
    claim_token: str
    claim_version: int
    replay: dict[str, Any] | None = None
    mode: str | None = None


class UnifiedChatRepository(Protocol):
    async def is_available(self) -> bool: ...
    async def claim_turn(self, **kwargs: Any) -> Claim: ...
    async def get_memory(self, **kwargs: Any) -> list[dict[str, Any]]: ...
    async def get_conversation_state(self, *, owner_id: str, session_id: str, allowed_modes: set[str]) -> dict[str, Any] | None: ...
    async def complete_turn(self, claim: Claim, **kwargs: Any) -> None: ...
    async def fail_turn(self, claim: Claim, **kwargs: Any) -> None: ...
    async def list_sessions(self, owner_id: str, allowed_modes: set[str], limit: int) -> list[dict[str, Any]]: ...
    async def get_history(self, owner_id: str, session_id: str, allowed_modes: set[str]) -> list[dict[str, Any]]: ...
    async def delete_session(self, owner_id: str, session_id: str) -> bool: ...
    async def delete_turn(self, owner_id: str, session_id: str, turn_id: str) -> bool: ...


class PostgresUnifiedChatRepository:
    """Postgres adapter for the manually-installed unified_chat_* tables."""

    def __init__(self, *, pool_factory=None, acquire=None, release=None, operation_timeout_s: float = 3.0):
        if pool_factory is None or acquire is None or release is None:
            from news_backend.services import session_store

            pool_factory = pool_factory or session_store._get_pool
            acquire = acquire or session_store._get_conn
            release = release or session_store._release
        self._pool_factory = pool_factory
        self._acquire = acquire
        self._release = release
        self._operation_timeout_s = max(0.2, min(float(operation_timeout_s), 10.0))
        self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="unified-chat-db")
        self._slots = threading.BoundedSemaphore(8)

    async def _run(self, fn, *args):
        if not self._slots.acquire(blocking=False):
            raise RepositoryUnavailable("Unified chat persistence is busy")
        loop = asyncio.get_running_loop()
        try:
            future = self._executor.submit(fn, *args)
        except Exception:
            self._slots.release()
            raise RepositoryUnavailable("Unified chat persistence is unavailable")
        future.add_done_callback(lambda _future: self._slots.release())
        try:
            wrapped = asyncio.wrap_future(future, loop=loop)
            return await asyncio.wait_for(asyncio.shield(wrapped), timeout=self._operation_timeout_s)
        except asyncio.TimeoutError as exc:
            wrapped.add_done_callback(self._consume_future_result)
            raise RepositoryUnavailable("Unified chat persistence operation timed out") from exc
        except asyncio.CancelledError:
            if "wrapped" in locals():
                wrapped.add_done_callback(self._consume_future_result)
            raise
        except (RepositoryUnavailable, RepositoryConflict, SessionNotFound):
            raise
        except Exception as exc:  # noqa: BLE001 - do not surface driver/DB details to callers
            logger.warning("Unified chat persistence operation failed", exc_info=True)
            raise RepositoryUnavailable("Unified chat persistence is unavailable") from exc

    @staticmethod
    def _consume_future_result(future: asyncio.Future[Any]) -> None:
        try:
            future.exception()
        except (asyncio.CancelledError, Exception):
            pass

    def _connection(self):
        pool = self._pool_factory()
        conn = self._acquire(pool)
        return pool, conn

    def _readonly_available(self) -> bool:
        pool, conn = self._connection()
        try:
            with conn.cursor() as cur:
                cur.execute("SET LOCAL statement_timeout = '1500ms'")
                cur.execute(
                    "SELECT to_regclass('public.unified_chat_sessions') IS NOT NULL "
                    "AND to_regclass('public.unified_chat_turns') IS NOT NULL"
                )
                row = cur.fetchone()
            conn.rollback()
            return bool(row and row[0])
        finally:
            self._release(pool, conn)

    async def is_available(self) -> bool:
        # This read-only schema probe is only called after UNIFIED_CHAT_ENABLED.
        return await self._run(self._readonly_available)

    def _claim_turn(self, owner_id, session_id, session_id_supplied, request_id, payload_hash, submitted_query, mode, lease_seconds) -> Claim:
        from psycopg2.extras import RealDictCursor

        owner = int(owner_id)
        sid, rid = uuid.UUID(str(session_id)), uuid.UUID(str(request_id))
        new_token = uuid.uuid4()
        pool, conn = self._connection()
        try:
            with conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute("SET LOCAL statement_timeout = '2500ms'")
                    cur.execute("SET LOCAL lock_timeout = '1000ms'")
                    cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"{owner}:{rid}",))
                    cur.execute(
                        "SELECT turn_id, session_id, sequence_no, payload_hash, mode, status, response_json, "
                        "claim_token, claim_version, lease_until, lease_until > now() AS lease_live FROM unified_chat_turns "
                        "WHERE owner_id=%s AND request_id=%s FOR UPDATE", (owner, str(rid))
                    )
                    existing = cur.fetchone()
                    if existing:
                        if existing["payload_hash"] != payload_hash or (
                            session_id_supplied and str(existing["session_id"]) != str(sid)
                        ):
                            raise RepositoryConflict("request_id payload mismatch")
                        if existing["status"] in ("complete", "partial", "failed", "cancelled"):
                            response = existing["response_json"]
                            if isinstance(response, str):
                                response = json.loads(response)
                            return Claim(
                                str(existing["session_id"]), str(existing["turn_id"]),
                                existing["sequence_no"], "", existing["claim_version"],
                                replay=response, mode=existing["mode"],
                            )
                        sid = uuid.UUID(str(existing["session_id"]))
                    if not session_id_supplied and not existing:
                        cur.execute(
                            "INSERT INTO unified_chat_sessions (session_id, owner_id) VALUES (%s, %s) "
                            "ON CONFLICT (session_id) DO NOTHING", (str(sid), owner)
                        )
                    cur.execute(
                        "SELECT session_id, owner_id, next_sequence, active_request_id, active_claim_token, "
                        "active_lease_until, active_lease_until > now() AS active_lease_live "
                        "FROM unified_chat_sessions WHERE session_id=%s FOR UPDATE", (str(sid),)
                    )
                    session = cur.fetchone()
                    if not session or session["owner_id"] != owner:
                        raise SessionNotFound("Session not found")
                    if existing:
                        if existing["lease_live"]:
                            raise RepositoryConflict("request already in progress")
                        if str(session["active_request_id"]) != str(rid):
                            raise RepositoryConflict("request claim was superseded")
                        version = int(existing["claim_version"]) + 1
                        cur.execute(
                            "UPDATE unified_chat_turns SET claim_token=%s, claim_version=%s, "
                            "lease_until=now() + (%s * interval '1 second'), updated_at=now() "
                            "WHERE turn_id=%s RETURNING turn_id",
                            (str(new_token), version, lease_seconds, str(existing["turn_id"])),
                        )
                        cur.execute(
                            "UPDATE unified_chat_sessions SET active_request_id=%s, active_claim_token=%s, "
                            "active_claim_version=%s, active_lease_until=now() + (%s * interval '1 second') "
                            "WHERE session_id=%s AND owner_id=%s",
                            (str(rid), str(new_token), version, lease_seconds, str(sid), owner),
                        )
                        return Claim(str(sid), str(existing["turn_id"]), existing["sequence_no"], str(new_token), version, mode=mode)
                    if session["active_request_id"] and session["active_lease_live"]:
                        raise RepositoryConflict("session already has an in-progress turn")
                    if session["active_request_id"]:
                        # Fence an expired session request before admitting the
                        # next turn; its late worker can no longer persist.
                        cur.execute(
                            "UPDATE unified_chat_turns SET status='failed', claim_token=%s, "
                            "claim_version=claim_version+1, lease_until=NULL, response_json=%s::jsonb, "
                            "completed_at=now(), updated_at=now() WHERE owner_id=%s AND request_id=%s AND status='pending'",
                            (str(uuid.uuid4()), json.dumps({"status": "failed", "error": "claim_expired"}), owner, str(session["active_request_id"])),
                        )
                    sequence = int(session["next_sequence"])
                    turn_id = uuid.uuid4()
                    cur.execute(
                        "INSERT INTO unified_chat_turns (turn_id, session_id, owner_id, sequence_no, request_id, "
                        "payload_hash, submitted_query, mode, status, claim_token, claim_version, lease_until) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'pending',%s,1,now() + (%s * interval '1 second'))",
                        (str(turn_id), str(sid), owner, sequence, str(rid), payload_hash, submitted_query, mode, str(new_token), lease_seconds),
                    )
                    cur.execute(
                        "UPDATE unified_chat_sessions SET next_sequence=%s, active_request_id=%s, "
                        "active_claim_token=%s, active_claim_version=1, active_lease_until=now() + (%s * interval '1 second'), "
                        "updated_at=now() WHERE session_id=%s AND owner_id=%s",
                        (sequence + 1, str(rid), str(new_token), lease_seconds, str(sid), owner),
                    )
                    return Claim(str(sid), str(turn_id), sequence, str(new_token), 1, mode=mode)
        except (RepositoryConflict, SessionNotFound):
            conn.rollback()
            raise
        finally:
            self._release(pool, conn)

    async def claim_turn(self, **kwargs: Any) -> Claim:
        return await self._run(self._claim_turn, kwargs["owner_id"], kwargs["session_id"], kwargs.get("session_id_supplied", False), kwargs["request_id"], kwargs["payload_hash"], kwargs["submitted_query"], kwargs["mode"], kwargs.get("lease_seconds", 120))

    def _get_memory(self, owner_id, session_id, allowed_modes, limit):
        from psycopg2.extras import RealDictCursor

        pool, conn = self._connection()
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SET LOCAL statement_timeout = '2500ms'")
                cur.execute(
                    "SELECT t.turn_id, t.submitted_query AS user_message, t.mode, t.status, t.created_at, "
                    "t.response_json->'resolved_question' AS resolved_question, "
                    "t.response_json->'dialogue_topics' AS dialogue_topics, "
                    "t.response_json->>'status' AS response_status, "
                    "CASE WHEN t.response_json->>'status'='clarification_required' "
                    "THEN left(t.answer_markdown, 500) END AS assistant_clarification "
                    "FROM unified_chat_turns t JOIN unified_chat_sessions s "
                    "ON s.session_id=t.session_id AND s.owner_id=t.owner_id "
                    "WHERE t.owner_id=%s AND t.session_id=%s AND t.status IN ('complete','partial') "
                    "AND t.mode = ANY(%s) ORDER BY t.sequence_no DESC LIMIT %s",
                    (int(owner_id), str(uuid.UUID(str(session_id))), list(allowed_modes), limit),
                )
                rows = list(cur.fetchall())
            conn.rollback()
            result = []
            for row in reversed(rows):
                item = dict(row)
                capsule = item.pop("resolved_question", None)
                topics = item.pop("dialogue_topics", None)
                response_status = item.pop("response_status", None)
                asked = item.pop("assistant_clarification", None)
                parsed = []
                for value in (capsule, topics):
                    if isinstance(value, str):
                        try:
                            value = json.loads(value)
                        except json.JSONDecodeError:
                            value = None
                    parsed.append(value)
                capsule, topics = parsed
                response_json: dict[str, Any] = {}
                if capsule is not None:
                    response_json["resolved_question"] = capsule
                if topics is not None:
                    response_json["dialogue_topics"] = topics
                if response_status == "clarification_required":
                    response_json["status"] = response_status
                    if asked:
                        response_json["assistant_clarification"] = asked
                item["response_json"] = response_json
                result.append(item)
            return result
        except Exception as exc:
            conn.rollback()
            if getattr(exc, "pgcode", None) == "02000":
                raise SessionNotFound("Session not found") from exc
            raise
        finally:
            self._release(pool, conn)

    async def get_memory(self, *, owner_id: str, session_id: str, allowed_modes: set[str], limit: int = 6) -> list[dict[str, Any]]:
        return await self._run(self._get_memory, owner_id, session_id, allowed_modes, max(0, min(limit, 6)))

    def _get_conversation_state(self, owner_id, session_id, allowed_modes):
        from psycopg2.extras import RealDictCursor

        pool, conn = self._connection()
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SET LOCAL statement_timeout = '2500ms'")
                cur.execute(
                    "SELECT t.response_json->'_conversation_state' AS state "
                    "FROM unified_chat_turns t JOIN unified_chat_sessions s "
                    "ON s.session_id=t.session_id AND s.owner_id=t.owner_id "
                    "WHERE t.owner_id=%s AND t.session_id=%s AND t.status IN ('complete','partial') "
                    "AND t.mode = ANY(%s) AND t.response_json->'_conversation_state' IS NOT NULL "
                    "ORDER BY t.sequence_no DESC LIMIT 1",
                    (int(owner_id), str(uuid.UUID(str(session_id))), list(allowed_modes)),
                )
                row = cur.fetchone()
            conn.rollback()
            state = row["state"] if row else None
            if isinstance(state, str):
                try:
                    state = json.loads(state)
                except json.JSONDecodeError:
                    state = None
            return state if isinstance(state, dict) else None
        except Exception:
            conn.rollback()
            raise
        finally:
            self._release(pool, conn)

    async def get_conversation_state(self, *, owner_id: str, session_id: str, allowed_modes: set[str]) -> dict[str, Any] | None:
        """Latest stored conversation state from an owner's currently authorized turns, else None."""
        return await self._run(self._get_conversation_state, owner_id, session_id, allowed_modes)

    def _finish(self, claim, owner_id, status, response, answer_markdown, citations, coverage, timings_ms):
        pool, conn = self._connection()
        try:
            with conn:
                with conn.cursor() as cur:
                    cur.execute("SET LOCAL statement_timeout = '2500ms'")
                    cur.execute(
                        "UPDATE unified_chat_turns SET status=%s, response_json=%s::jsonb, answer_markdown=%s, "
                        "citations_json=%s::jsonb, coverage_json=%s::jsonb, timings_json=%s::jsonb, "
                        "completed_at=now(), updated_at=now(), lease_until=NULL "
                        "WHERE turn_id=%s AND owner_id=%s AND claim_token=%s AND claim_version=%s AND status='pending'",
                        (status, json.dumps(response, default=str), answer_markdown, json.dumps(citations, default=str), json.dumps(coverage, default=str), json.dumps(timings_ms, default=str), claim.turn_id, int(owner_id), claim.claim_token, claim.claim_version),
                    )
                    if cur.rowcount != 1:
                        raise RepositoryConflict("turn claim was superseded")
                    cur.execute(
                        "UPDATE unified_chat_sessions SET active_request_id=NULL, active_claim_token=NULL, "
                        "active_claim_version=NULL, active_lease_until=NULL, updated_at=now() "
                        "WHERE session_id=%s AND owner_id=%s AND active_claim_token=%s AND active_claim_version=%s",
                        (claim.session_id, int(owner_id), claim.claim_token, claim.claim_version),
                    )
        except RepositoryConflict:
            conn.rollback()
            raise
        finally:
            self._release(pool, conn)

    async def complete_turn(self, claim: Claim, **kwargs: Any) -> None:
        await self._run(self._finish, claim, kwargs["owner_id"], kwargs.get("status", "complete"), kwargs["response"], kwargs["answer_markdown"], kwargs["citations"], kwargs["coverage"], kwargs["timings_ms"])

    async def fail_turn(self, claim: Claim, **kwargs: Any) -> None:
        await self._run(self._finish, claim, kwargs["owner_id"], kwargs.get("status", "failed"), kwargs.get("response", {}), "", [], {}, {})

    def _list_sessions(self, owner_id, allowed_modes, limit):
        from psycopg2.extras import RealDictCursor
        pool, conn = self._connection()
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SET LOCAL statement_timeout = '2500ms'")
                # One card per conversation, shaped like the News/Social session lists
                # (title, last_question, turn_count): counted over the turns this caller
                # may still see (complete/partial, currently entitled modes).
                cur.execute(
                    "SELECT s.session_id, s.created_at, MAX(t.created_at) AS updated_at, "
                    "COUNT(*) AS turn_count, "
                    "LEFT((array_agg(t.submitted_query ORDER BY t.sequence_no ASC))[1], 120) AS title, "
                    "LEFT((array_agg(t.submitted_query ORDER BY t.sequence_no DESC))[1], 200) AS last_question, "
                    "array_agg(DISTINCT t.mode) AS modes "
                    "FROM unified_chat_sessions s JOIN unified_chat_turns t "
                    "ON t.session_id=s.session_id AND t.owner_id=s.owner_id "
                    "WHERE s.owner_id=%s AND t.status IN ('complete','partial') AND t.mode = ANY(%s) "
                    "GROUP BY s.session_id, s.created_at "
                    "ORDER BY MAX(t.created_at) DESC, s.session_id ASC LIMIT %s",
                    (int(owner_id), sorted(allowed_modes), limit),
                )
                rows = [dict(row) for row in cur.fetchall()]
            conn.rollback()
            return rows
        finally:
            self._release(pool, conn)

    async def list_sessions(self, owner_id: str, allowed_modes: set[str], limit: int = 50) -> list[dict[str, Any]]:
        return await self._run(self._list_sessions, owner_id, allowed_modes, max(1, min(int(limit), 100)))

    def _get_history(self, owner_id, session_id, allowed_modes):
        from psycopg2.extras import RealDictCursor
        pool, conn = self._connection()
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SET LOCAL statement_timeout = '2500ms'")
                cur.execute("SELECT 1 FROM unified_chat_sessions WHERE owner_id=%s AND session_id=%s", (int(owner_id), str(uuid.UUID(str(session_id)))))
                if cur.fetchone() is None:
                    raise SessionNotFound("Session not found")
                cur.execute(
                    "SELECT turn_id, submitted_query, answer_markdown, mode, coverage_json, citations_json, created_at, "
                    "response_json->'timings_ms' AS timings_ms "
                    "FROM unified_chat_turns WHERE owner_id=%s AND session_id=%s AND status IN ('complete','partial') "
                    "AND mode = ANY(%s) ORDER BY sequence_no ASC",
                    (int(owner_id), str(uuid.UUID(str(session_id))), list(allowed_modes)),
                )
                rows = [dict(row) for row in cur.fetchall()]
            conn.rollback()
            return rows
        except SessionNotFound:
            conn.rollback()
            raise
        finally:
            self._release(pool, conn)

    async def get_history(self, owner_id: str, session_id: str, allowed_modes: set[str]) -> list[dict[str, Any]]:
        return await self._run(self._get_history, owner_id, session_id, allowed_modes)

    def _delete_session(self, owner_id, session_id):
        pool, conn = self._connection()
        try:
            with conn:
                with conn.cursor() as cur:
                    cur.execute("SET LOCAL statement_timeout = '2500ms'")
                    cur.execute("DELETE FROM unified_chat_sessions WHERE owner_id=%s AND session_id=%s", (int(owner_id), str(uuid.UUID(str(session_id)))))
                    return cur.rowcount == 1
        finally:
            self._release(pool, conn)

    async def delete_session(self, owner_id: str, session_id: str) -> bool:
        return await self._run(self._delete_session, owner_id, session_id)

    def _delete_turn(self, owner_id, session_id, turn_id):
        pool, conn = self._connection()
        try:
            with conn:
                with conn.cursor() as cur:
                    cur.execute("SET LOCAL statement_timeout = '2500ms'")
                    cur.execute(
                        "DELETE FROM unified_chat_turns WHERE owner_id=%s AND session_id=%s AND turn_id=%s "
                        "AND status <> 'pending'",
                        (int(owner_id), str(uuid.UUID(str(session_id))), str(uuid.UUID(str(turn_id)))),
                    )
                    return cur.rowcount == 1
        finally:
            self._release(pool, conn)

    async def delete_turn(self, owner_id: str, session_id: str, turn_id: str) -> bool:
        return await self._run(self._delete_turn, owner_id, session_id, turn_id)


_repository: UnifiedChatRepository | None = None


def get_repository() -> UnifiedChatRepository:
    """Return the lazy production repository; tests inject an offline fake."""
    global _repository
    if _repository is None:
        _repository = PostgresUnifiedChatRepository()
    return _repository
