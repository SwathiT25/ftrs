"""HTTP layer over the agentic RAG pipeline.

Not production-hardened (no auth, no rate limiting) - this exists to let the
frontend call answer_query() over HTTP instead of importing Python directly.

Two things this layer now gets right that it didn't before:

* **Observability reaches the client.** The orchestrator computes the plan, the
  per-stage stats, and what the Verifier revised, and all of it used to be
  discarded here - so a bad answer could not be debugged from the outside. Summary
  fields are always returned; the full `run_stats` blob is returned when debug is
  requested.

* **Internal errors are not echoed verbatim.** A failure now returns a stable
  `error_id` and a generic message, with the detail logged server-side. The old
  behaviour rendered raw exception text (including SQL and internal paths) straight
  into the chat UI.

Run: uvicorn app.api:app --host 0.0.0.0 --port 8300
"""
import asyncio
import logging
import os
import time
import uuid

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.tracing import init_tracing
from app.agents.orchestrator import answer_query
from app.config import AGENTS, LLM, PG, ConfigError
from app.retrieval import vector_search
from app.session_store import ensure_schema, session_store

# Shared with the news app - one user store, one token format, one
# dependency. See auth/__init__.py.
from auth.deps import require_user, set_auth_ready
from auth.user_store import ensure_user_schema

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

# Allows `run_stats` in responses without a redeploy. Off by default: the blob
# includes the full plan and per-stage internals, which is debugging data, not
# something to ship to every client by default.
API_DEBUG = os.environ.get("API_DEBUG", "false").lower() == "true"

app = FastAPI(title="social-media-rag")


@app.exception_handler(ConfigError)
async def _handle_config_error(_request, exc: ConfigError) -> JSONResponse:
    """Unconfigured is not a crash -- say so, in JSON.

    The social pipeline needs its own Postgres (``PG_*``) and an embedding
    endpoint, neither of which the news, summarizer, S2 or feedback backends
    touch. When they are missing, ``/api/query`` used to raise through to
    Starlette's default handler and answer a plain-text ``Internal Server
    Error``, which told the chat box nothing it could show an analyst. 503 with
    the config key in the body is both accurate -- the route is temporarily
    unavailable, not broken -- and actionable.
    """
    logger.error("social pipeline is not configured: %s", exc)
    return JSONResponse(
        status_code=503,
        content={
            "error": "not_configured",
            "detail": f"The social media pipeline is not configured on this server: {exc}",
        },
    )


if hasattr(app, "on_event"):
    @app.on_event("startup")
    def _ensure_social_schema() -> None:
        """Make the external social conversation schema ready before serving HTTP."""
        # Fail-open, matching the auth schema below and every other backend in
        # this process. This used to raise, which meant an unset PG_HOST or an
        # unreachable social database aborted startup for the *whole* unified
        # app -- taking down login, news, the summarizer and feedback, none of
        # which use this database. The social session store is only needed by
        # /api/query, so a failure here degrades that one route instead.
        try:
            ensure_schema()
        except Exception:
            logger.error(
                "social conversation schema unavailable - /api/query will fail "
                "until PG_* in backend/.env points at a reachable database. "
                "Every other route is unaffected.",
                exc_info=True,
            )
        # Idempotent and a no-op after the first call. Applied here as well as
        # in the news lifespan so this app is self-sufficient when run
        # standalone (uvicorn app.api:app), not only under unified_api - the
        # readiness flag gates every guarded route, so without this a
        # standalone social process would answer 503 to everything.
        try:
            ensure_user_schema()
            set_auth_ready(True)
        except Exception:
            set_auth_ready(False)
            logger.error(
                "app_users schema unavailable - authenticated routes will return "
                "503. Check NEWS_PG_* connectivity, then re-run: "
                "python -m auth.seed_admin",
                exc_info=True,
            )
        # Enable social pipeline tracing to Phoenix (fail-open: never blocks startup)
        init_tracing()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # dev only - tighten before any real deployment
    allow_methods=["*"],
    allow_headers=["*"],
)

# Stage -> what to tell the user. Deliberately non-specific: the detail is in the
# server log, keyed by error_id.
_STAGE_MESSAGES = {
    # Covers what used to be four distinct stages (llm_unavailable/research/planning/
    # retrieval) - Scout's single call no longer lets the harness distinguish "the
    # model is down" from "couldn't build a search plan" from "search backend is
    # unavailable", since all three now happen inside the same one LLM turn. See
    # agents/scout.py and orchestrator.py's exception handling around it.
    "scout": "I couldn't process that question right now - either I couldn't interpret it well enough to search on, or the search backend is temporarily unavailable. Please try again, or try rephrasing.",
    # Covers what used to be synthesis + verification.
    "analysis": "I retrieved results but couldn't compose a verified answer from them. Please try again.",
}
_GENERIC_MESSAGE = "Something went wrong handling that request. Please try again."


class QueryRequest(BaseModel):
    query: str
    # Client-supplied conversation_history is gone (2026-07-31): history is now
    # server-owned, keyed by session_id, via app.session_store.SessionStore
    # (sliding window, last 3 turns) - same architecture as the news backend's
    # SessionStore, independent implementation. Omit to start a new session;
    # the server mints one and returns it in QueryResponse.session_id.
    session_id: str | None = None
    debug: bool = False


class QueryResponse(BaseModel):
    success: bool
    # Always set, even on failure - the caller needs it to continue the
    # session on the next request regardless of this turn's outcome.
    session_id: str
    answer: str | None = None
    citations: list[dict] = []
    elapsed_seconds: float
    # Which path Scout picked - "chitchat" | "listing" | "analysis". `needs_analysis`
    # (True iff route == "analysis") is kept alongside it for compatibility with
    # existing clients built against the previous 5-stage design's response shape.
    route: str | None = None
    needs_analysis: bool | None = None
    # What the Analyst's post-processing changed. Summary-level, always returned on
    # success: this is how a user or reviewer can tell a citation marker was dropped
    # (see agents/citation_check.py) - there is no separate revision pass any more,
    # so `revisions_made` is currently always empty; kept for shape compatibility.
    revisions_made: list[str] = []
    unsupported_claims_removed: list[str] = []
    # A curated 3-6 item subset of citations worth surfacing verbatim (empty on the
    # direct-answer path, which already shows everything as a listing). See
    # analyst.py's _enrich_notable_quotes - the quote text is the real evidence row,
    # never the model's own paraphrase.
    notable_quotes: list[dict] = []
    # "sufficient" | "thin" | "insufficient" - the Analyst's own honesty signal about
    # whether the evidence actually supports the answer it wrote. None on the
    # chitchat/listing routes, which don't reason over evidence at all.
    evidence_sufficiency: str | None = None
    # Daily post-count trend + growth_rate_pct for the query's topic. Always computed
    # once there's a real topic (None for a pure conversational message), independent
    # of route or of what Scout actually searched.
    volume_trend: dict | None = None
    # Full per-stage internals (plan, scope drops, tools called, cap effects).
    # Only populated when debug is requested.
    run_stats: dict | None = None
    # Failure fields. `error` is a user-safe message; `error_id` correlates to the
    # server log line holding the real exception.
    stage: str | None = None
    error: str | None = None
    error_id: str | None = None


class SessionHistoryMessage(BaseModel):
    turn_id: str
    role: str  # "user" | "assistant"
    content: str
    # Failure outcome metadata (Review 003 — per-turn failure state).
    ok: bool = True
    failed_stage: str | None = None
    error_text: str = ""
    error_id: str = ""
    created_at: str = ""


class SessionHistoryCitation(BaseModel):
    id: str
    url: str = ""
    title: str = ""
    snippet: str = ""
    platform: str = ""


class SessionHistoryResponse(BaseModel):
    session_id: str
    turn_count: int
    messages: list[SessionHistoryMessage] = []
    # Per-turn metadata: citations keyed by turn_id.
    citations: dict[str, list[dict]] = {}
    # Per-turn metadata: notable quotes keyed by turn_id.
    notable_quotes: dict[str, list[dict]] = {}


class SessionDeleteResponse(BaseModel):
    session_id: str
    cleared: bool


class TurnDeleteResponse(BaseModel):
    session_id: str
    turn_id: str
    deleted: bool


@app.get("/health")
def health():
    """Reports configuration readiness, not just liveness - a 200 from a process that
    can't reach its dependencies isn't useful.
    """
    return {
        "status": "ok",
        "postgres_configured": PG.is_configured(),
        "llm_configured": LLM.is_configured(),
        "fast_model_distinct": LLM.has_distinct_fast_model(),
    }


class ReloadIndexResponse(BaseModel):
    success: bool
    vector_counts: dict[str, int] = {}
    total_vectors: int = 0
    error: str | None = None


@app.post("/admin/reload-index", response_model=ReloadIndexResponse)
def reload_index():
    """Force-reload the FAISS index from disk.

    Intended to be called by CI/CD or a developer after building a new index
    (via `backend/app/ingestion/build_faiss_index.py`).  The endpoint is
    internal-only — the deployed nginx and proxy configs deliberately do NOT
    route /admin requests through the public-facing gateway, so only direct
    calls to the backend container reach it.

    Returns vector_counts (per-table), total_vectors, and success status.
    On any exception returns a safe failure payload (no internal stack traces).
    """
    try:
        vector_search.reload()
        counts = vector_search.platform_vector_counts()
        total = sum(counts.values())
        logger.info("FAISS index reloaded: %d vectors across %d tables",
                     total, len(counts))
        return ReloadIndexResponse(
            success=True,
            vector_counts=counts,
            total_vectors=total,
        )
    except Exception:
        logger.exception("FAISS index reload failed")
        return ReloadIndexResponse(
            success=False,
            vector_counts={},
            total_vectors=0,
            error="Index reload failed",
        )


@app.post("/api/query", response_model=QueryResponse, dependencies=[Depends(require_user)])
async def query(req: QueryRequest) -> QueryResponse:
    t0 = time.time()
    session_id = req.session_id or str(uuid.uuid4())
    # Bounded context from store (only successful turns); full history is
    # available via GET /api/social/sessions/{id}/history.
    history = await asyncio.to_thread(session_store.get_context, session_id)
    include_debug = req.debug or API_DEBUG

    turn_id: str | None = None

    try:
        # answer_query performs blocking model/database work; keep it off the
        # event loop now that this route is async for the Postgres store calls.
        result = await asyncio.to_thread(
            answer_query, req.query, conversation_history=history
        )
    except Exception:
        # Unexpected - the orchestrator catches its own stage failures, so reaching
        # here means something outside those boundaries broke.
        error_id = uuid.uuid4().hex[:12]
        logger.exception("unhandled error in answer_query [error_id=%s]", error_id)
        # Persist the failure outcome atomically via record_turn.
        turn_id = await asyncio.to_thread(
            session_store.record_turn,
            session_id, req.query, None, success=False,
            error=_GENERIC_MESSAGE, error_id=error_id,
            elapsed_seconds=time.time() - t0,
        )
        return QueryResponse(
            success=False, session_id=session_id, elapsed_seconds=time.time() - t0,
            error=_GENERIC_MESSAGE, error_id=error_id,
        )

    elapsed = time.time() - t0

    if result.get("success"):
        answer = result.get("answer")
        citations = result.get("citations", [])
        notable_quotes = result.get("notable_quotes", [])

        # Persist the successful turn ATOMICALLY — single record_turn call
        # with citations, quotes, run_stats, and volume_trend.
        # Persist every successful request, including an empty answer.  The
        # user query and outcome must remain auditable even when a pipeline
        # path returns no display text.
        turn_id = await asyncio.to_thread(
            session_store.record_turn,
            session_id, req.query, answer if answer is not None else "",
            citations=citations, quotes=notable_quotes,
            success=True, elapsed_seconds=elapsed,
            run_stats=result.get("run_stats") if include_debug else None,
            volume_trend=result.get("volume_trend"),
        )

        return QueryResponse(
            success=True,
            session_id=session_id,
            answer=answer,
            citations=citations,
            elapsed_seconds=elapsed,
            route=result.get("route"),
            needs_analysis=result.get("needs_analysis"),
            revisions_made=result.get("revisions_made", []),
            unsupported_claims_removed=result.get("unsupported_claims_removed", []),
            notable_quotes=notable_quotes,
            evidence_sufficiency=result.get("evidence_sufficiency"),
            volume_trend=result.get("volume_trend"),
            run_stats=result.get("run_stats") if include_debug else None,
        )

    stage = result.get("stage")
    error_id = uuid.uuid4().hex[:12]
    error_msg = _STAGE_MESSAGES.get(stage, _GENERIC_MESSAGE)
    # The real error text stays here, not in the response.
    logger.error("pipeline failure [error_id=%s] stage=%s detail=%s",
                 error_id, stage, result.get("error"))

    # Persist the failure outcome ATOMICALLY via record_turn (citations/quotes
    # are None for failures; the store method handles both paths).
    turn_id = await asyncio.to_thread(
        session_store.record_turn,
        session_id, req.query, None, success=False,
        error=error_msg, error_id=error_id, elapsed_seconds=elapsed,
        stage=stage,
    )

    return QueryResponse(
        success=False,
        session_id=session_id,
        elapsed_seconds=elapsed,
        stage=stage,
        error=error_msg,
        error_id=error_id,
        run_stats=result.get("run_stats") if include_debug else None,
    )


# /api/social/sessions/... , not /api/sessions/...: the news backend already
# owns /api/sessions/{id}/history and DELETE /api/sessions/{id} in the unified
# dispatcher (unified_api.py) for its own session store - same path shape,
# different backend, so this had to be a distinct prefix, not a collision.
@app.get("/api/social/sessions/{session_id}/history", response_model=SessionHistoryResponse, dependencies=[Depends(require_user)])
async def get_session_history(session_id: str) -> SessionHistoryResponse:
    """Return the full persisted history for a session.

    Each row in social_turns is ONE logical request turn.  We reconstruct
    user/assistant message pairs (assistant is present only on success).
    turn_count reflects distinct logical turns.
    """
    messages = await asyncio.to_thread(session_store.get_history, session_id)

    # Count distinct logical turns (each turn = 1-2 messages).
    turn_ids_seen: set[str] = set()
    for m in messages:
        turn_ids_seen.add(m["turn_id"])
    turn_count = len(turn_ids_seen)

    # Enrich with persisted citations keyed by turn_id.
    citations_dict: dict[str, list[dict]] = {}
    for tid in turn_ids_seen:
        c = await asyncio.to_thread(session_store.get_turn_citations, session_id, tid)
        if c:
            citations_dict[tid] = c

    # Enrich with persisted notable quotes keyed by turn_id.
    quotes_dict: dict[str, list[dict]] = {}
    for tid in turn_ids_seen:
        q = await asyncio.to_thread(session_store.get_turn_notable_quotes, session_id, tid)
        if q:
            quotes_dict[tid] = q

    return SessionHistoryResponse(
        session_id=session_id,
        turn_count=turn_count,
        messages=messages,
        citations=citations_dict,
        notable_quotes=quotes_dict,
    )


@app.delete("/api/social/sessions/{session_id}", response_model=SessionDeleteResponse, dependencies=[Depends(require_user)])
async def delete_session(session_id: str) -> SessionDeleteResponse:
    cleared = await asyncio.to_thread(session_store.clear, session_id)
    return SessionDeleteResponse(session_id=session_id, cleared=cleared)


@app.delete(
    "/api/social/sessions/{session_id}/turns/{turn_id}",
    response_model=TurnDeleteResponse,
    dependencies=[Depends(require_user)],
)
async def delete_turn(session_id: str, turn_id: str) -> TurnDeleteResponse:
    """Drop one Q&A turn from a session's history, leaving the rest intact."""
    deleted = await asyncio.to_thread(session_store.delete_turn, session_id, turn_id)
    return TurnDeleteResponse(session_id=session_id, turn_id=turn_id, deleted=deleted)
