"""Persistent (Postgres-backed) conversation session store for the news pipeline.

Independently implemented from app/session_store.py.  Uses the
``shaktidb_news`` database (configured via ``NEWS_PG_*`` environment
variables).  Persists full TurnCapsule metadata, per-turn citations, and
request outcomes including failures.  Only successful turns are returned as
model context.

Concurrency-safe via per-session row-level locking (SELECT FOR UPDATE)
and a primary key (session_id, turn_id) so concurrent requests for the
same session are serialised at the database level.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
import threading
from contextlib import contextmanager
from contextvars import ContextVar
import uuid
from datetime import datetime, timezone

import psycopg2
import psycopg2.pool
import psycopg2.extras
from fastapi import HTTPException

from app.config import NEWS_PG

from .stage_metrics import (
    NullStageMetricsSink,
    PostgresStageMetricsSink,
    StageMetricsSink,
    build_stage_metrics_payload,
)

logger = logging.getLogger(__name__)
_session_owner: ContextVar[str | None] = ContextVar("news_chat_session_owner", default=None)


class SessionOwnershipError(HTTPException):
    """A session exists but is not owned by the authenticated caller."""

    def __init__(self, session_id: str):
        super().__init__(status_code=404, detail="Chat session not found.")


def _assert_session_owner(cur, session_id: str, owner_id: str | None, *, for_update: bool = False) -> bool:
    """Return existence and deny unowned/mismatched rows to signed-in users."""
    owner_id = owner_id or _session_owner.get()
    if owner_id is None:
        raise SessionOwnershipError("authenticated owner is required")
    try:
        suffix = " FOR UPDATE" if for_update else ""
        cur.execute(f"SELECT owner_id FROM news_sessions WHERE session_id = %s{suffix}", (session_id,))
    except psycopg2.errors.UndefinedColumn as exc:
        raise HTTPException(status_code=503, detail="Chat ownership migration is required before News chat can be used.") from exc
    row = cur.fetchone()
    if row and (row["owner_id"] is None or str(row["owner_id"]) != str(owner_id)):
        raise SessionOwnershipError(session_id)
    return row is not None


@contextmanager
def owner_scope(owner_id: str):
    """Bind an authenticated owner to this request/task context only."""
    if not owner_id:
        raise SessionOwnershipError("authenticated owner is required")
    token = _session_owner.set(str(owner_id))
    try:
        yield
    finally:
        _session_owner.reset(token)

_SCHEMA_PATH = Path(__file__).resolve().parents[1] / "migrations" / "news_history.sql"
_schema_lock = threading.Lock()
_schema_applied = False


def ensure_schema() -> None:
    """Apply the idempotent news-history migration once per process."""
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
            logger.info("news conversation schema ready")
        except Exception:
            _safe_rollback(conn)
            logger.exception("news conversation schema migration failed")
            raise
        finally:
            _release(pool, conn)


def _dsn_kwargs() -> dict:
    return NEWS_PG.as_dsn_kwargs()


_pool: psycopg2.pool.ThreadedConnectionPool | None = None
_pool_lock: threading.Lock | None = None


def _get_pool() -> psycopg2.pool.ThreadedConnectionPool:
    """Lazily initialise a per-process ThreadedConnectionPool for the news DB."""
    global _pool, _pool_lock
    if _pool is None:
        if _pool_lock is None:
            _pool_lock = threading.Lock()
        with _pool_lock:
            if _pool is None:
                _pool = psycopg2.pool.ThreadedConnectionPool(
                    minconn=2, maxconn=16, **_dsn_kwargs()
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

    Same reasoning as app/session_store.py's twin of this function: NEWS_PG_HOST
    is a LAN address, not local to this container, so a connection idle in the
    pool can be silently dropped by the network path without either endpoint
    finding out until it's actually used. A cheap SELECT 1 here turns that
    into "transparently draw a fresh connection" instead of surfacing as an
    OperationalError to a caller that may have already done real work (this is
    exactly what turned a completed 48s chat pipeline run into a 500 -- the
    connection used to persist the answer had gone stale sitting in the pool).
    """
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
        return conn
    except Exception:
        _release(pool, conn)
        return pool.getconn()


def _next_sequence(conn, session_id: str) -> int:
    """Return the next logical turn number for a session (T1, T2, …)."""
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            "SELECT COALESCE(MAX(sequence), 0) + 1 AS coalesce FROM news_turns "
            "WHERE session_id = %s",
            (session_id,),
        )
        row = cur.fetchone()
        return int(row["coalesce"]) if row else 1


def _reconstruct_capsule(row: dict) -> "TurnCapsule":
    """Construct a real TurnCapsule from a DB row dict for get_memory().

    Uses attribute-style field names so normalize_capsule_like works
    correctly when the ConversationMemory __post_init__ calls it.
    """
    from rag_pipeline_updated.memory_capsule import (
        CitationAnchor,
        TurnCapsule,
    )

    # source_refs is stored as JSONB — decode to list of dicts.
    raw_refs = row.get("source_refs_conversation_reference_only") or []
    if isinstance(raw_refs, str):
        try:
            raw_refs = json.loads(raw_refs)
        except (json.JSONDecodeError, TypeError):
            raw_refs = []

    anchors = tuple(
        # T33: CitationAnchor.chunk_id renamed to doc_id. This value is the
        # persisted positional "ordinal" (a source-list index string like
        # "1"), not a real doc/chunk identifier -- unchanged by the rename,
        # see CitationAnchor's docstring.
        CitationAnchor(
            doc_id=str(ref.get("ordinal", "")),
            heading=str(ref.get("heading", "") or ""),
            sourceurl=str(ref.get("sourceurl", "") or ""),
        )
        for ref in raw_refs
        if str(ref.get("ordinal", ""))
    )

    def _str_list(val):
        if val is None:
            return []
        if isinstance(val, (list, tuple)):
            return [str(v) for v in val]
        return [str(val)]

    # Use the capsule's internal validators.
    from rag_pipeline_updated.memory_capsule import (
        CapsuleValidationError,
        MAX_ANCHORS,
        MAX_DIMENSION_CHARS,
        MAX_DIMENSIONS,
        MAX_ENTITY_CHARS,
        MAX_ENTITIES,
        MAX_FOLLOW_UP_CHARS,
        MAX_FOLLOW_UPS,
        MAX_HEADING_CHARS,
        MAX_INTENT_CHARS,
        MAX_INTENTS,
        MAX_OUTLINE_ITEM_CHARS,
        MAX_OUTLINE_ITEMS,
        MAX_SOURCEURL_CHARS,
        MAX_SUBMITTED_QUERY_CHARS,
        MAX_TOPIC_CHARS,
        _optional_text,
    )

    try:
        return TurnCapsule(
            turn_id=row["turn_id"],
            submitted_query=row["submitted_query"],
            resolved_query=row["resolved_query"],
            as_of=_optional_text(row.get("as_of"), limit=40),
            topic=_optional_text(row.get("topic"), limit=MAX_TOPIC_CHARS),
            entities=tuple(_str_list(row.get("entities"))[:MAX_ENTITIES]),
            query_intent=tuple(_str_list(row.get("query_intent"))[:MAX_INTENTS]),
            dimensions=tuple(_str_list(row.get("dimensions"))[:MAX_DIMENSIONS]),
            answer_outline=tuple(_str_list(row.get("answer_outline"))[:MAX_OUTLINE_ITEMS]),
            follow_up_hooks=tuple(_str_list(row.get("follow_up_hooks"))[:MAX_FOLLOW_UPS]),
            citation_anchors=anchors[:MAX_ANCHORS],
        )
    except CapsuleValidationError:
        # Fallback: bare-minimum capsule from whatever data survived.
        return TurnCapsule(
            turn_id=row["turn_id"],
            submitted_query=row["submitted_query"],
            resolved_query=row["resolved_query"],
        )


class SessionStore:
    """Thread-safe, Postgres-backed news conversation history store.

    record_result() and record_failure() are the single atomic entry points
    for every request: they allocate a positive T<number> turn_id, insert the
    logical turn row plus the outcome record and citations (on success) in
    a single commit.

    get_memory() constructs real TurnCapsule and CitationAnchor instances
    from the database and sets next_turn_number above the highest persisted
    logical turn.
    """

    def __init__(self, *, max_turns: int | None = None,
                 max_total_chars: int | None = None,
                 stage_metrics_sink: StageMetricsSink | None = None) -> None:
        """Create a store with the pipeline's bounded context limits.

        The optional limits preserve the old in-memory store's constructor
        contract for callers/tests while the rows themselves remain durable.

        ``stage_metrics_sink``: pass an explicit sink (e.g. a fake, in tests)
        to skip lazy env-based resolution entirely. Left as ``None`` (the
        module-level ``session_store`` singleton's default), the real sink is
        resolved on first use -- not here at construction time -- to preserve
        the same load_dotenv()-ordering guarantee ``PipelineHolder.get()``
        documents: env vars are not readable yet at import time.
        """
        from rag_pipeline_updated.conversation import (
            MAX_MEMORY_MAX_TURNS,
            MAX_MEMORY_TOTAL_CHARS,
        )

        self.max_turns = MAX_MEMORY_MAX_TURNS if max_turns is None else max_turns
        self.max_total_chars = (
            MAX_MEMORY_TOTAL_CHARS if max_total_chars is None else max_total_chars
        )
        if not isinstance(self.max_turns, int) or isinstance(self.max_turns, bool):
            raise ValueError("max_turns must be an integer")
        if not 1 <= self.max_turns <= MAX_MEMORY_MAX_TURNS:
            raise ValueError(
                f"max_turns must be an integer between 1 and {MAX_MEMORY_MAX_TURNS}"
            )
        if not isinstance(self.max_total_chars, int) or isinstance(self.max_total_chars, bool):
            raise ValueError("max_total_chars must be an integer")
        if not 1 <= self.max_total_chars <= MAX_MEMORY_TOTAL_CHARS:
            raise ValueError(
                f"max_total_chars must be an integer between 1 and {MAX_MEMORY_TOTAL_CHARS}"
            )
        self._stage_metrics_sink = stage_metrics_sink
        self._stage_metrics_lock = threading.Lock()

    def _get_stage_metrics_sink(self) -> StageMetricsSink:
        """Double-checked-locking lazy resolution, mirroring
        ``PipelineHolder.get()``'s own pattern (pipeline_service.py) for the
        same reason: reading ``RAG_PERSIST_STAGE_METRICS_ENABLED`` at
        ``SessionStore()`` construction time (module import, since
        ``session_store`` below is a module-level singleton) would run
        before ``backend.main``'s ``load_dotenv()``.

        Review #031 finding 1: a failed ``PostgresStageMetricsSink``
        construction (flag on, migration not yet applied) must NEVER escape
        into ``record_result``/``record_failure`` -- by the time this is
        called the turn has already committed, so an uncaught exception here
        would turn a missing observability column into a durably-committed
        turn reported to the caller as a hard failure, on every single
        request forever (construction is retried every time it fails, since
        a failed attempt never gets memoized). Resolution failure is now
        caught, logged once per occurrence, and memoized as a
        ``NullStageMetricsSink`` so the turn always returns normally and the
        retry storm stops after the first failure.
        """
        sink = self._stage_metrics_sink
        if sink is not None:
            return sink
        with self._stage_metrics_lock:
            if self._stage_metrics_sink is None:
                try:
                    from .env_config import app_config_from_env

                    enabled = app_config_from_env().persist_stage_metrics
                except Exception:
                    # Review #032 finding 1: app_config_from_env() itself can
                    # raise (e.g. a malformed RAG_BM25_K=abc -> ValueError from
                    # _env_int) -- that must land here, not escape uncaught,
                    # for the exact same reason a failed sink construction
                    # must not (see this method's own docstring).
                    logger.exception(
                        "failed to resolve AppConfig while checking "
                        "RAG_PERSIST_STAGE_METRICS_ENABLED -- falling back to a "
                        "no-op stage-metrics sink so turn persistence is unaffected; "
                        "this will not retry"
                    )
                    enabled = False

                if enabled:
                    try:
                        self._stage_metrics_sink = PostgresStageMetricsSink(_get_pool)
                    except Exception:
                        logger.exception(
                            "RAG_PERSIST_STAGE_METRICS_ENABLED=true but the stage-metrics "
                            "sink failed to initialize (likely: T44's live migration has "
                            "not been applied yet) -- falling back to a no-op sink so "
                            "turn persistence is unaffected; this will not retry"
                        )
                        self._stage_metrics_sink = NullStageMetricsSink()
                else:
                    self._stage_metrics_sink = NullStageMetricsSink()
            return self._stage_metrics_sink

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    def get_memory(self, session_id: str, *, owner_id: str | None = None) -> dict:
        """Return this session's conversation memory state.

        Constructs real TurnCapsule/CitationAnchor instances (not dicts)
        from the persisted successful turns (bounded by the pipeline's
        MAX_MEMORY constants).  Returns an empty state for new/unknown
        sessions.  Sets next_turn_number above the highest persisted
        successful or failed logical turn.
        """
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id must be a non-empty string")

        pool = _get_pool()
        conn = _get_conn(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                _assert_session_owner(cur, session_id, owner_id)
                cur.execute(
                    """
                    SELECT turn_id, submitted_query, resolved_query, as_of,
                           topic, entities, query_intent, dimensions,
                           answer_outline, follow_up_hooks,
                           source_refs_conversation_reference_only
                    FROM news_turns
                    WHERE session_id = %s AND ok = true
                    ORDER BY sequence ASC
                    """,
                    (session_id,),
                )
                rows = cur.fetchall()

                # Always query max sequence (even when rows is empty).
                # Alias: max_sequence (not "max") so we read that exact key.
                cur.execute(
                    "SELECT COALESCE(MAX(sequence), 0) AS max_sequence "
                    "FROM news_turns WHERE session_id = %s",
                    (session_id,),
                )
                mx = cur.fetchone()
                max_seq = int(mx["max_sequence"]) if mx else 0

            from rag_pipeline_updated.conversation import (
                ConversationMemory,
                MAX_MEMORY_MAX_TURNS,
                MAX_MEMORY_TOTAL_CHARS,
                SESSION_MEMORY_KEY,
            )

            state: dict = {}
            turns = tuple(_reconstruct_capsule(r) for r in rows)
            memory = ConversationMemory(
                turns=turns,
                next_turn_number=max_seq + 1,
                max_turns=self.max_turns,
                max_total_chars=self.max_total_chars,
            )
            state[SESSION_MEMORY_KEY] = memory
            return state
        finally:
            _release(pool, conn)

    def record_result(
        self, session_id: str, *, cleaned_answer: str, citations: list[dict] | None = None,
        elapsed_ms: float | None = None, submitted_query: str = "",
        resolved_query: str = "", owner_id: str | None = None, **kwargs,
    ) -> str:
        """Persist one successful conversation turn atomically in a single transaction.

        Allocates a positive T<number> turn_id, inserts the logical turn row
        (with submitted_query, resolved_query, full metadata, answer_markdown)
        plus the outcome record and citations — all in one commit.

        Accepts ``cleaned_answer`` and ``citations`` explicitly so the persisted
        answer and citation IDs match exactly what was displayed to the user
        (Review 003 / Finding 10).  When the caller provides
        ``submitted_query`` / ``resolved_query`` (e.g. for direct guardrail
        responses where no pipeline result is available), those values are used
        directly; otherwise they are extracted from a ``TimedRunResult``.
        """
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id must be a non-empty string")
        owner_id = owner_id or _session_owner.get()
        if owner_id is None:
            raise SessionOwnershipError("authenticated owner is required")

        from rag_pipeline_updated.app_support import TimedRunResult

        # Extract result metadata from kwargs (router still passes result for
        # metadata extraction; cleaned_answer is always explicit).
        result = kwargs.get("result")

        pool = _get_pool()
        conn = _get_conn(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    "INSERT INTO news_sessions (session_id, owner_id) VALUES (%s, %s) "
                    "ON CONFLICT (session_id) DO NOTHING",
                    (session_id, str(owner_id)),
                )
                _assert_session_owner(cur, session_id, owner_id, for_update=True)
                cur.execute("UPDATE news_sessions SET updated_at = now() WHERE session_id = %s", (session_id,))
                # Lock for serialization.
                cur.execute(
                    "SELECT session_id FROM news_sessions WHERE session_id = %s FOR UPDATE",
                    (session_id,),
                )
                if not cur.fetchone():
                    _safe_rollback(conn)
                    raise RuntimeError(f"session {session_id} disappeared after insert")

                # Allocate a positive logical turn number (starts at 1).
                seq = _next_sequence(conn, session_id)
                turn_id = f"T{seq}"

                # Extract submitted query (raw user input).
                # Prefer explicit params (for direct/general/refusal responses),
                # fall back to TimedRunResult attributes.
                if not submitted_query:
                    submitted_query = (
                        getattr(result, "submitted_query", "") or
                        getattr(result, "query", "")
                    ) if result else ""

                # Extract resolved query (pipeline-rewritten).
                resolved_query = resolved_query or (
                    getattr(result, "resolved_query", None) if result else None
                ) or submitted_query

                # Persist the same bounded capsule projection used by the live
                # pipeline, so restart hydration retains its structured context.
                as_of = ""
                topic = ""
                entities = []
                query_intent = []
                dimensions = []
                answer_outline = []
                follow_up_hooks = []
                source_refs: list[dict] = []
                capsule = None
                if result and result.plan and result.evidence and result.answer:
                    from rag_pipeline_updated.memory_capsule import derive_capsule

                    try:
                        capsule = derive_capsule(
                            turn_id=turn_id,
                            submitted_query=submitted_query,
                            resolved_query=resolved_query,
                            plan=result.plan,
                            evidence=result.evidence,
                            answer=result.answer,
                        )
                    except Exception:  # noqa: BLE001 - answer persistence must still succeed
                        logger.exception("could not derive news capsule for session %s turn %s", session_id, turn_id)

                if capsule is not None:
                    as_of = capsule.as_of
                    topic = capsule.topic
                    entities = list(capsule.entities)
                    query_intent = list(capsule.query_intent)
                    dimensions = list(capsule.dimensions)
                    answer_outline = list(capsule.answer_outline)
                    follow_up_hooks = list(capsule.follow_up_hooks)
                    source_refs = list(capsule.untrusted_context()[
                        "source_refs_conversation_reference_only"
                    ])

                # Determine elapsed_ms.
                if result and elapsed_ms is None:
                    if hasattr(result, "elapsed_ms"):
                        elapsed_ms = result.elapsed_ms
                    elif hasattr(result, "elapsed"):
                        elapsed_ms = result.elapsed
                    elif getattr(result, "timings", None) is not None:
                        total_s = getattr(result.timings, "total_s", None)
                        if total_s is not None:
                            elapsed_ms = round(float(total_s) * 1000, 1)

                # Review 003 / Finding 9: source_refs stored as JSONB.
                source_refs_jsonb = psycopg2.extras.Json(source_refs)

                # Insert the turn (single transaction, all params match columns).
                cur.execute(
                    """
                    INSERT INTO news_turns
                        (turn_id, session_id, sequence, submitted_query, resolved_query,
                         as_of, topic, entities, query_intent, dimensions,
                         answer_outline, follow_up_hooks,
                         source_refs_conversation_reference_only,
                         answer_markdown, ok, failed_stage, error_text, error_id, elapsed_ms)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        turn_id, session_id, seq,
                        submitted_query, resolved_query,
                        as_of, topic,
                        entities, query_intent, dimensions,
                        answer_outline, follow_up_hooks,
                        source_refs_jsonb,
                        cleaned_answer or None,
                        True,  # ok = success
                        None,
                        None,
                        None,  # error_id
                        elapsed_ms,
                    ),
                )

                # Also persist into the separate outcomes table for audit.
                cur.execute(
                    """
                    INSERT INTO news_turn_outcomes
                        (session_id, turn_id, success, answer, error, error_id,
                         elapsed_ms, failed_stage)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        session_id, turn_id, True,
                        cleaned_answer or None,
                        None,
                        None,
                        elapsed_ms,
                        None,
                    ),
                )

                # Persist per-turn citations in the same transaction, using the
                # exact citation_id from the displayed response.
                if citations:
                    for c in citations:
                        cur.execute(
                            """
                            INSERT INTO news_citations
                                (session_id, turn_id, citation_id, url, title, snippet)
                            VALUES (%s, %s, %s, %s, %s, %s)
                            """,
                            (
                                session_id, turn_id,
                                c.get("id", ""),  # exact C1, C2 ID from router
                                c.get("url", ""),
                                c.get("title", ""),
                                c.get("snippet", ""),
                            ),
                        )

                conn.commit()
        except Exception:
            _safe_rollback(conn)
            logger.exception("error persisting result for news session %s", session_id)
            raise
        finally:
            _release(pool, conn)

        # T44 (code half): strictly after the turn's own commit/connection
        # release -- losing a metrics row must never affect (or roll back)
        # the user's turn (architect ruling, 2026-08-07). Sink resolution
        # catches and memoizes its own construction failures (review #031
        # finding 1), and PostgresStageMetricsSink.record() catches and
        # swallows its own per-call failures; NullStageMetricsSink.record()
        # (the RAG_PERSIST_STAGE_METRICS_ENABLED=false default) is a genuine
        # no-op, so this is zero behavior change when disabled.
        # build_stage_metrics_payload() itself is unguarded but pure/safe:
        # result.evidence is a real EvidencePack here (checked above) whose
        # .metrics always has a default and whose to_dict() cannot fail.
        if result is not None and getattr(result, "evidence", None) is not None:
            payload = build_stage_metrics_payload(result.evidence.metrics)
            self._get_stage_metrics_sink().record(
                session_id=session_id, turn_id=turn_id, payload=payload
            )
        return turn_id

    def record_failure(
        self, session_id: str, result=None, *, submitted_query="", elapsed_ms=None, owner_id: str | None = None,
    ) -> str:
        """Persist a failed news request turn atomically in a single transaction.

        Allocates a positive T<number> turn_id, inserts the logical turn row
        (with submitted_query, resolved_query, failure state) plus the outcome
        record — all in one commit.  No citations are written on failure.

        Works for both pipeline failures and pipeline-init failures.
        When result is a TimedRunResult, submitted_query and elapsed_ms are
        extracted automatically; they can also be passed explicitly.
        Generates a UUID error_id for audit correlation.
        """
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id must be a non-empty string")
        owner_id = owner_id or _session_owner.get()
        if owner_id is None:
            raise SessionOwnershipError("authenticated owner is required")

        from rag_pipeline_updated.app_support import TimedRunResult

        pool = _get_pool()
        conn = _get_conn(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    "INSERT INTO news_sessions (session_id, owner_id) VALUES (%s, %s) "
                    "ON CONFLICT (session_id) DO NOTHING",
                    (session_id, str(owner_id)),
                )
                _assert_session_owner(cur, session_id, owner_id, for_update=True)
                cur.execute("UPDATE news_sessions SET updated_at = now() WHERE session_id = %s", (session_id,))
                # Lock for serialization.
                cur.execute(
                    "SELECT session_id FROM news_sessions WHERE session_id = %s FOR UPDATE",
                    (session_id,),
                )
                if not cur.fetchone():
                    _safe_rollback(conn)
                    raise RuntimeError(f"session {session_id} disappeared after insert")

                # Allocate a positive logical turn number (starts at 1).
                seq = _next_sequence(conn, session_id)
                turn_id = f"T{seq}"

                # Generate error_id for audit correlation.
                error_id = uuid.uuid4().hex[:12]

                # Extract submitted query (raw user input).
                if result is not None and isinstance(result, TimedRunResult):
                    extracted_submitted = (
                        getattr(result, "submitted_query", "") or ""
                    )
                    if not extracted_submitted:
                        extracted_submitted = getattr(result, "query", "") or ""
                    resolved_query = getattr(result, "resolved_query", None) or extracted_submitted
                    elapsed_ms = (
                        getattr(result, "elapsed_ms", None)
                        or getattr(result, "elapsed", None)
                        or elapsed_ms
                    )
                    failed_stage = getattr(result, "failed_stage", None)
                    error_text = getattr(result, "error", None)
                else:
                    extracted_submitted = submitted_query or ""
                    resolved_query = extracted_submitted or ""
                    failed_stage = None
                    error_text = None

                # Review 003 / Finding 7: sequence is now correctly included.
                cur.execute(
                    """
                    INSERT INTO news_turns
                        (turn_id, session_id, sequence, submitted_query, resolved_query,
                         answer_markdown, ok, failed_stage, error_text, error_id, elapsed_ms)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        turn_id, session_id, seq,
                        extracted_submitted, resolved_query,
                        None,  # answer_markdown
                        False,  # ok = failure
                        failed_stage,
                        error_text,
                        error_id,  # generated error_id
                        elapsed_ms,
                    ),
                )

                # Also persist into the separate outcomes table for audit.
                cur.execute(
                    """
                    INSERT INTO news_turn_outcomes
                        (session_id, turn_id, success, error, error_id, failed_stage, elapsed_ms)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        session_id, turn_id, False,
                        error_text,
                        error_id,
                        failed_stage,
                        elapsed_ms,
                    ),
                )

                conn.commit()
        except Exception:
            _safe_rollback(conn)
            logger.exception("error persisting failure for news session %s", session_id)
            raise
        finally:
            _release(pool, conn)

        # T44 (code half): same non-propagating, post-commit placement as
        # record_result -- a reasoning-stage failure can still have real
        # retrieval metrics worth capturing (evidence exists, only answer is
        # None), so this is not restricted to the success path.
        if result is not None and getattr(result, "evidence", None) is not None:
            payload = build_stage_metrics_payload(result.evidence.metrics)
            self._get_stage_metrics_sink().record(
                session_id=session_id, turn_id=turn_id, payload=payload
            )
        return turn_id

    def get_turns(self, session_id: str, *, owner_id: str | None = None) -> tuple[dict, ...]:
        """Return all turns (successful + failed) with full metadata.

        Returns turn dicts with enough fields for the API response schema
        (ConversationTurnOut-compatible) plus ok/failure state for frontend
        hydration.
        """
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id must be a non-empty string")

        pool = _get_pool()
        conn = _get_conn(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                _assert_session_owner(cur, session_id, owner_id)
                cur.execute(
                    """
                    SELECT turn_id, submitted_query, resolved_query, as_of,
                           topic, entities, query_intent, dimensions,
                           answer_outline, follow_up_hooks,
                           source_refs_conversation_reference_only,
                           answer_markdown, ok, failed_stage, error_text, error_id,
                           created_at
                    FROM news_turns
                    WHERE session_id = %s
                    ORDER BY sequence ASC
                    """,
                    (session_id,),
                )
                rows = cur.fetchall()
                return tuple(_row_to_turn_out(r) for r in rows)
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
                           LEFT((array_agg(t.submitted_query ORDER BY t.sequence ASC))[1], 120) AS title,
                           LEFT((array_agg(t.submitted_query ORDER BY t.sequence DESC))[1], 200) AS last_question
                    FROM news_sessions s
                    JOIN news_turns t ON t.session_id = s.session_id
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

    def get_citations(self, session_id: str, turn_id: str, *, owner_id: str | None = None) -> list[dict] | None:
        """Return persisted citations for a turn, or None if not found."""
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id must be a non-empty string")

        pool = _get_pool()
        conn = _get_conn(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                _assert_session_owner(cur, session_id, owner_id)
                cur.execute(
                    """
                    SELECT citation_id, url, title, snippet
                    FROM news_citations
                    WHERE session_id = %s AND turn_id = %s
                    ORDER BY id
                    """,
                    (session_id, turn_id),
                )
                rows = cur.fetchall()
                if not rows:
                    return None
                return [
                    {"id": r["citation_id"], "url": r["url"], "title": r["title"],
                     "snippet": r["snippet"]}
                    for r in rows
                ]
        finally:
            _release(pool, conn)

    def turn_exists(self, session_id: str, turn_id: str, *, owner_id: str | None = None) -> bool:
        """Return whether a logical turn exists, even when it has no citations."""
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id must be a non-empty string")
        if not isinstance(turn_id, str) or not turn_id.strip():
            raise ValueError("turn_id must be a non-empty string")

        pool = _get_pool()
        conn = _get_conn(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                _assert_session_owner(cur, session_id, owner_id)
                cur.execute(
                    "SELECT 1 FROM news_turns WHERE session_id = %s AND turn_id = %s LIMIT 1",
                    (session_id, turn_id),
                )
                return cur.fetchone() is not None
        finally:
            _release(pool, conn)

    def exists(self, session_id: str) -> bool:
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id must be a non-empty string")

        pool = _get_pool()
        conn = _get_conn(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    "SELECT 1 FROM news_sessions WHERE session_id = %s LIMIT 1",
                    (session_id,),
                )
                return cur.fetchone() is not None
        finally:
            _release(pool, conn)

    def clear(self, session_id: str, *, owner_id: str | None = None) -> bool:
        """Drop a session entirely (cascade deletes turns, citations, outcomes)."""
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id must be a non-empty string")

        owner_id = owner_id or _session_owner.get()
        if owner_id is None:
            raise SessionOwnershipError("authenticated owner is required")
        pool = _get_pool()
        conn = _get_conn(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                _assert_session_owner(cur, session_id, owner_id)
                cur.execute(
                    "DELETE FROM news_sessions WHERE session_id = %s AND owner_id = %s RETURNING session_id",
                    (session_id, str(owner_id)),
                )
                deleted = cur.fetchone() is not None
                conn.commit()
                return deleted
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            _release(pool, conn)

    def delete_turn(self, session_id: str, turn_id: str, *, owner_id: str | None = None) -> bool:
        """Drop one logical turn (cascade deletes its citations, outcomes).

        Leaves the session row and every other turn untouched, unlike clear().
        """
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id must be a non-empty string")
        if not isinstance(turn_id, str) or not turn_id.strip():
            raise ValueError("turn_id must be a non-empty string")

        owner_id = owner_id or _session_owner.get()
        if owner_id is None:
            raise SessionOwnershipError("authenticated owner is required")
        pool = _get_pool()
        conn = _get_conn(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                _assert_session_owner(cur, session_id, owner_id)
                cur.execute(
                    "DELETE FROM news_turns WHERE session_id = %s AND turn_id = %s "
                    "AND EXISTS (SELECT 1 FROM news_sessions WHERE session_id = %s AND owner_id = %s) "
                    "RETURNING turn_id",
                    (session_id, turn_id, session_id, str(owner_id)),
                )
                deleted = cur.fetchone() is not None
                conn.commit()
                return deleted
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            _release(pool, conn)


def _row_to_turn_out(row: dict) -> dict:
    """Convert a DB row to a ConversationTurnOut-like dict for the API."""
    def _to_list(val):
        if val is None:
            return []
        if isinstance(val, (list, tuple)):
            return list(val)
        return [str(val)]

    # source_refs is JSONB — decode to list of dicts.
    raw_refs = row.get("source_refs_conversation_reference_only") or []
    if isinstance(raw_refs, str):
        try:
            raw_refs = json.loads(raw_refs)
        except (json.JSONDecodeError, TypeError):
            raw_refs = []

    return {
        "turn_id": row["turn_id"],
        "submitted_query": row["submitted_query"],
        "resolved_query": row["resolved_query"],
        "as_of": row.get("as_of") or "",
        "topic": row.get("topic") or "",
        "entities": _to_list(row.get("entities")),
        "query_intent": _to_list(row.get("query_intent")),
        "dimensions": _to_list(row.get("dimensions")),
        "answer_outline": _to_list(row.get("answer_outline")),
        "follow_up_hooks": _to_list(row.get("follow_up_hooks")),
        "source_refs_conversation_reference_only": raw_refs,
        "answer_markdown": row.get("answer_markdown"),
        "ok": row.get("ok"),
        "failed_stage": row.get("failed_stage"),
        "error_text": row.get("error_text"),
        "error_id": row.get("error_id"),
        "created_at": row["created_at"].isoformat() if row.get("created_at") else "",
    }


# One process-wide store, imported by the chat router.
session_store = SessionStore()
