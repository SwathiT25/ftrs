"""HTTP layer over the Social agentic RAG pipeline — the revamped
replacement for the legacy ``app/api.py``.

Owns exactly the paths ``unified_api.py`` already reserves for Social:
``/health``, ``POST /api/query``, ``/api/social/sessions/<rest>``, and
``POST /admin/reload-index``. No other route shape changes, so the frontend
(``src/data/chatEndpoints.js``) needed no changes for this port.

What changed from the legacy implementation:

* **CORS is env-driven** (``CORS_ALLOWED_ORIGINS``), not a hardcoded
  ``allow_origins=["*"]``.
* **Auth goes through the ported ``platform/auth.py`` port**, backed by
  ``platform/auth_adapter.PlatformTokenVerifier`` — same ``app_users``
  account store as before, reached through the port/adapter boundary Revamp
  designed rather than a direct dependency import.
* **Sessions are owner-scoped**: every session call passes the caller's
  ``user_id`` through to ``SessionStore``, which now enforces it.
* **``/admin/reload-index`` requires the admin role** and reports OpenSearch
  platform document counts — there is no local index file to reload against
  a remote index, so the endpoint's meaning shifted from "reload" to
  "status", but the path and admin-only intent are unchanged.

Run: uvicorn social_media_service.api:app --host 0.0.0.0 --port 8300
"""
import asyncio
from datetime import datetime, timezone
import logging
import os
import time
import uuid

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from social_media_service.modules.social.application.orchestrator import answer_query
from social_media_service.modules.social.application.config import LLM
from social_media_service.modules.social.infrastructure import opensearch
from social_media_service.modules.social.infrastructure.session_store import (
    SessionOwnershipError,
    ensure_schema,
    session_store,
)
from social_media_service.platform.auth import (
    AuthenticatedCaller,
    get_authenticated_caller,
    require_admin,
)
from social_media_service.platform.auth_adapter import PlatformTokenVerifier
from social_media_service.platform.config import PG, CORS, ConfigError
from social_media_service.platform.tracing import init_tracing

# Shared with the news app - one user store, one token format. See
# platform/auth_adapter.py for how Social reaches it through the auth port.
from auth.deps import enforce_module_access, set_auth_ready
from auth.user_store import ensure_user_schema

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

API_DEBUG = os.environ.get("API_DEBUG", "false").lower() == "true"

app = FastAPI(title="social-media-rag")
app.state.token_verifier = PlatformTokenVerifier()


async def require_social_module_access(
    caller: AuthenticatedCaller = Depends(get_authenticated_caller),
) -> AuthenticatedCaller:
    # Keep the auth adapter (including request.state caller injection) intact,
    # but always check current module policy before any corpus/session access.
    await enforce_module_access(
        caller.user_id, "admin" if caller.has_role("admin") else "user", "social-media"
    )
    return caller


@app.exception_handler(ConfigError)
async def _handle_config_error(_request, exc: ConfigError) -> JSONResponse:
    logger.error("social pipeline is not configured: %s", exc)
    return JSONResponse(
        status_code=503,
        content={
            "error": "not_configured",
            "detail": f"The social media pipeline is not configured on this server: {exc}",
        },
    )


@app.exception_handler(SessionOwnershipError)
async def _handle_session_ownership_error(_request, exc: SessionOwnershipError) -> JSONResponse:
    return JSONResponse(
        status_code=403,
        content={"error": "session_forbidden", "detail": "This session belongs to another account."},
    )


if hasattr(app, "on_event"):
    @app.on_event("startup")
    def _startup() -> None:
        # Fail-open, matching every other backend in this process: a social
        # DB outage degrades only /api/query and the session endpoints, not
        # the whole unified app.
        try:
            ensure_schema()
        except Exception:
            logger.error(
                "social conversation schema unavailable - /api/query will fail "
                "until PG_* in backend/.env points at a reachable database. "
                "Every other route is unaffected.",
                exc_info=True,
            )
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
        init_tracing()


if CORS.allowed_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(CORS.allowed_origins),
        allow_credentials=not CORS.is_wildcard(),
        allow_methods=["*"],
        allow_headers=["*"],
    )

_STAGE_MESSAGES = {
    "scout": "I couldn't process that question right now - either I couldn't interpret it well enough to search on, or the search backend is temporarily unavailable. Please try again, or try rephrasing.",
    "analysis": "I retrieved results but couldn't compose a verified answer from them. Please try again.",
}
_GENERIC_MESSAGE = "Something went wrong handling that request. Please try again."


class QueryRequest(BaseModel):
    query: str
    session_id: str | None = None
    debug: bool = False


class QueryResponse(BaseModel):
    success: bool
    session_id: str
    answer: str | None = None
    citations: list[dict] = []
    elapsed_seconds: float
    route: str | None = None
    needs_analysis: bool | None = None
    revisions_made: list[str] = []
    unsupported_claims_removed: list[str] = []
    notable_quotes: list[dict] = []
    evidence_sufficiency: str | None = None
    volume_trend: dict | None = None
    run_stats: dict | None = None
    stage: str | None = None
    error: str | None = None
    error_id: str | None = None


class SessionHistoryMessage(BaseModel):
    turn_id: str
    role: str
    content: str
    ok: bool = True
    failed_stage: str | None = None
    error_text: str = ""
    error_id: str = ""
    created_at: str = ""


class SessionHistoryResponse(BaseModel):
    session_id: str
    turn_count: int
    messages: list[SessionHistoryMessage] = []
    citations: dict[str, list[dict]] = {}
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
    """Reports configuration readiness, not just liveness."""
    return {
        "status": "ok",
        "postgres_configured": PG.is_configured(),
        "llm_configured": LLM.is_configured(),
        "fast_model_distinct": LLM.has_distinct_fast_model(),
        "opensearch_configured": opensearch.OPENSEARCH.is_configured(),
    }


class IndexStatusResponse(BaseModel):
    success: bool
    platform_counts: dict[str, int] = {}
    total_documents: int = 0
    error: str | None = None


@app.post("/admin/reload-index", response_model=IndexStatusResponse,
          dependencies=[Depends(require_admin)])
def reload_index():
    """Report Social's OpenSearch index document counts, per platform.

    The legacy version of this endpoint force-reloaded a local FAISS index
    file. OpenSearch has no local file to reload — every write already
    lands in the live index via the backfill worker or the ingestion
    pipeline — so this now reports index health instead. The path is kept
    for operational continuity, and it is admin-gated: the legacy version
    was reachable by anyone (known issue), relying only on nginx not
    routing /admin publicly.
    """
    try:
        counts = opensearch.platform_vector_counts()
        total = sum(counts.values())
        logger.info("OpenSearch index status: %d documents across %d platforms",
                     total, len(counts))
        return IndexStatusResponse(success=True, platform_counts=counts, total_documents=total)
    except Exception:
        logger.exception("OpenSearch index status check failed")
        return IndexStatusResponse(success=False, error="Index status check failed")


@app.post("/api/query", response_model=QueryResponse)
async def query(req: QueryRequest, caller: AuthenticatedCaller = Depends(require_social_module_access)) -> QueryResponse:
    t0 = time.time()
    session_id = req.session_id or str(uuid.uuid4())
    history = await asyncio.to_thread(session_store.get_context, session_id, owner_id=caller.user_id)
    include_debug = req.debug or API_DEBUG

    try:
        result = await asyncio.to_thread(
            answer_query, req.query, conversation_history=history
        )
    except Exception:
        error_id = uuid.uuid4().hex[:12]
        logger.exception("unhandled error in answer_query [error_id=%s]", error_id)
        await asyncio.to_thread(
            session_store.record_turn,
            session_id, req.query, None, owner_id=caller.user_id, success=False,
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

        await asyncio.to_thread(
            session_store.record_turn,
            session_id, req.query, answer if answer is not None else "",
            owner_id=caller.user_id,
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
    logger.error("pipeline failure [error_id=%s] stage=%s detail=%s",
                 error_id, stage, result.get("error"))

    await asyncio.to_thread(
        session_store.record_turn,
        session_id, req.query, None, owner_id=caller.user_id, success=False,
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


def _iso_utc(value) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    return str(value)


@app.get("/api/social/sessions")
async def list_sessions(limit: int = 50, caller: AuthenticatedCaller = Depends(require_social_module_access)) -> dict:
    """List the caller's own conversations, newest first (owner-scoped)."""
    limit = max(1, min(200, limit))
    rows = await asyncio.to_thread(session_store.list_sessions, caller.user_id, limit)
    return {"sessions": [
        {
            "session_id": r["session_id"],
            "title": r.get("title") or "",
            "turn_count": int(r.get("turn_count") or 0),
            "created_at": _iso_utc(r.get("created_at")),
            "updated_at": _iso_utc(r.get("updated_at")),
            "last_question": r.get("last_question") or "",
        }
        for r in rows
    ]}


@app.get("/api/social/sessions/{session_id}/history", response_model=SessionHistoryResponse)
async def get_session_history(
    session_id: str, caller: AuthenticatedCaller = Depends(require_social_module_access)
) -> SessionHistoryResponse:
    messages = await asyncio.to_thread(
        session_store.get_history, session_id, owner_id=caller.user_id
    )

    turn_ids_seen: set[str] = {m["turn_id"] for m in messages}
    turn_count = len(turn_ids_seen)

    citations_dict: dict[str, list[dict]] = {}
    for tid in turn_ids_seen:
        c = await asyncio.to_thread(
            session_store.get_turn_citations, session_id, tid, owner_id=caller.user_id
        )
        if c:
            citations_dict[tid] = c

    quotes_dict: dict[str, list[dict]] = {}
    for tid in turn_ids_seen:
        q = await asyncio.to_thread(
            session_store.get_turn_notable_quotes, session_id, tid, owner_id=caller.user_id
        )
        if q:
            quotes_dict[tid] = q

    return SessionHistoryResponse(
        session_id=session_id,
        turn_count=turn_count,
        messages=messages,
        citations=citations_dict,
        notable_quotes=quotes_dict,
    )


@app.delete("/api/social/sessions/{session_id}", response_model=SessionDeleteResponse)
async def delete_session(
    session_id: str, caller: AuthenticatedCaller = Depends(require_social_module_access)
) -> SessionDeleteResponse:
    cleared = await asyncio.to_thread(session_store.clear, session_id, owner_id=caller.user_id)
    try:   # saved fact-check cards of this conversation go with it (best effort)
        from chat_factchecks import store as _fc
        await asyncio.to_thread(_fc.delete_session, int(caller.user_id), session_id)
    except Exception:  # noqa: BLE001
        pass
    return SessionDeleteResponse(session_id=session_id, cleared=cleared)


@app.delete(
    "/api/social/sessions/{session_id}/turns/{turn_id}",
    response_model=TurnDeleteResponse,
)
async def delete_turn(
    session_id: str, turn_id: str, caller: AuthenticatedCaller = Depends(require_social_module_access)
) -> TurnDeleteResponse:
    deleted = await asyncio.to_thread(
        session_store.delete_turn, session_id, turn_id, owner_id=caller.user_id
    )
    return TurnDeleteResponse(session_id=session_id, turn_id=turn_id, deleted=deleted)
