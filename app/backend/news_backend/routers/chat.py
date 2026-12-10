"""POST /api/chat and the /api/sessions/* history endpoints.

Wired to the persistent Postgres-backed session store
(news_backend/services/session_store.py) which targets shaktidb_news.
Migrations in news_backend/migrations/news_history.sql.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from opentelemetry import trace as otel_trace

from auth.deps import require_module_access, require_user
from rag_pipeline_updated.app_support import TimedRunResult, run_rag_timed
from rag_pipeline_updated.contracts import INDIA_WEIGHT_GUIDANCE
from rag_pipeline_updated.guardrails import classify, sanitize_answer, DirectResult
from rag_pipeline_updated.reasoning import AnswerDraft
from rag_pipeline_updated.retrieval import EvidencePack

from ..schemas.chat import (
    ChatRequest,
    ChatResponse,
    CitationOut,
    ConversationTurnOut,
    IndiaRelevanceOut,
    SessionDeleteResponse,
    SessionHistoryResponse,
    TurnCitationsResponse,
    TurnDeleteResponse,
)
from ..services.pipeline_service import pipeline_holder
from ..services.session_store import owner_scope, session_store

logger = logging.getLogger("backend.chat")
# Every route here requires News module access, including history/citations
# and deletes. Endpoint identity dependencies reuse the same account lookup.
def _delete_factchecks(owner_id, session_id) -> None:
    """Best effort: a conversation's saved fact-check cards go with it, and a failure here never blocks the delete."""
    try:
        from chat_factchecks import store as _fc
        _fc.delete_session(int(owner_id), str(session_id))
    except Exception:  # noqa: BLE001
        pass


router = APIRouter(tags=["chat"], dependencies=[Depends(require_module_access("news-media"))])

# T43: root chat.turn span. get_tracer() is always safe -- with no
# TracerProvider registered (offline tests, or tracing disabled in
# production) it returns a no-op tracer whose start_as_current_span()/
# set_attribute() calls do nothing, so this is never a reason chat()'s
# behavior or response shape changes.
_tracer = otel_trace.get_tracer("news-backend")


def _india_relevance_out(result: TimedRunResult) -> IndiaRelevanceOut | None:
    plan = result.plan
    if plan is None:
        return None
    assessment = plan.india_assessment
    if assessment is not None:
        return IndiaRelevanceOut(level=assessment.level, weight_guidance=assessment.recommended_answer_weight)
    minimum, maximum = INDIA_WEIGHT_GUIDANCE[plan.india_relevance.level]
    return IndiaRelevanceOut(level=plan.india_relevance.level, weight_guidance=f"{minimum:g}-{maximum:g}%")


_INLINE_MARKER_RE = re.compile(r"\[C(\d+)\]")


def _linkify_citations(draft: AnswerDraft, evidence: EvidencePack) -> tuple[str, list[CitationOut]]:
    """Turn reasoning.py's already-validated ``draft.citations`` into inline
    markdown links over ``draft.answer_markdown``'s ``[C1]``-style markers,
    plus the structured ``CitationOut`` list the API returns.

    ``draft.citations`` comes from ``_best_effort_synthesis_draft``
    (rag_pipeline_updated/reasoning.py), which already validates: each marker
    is exactly ``C{index}`` in declared order, every doc_id exists in the
    retrieved evidence, all doc_ids in one citation share one source URL, the
    marker literally appears inline in the text, and the source URL is safe.
    Trust that validation completely here -- do not re-validate doc_id
    existence/source-consistency/etc.

    T33: keyed on ``hit.doc_id`` (grain-agnostic), not ``hit.chunk_id`` (chunk-
    grain-only, ``None`` at article grain). At chunk grain ``doc_id ==
    chunk_id`` (T32).
    """
    evidence_by_id = {chunk.hit.doc_id: chunk for chunk in evidence.chunks}

    marker_to_url: dict[str, str] = {}
    citations: list[CitationOut] = []
    for citation in draft.citations:
        cited = [evidence_by_id[doc_id] for doc_id in citation.doc_ids]
        hit = cited[0].hit
        snippet = hit.chunk_text.strip().replace("\n", " ")
        if len(snippet) > 240:
            snippet = snippet[:240].rstrip() + "..."
        marker_to_url[citation.marker] = hit.sourceurl
        citations.append(CitationOut(
            id=citation.marker,
            url=hit.sourceurl,
            title=hit.heading.strip() or hit.source_domain or "Source",
            snippet=snippet,
        ))

    def _replace(match: re.Match[str]) -> str:
        marker = f"C{match.group(1)}"
        url = marker_to_url.get(marker)
        if url is None:
            # No corresponding validated citation (failed validation, or the
            # model wrote a marker that was never declared) -- left as plain
            # authored text, never exposed as a rendered source link.
            return match.group(0)
        return f"[{marker}]({url})"

    linked = _INLINE_MARKER_RE.sub(_replace, draft.answer_markdown)
    return linked, citations


def _citation_payload(citation: CitationOut) -> dict:
    """Convert a response model into the mapping expected by the SQL store."""
    if hasattr(citation, "model_dump"):
        return citation.model_dump()
    return citation.dict()


def _degradations(result: TimedRunResult) -> list[str]:
    # result.evidence.degradations already folds in plan.planner_degradations
    # (HybridRetrievalPipeline.retrieve() -- this is what makes reasoning.py's
    # forced-limitation check see a planner-stage fallback and require the
    # synthesis stage to disclose it). Reading plan.planner_degradations again
    # here would double-report the same string in the API response, so this
    # dedupes while preserving first-seen order.
    degradations: list[str] = []
    seen: set[str] = set()

    def _add_all(values):
        for value in values:
            if value not in seen:
                seen.add(value)
                degradations.append(value)

    if result.evidence is not None:
        _add_all(result.evidence.degradations)
    if result.plan is not None:
        _add_all(result.plan.planner_degradations)
    if result.answer is not None:
        _add_all(result.answer.specialist_degradations)
    return degradations


def _turn_span_attributes(result: TimedRunResult | None) -> dict[str, object]:
    """Pure extraction of chat.turn root-span rag.* attributes (T43).

    Kept separate from chat()'s span-wrapping so it is unit-testable without
    a real FastAPI/pipeline/session_store dependency chain -- same convention
    as _degradations/_linkify_citations above. An empty dict is the correct,
    expected result for a guardrail-short-circuited turn (no TimedRunResult
    produced at all) or a result whose plan is None (a stage failure before
    the planner ever ran, e.g. query_resolution/india_relevance) -- a
    chat.turn span with fewer attributes there is not a bug.

    ``rag.plan_profile`` (T49, landing what T47's own comment anticipated):
    present only on a v3-planner turn -- ``TimedRunResult.plan_profile`` is
    ``None`` on every v2 turn (v2's query_type vocabulary/precedence isn't
    what ``determine_plan_profile`` resolves against) and on any turn that
    failed before the planner stage, so a v2 chat.turn span stays exactly
    as attribute-free on this point as before T49 landed.
    """
    if result is None:
        return {}
    attrs: dict[str, object] = {}
    if result.time_context is not None:
        try:
            attrs["rag.request_now_utc"] = result.time_context.now.isoformat()
        except Exception:
            pass
    plan = result.plan
    if plan is None:
        return attrs
    attrs.update({
        "rag.query_type": ",".join(plan.query_type),
        "rag.india_level": plan.india_relevance.level,
        "rag.branch_count": len(plan.analysis_branches),
        "rag.subquery_count": sum(len(branch.subqueries) for branch in plan.analysis_branches),
        "rag.is_follow_up": result.is_follow_up,
        "rag.degradation_count": len(_degradations(result)),
    })
    temporal_plan = getattr(plan, "temporal_intent", None)
    if temporal_plan is not None:
        try:
            intent = temporal_plan.query_intent
            attrs["rag.temporal_mode"] = intent.mode
            attrs["rag.temporal_window_start"] = intent.start_date.isoformat() if intent.start_date else ""
            attrs["rag.temporal_window_end"] = intent.end_date.isoformat() if intent.end_date else ""
            # T73: a date scope and an exact timestamp scope must be
            # distinguishable on the span, not just by reading the query.
            attrs["rag.temporal_precision"] = intent.precision
            attrs["rag.temporal_scope"] = intent.scope
            attrs["rag.temporal_window_start_at"] = intent.start_at.isoformat() if intent.start_at else ""
            attrs["rag.temporal_window_end_at"] = intent.end_at.isoformat() if intent.end_at else ""
        except Exception:
            pass
    if result.plan_profile is not None:
        attrs["rag.plan_profile"] = result.plan_profile
    if result.evidence is not None:
        attrs["rag.evidence_seed_count"] = len(result.evidence.seeds)
        attrs["rag.vector_search_enabled"] = result.evidence.metrics.vector_search_enabled
        outcome = result.evidence.recency_outcome
        if outcome is not None:
            state = outcome.to_dict()
            attrs.update({
                "rag.temporal_mode": state["temporal_mode"],
                "rag.temporal_window_start": state["window_start"] or "",
                "rag.temporal_window_end": state["window_end"] or "",
                "rag.recency_recent_candidates": state["recent_candidate_count"],
                "rag.recency_older_candidates": state["older_candidate_count"],
                "rag.recency_recent_selected": state["recent_selected_count"],
                "rag.recency_older_selected": state["older_selected_count"],
                "rag.recency_unknown_date_count": state["unknown_publication_date_count"],
                "rag.recency_fallback_reason": state["fallback_reason"],
                "rag.recency_latest_verified_publication": state["latest_verified_publication"] or "",
                "rag.recency_anomaly_count": state["anomaly_count"],
                "rag.recency_code": state["code"],
                # T73
                "rag.temporal_precision": state["window_precision"],
                "rag.temporal_scope": state["temporal_scope"],
                "rag.temporal_window_start_at": state["window_start_at"] or "",
                "rag.temporal_window_end_at": state["window_end_at"] or "",
                "rag.recency_scope_excluded": state["scope_excluded_count"],
            })
        metrics = result.evidence.metrics
        attrs["rag.temporal_strict_subqueries"] = metrics.temporal_strict_subqueries
        attrs["rag.temporal_scope_excluded_hits"] = metrics.temporal_scope_excluded_hits
    if result.answer is not None:
        attrs["rag.specialist_count"] = len(result.answer.specialist_memos)
        routing = result.answer.specialist_routing
        if routing:
            attrs["rag.specialist_routing_profile"] = routing.get("profile") or ""
            attrs["rag.specialist_routing_profile_source"] = routing.get("profile_source", "")
            attrs["rag.specialist_routing_mode"] = routing.get("mode", "")
            attrs["rag.specialist_routing_reason"] = routing.get("reason", "")
            lenses = routing.get("subquery_lenses", {})
            attrs["rag.specialist_routing_selected_lenses"] = repr(
                dict(sorted(lenses.items())) if isinstance(lenses, dict) else lenses
            )
            attrs["rag.specialist_routing_skipped_calls"] = int(
                routing.get("skipped_specialist_calls", 0) or 0
            )
    return attrs


def _stage_logger(session_id: str, request_id: str, started: float):
    """Real-time per-stage progress, so a slow/stuck request is diagnosable
    while it's still in flight instead of only after it finally resolves.
    ``run_rag_timed`` guarantees this is never allowed to raise into the
    pipeline even if logging itself misbehaves."""

    def on_stage(stage: str, event: str) -> None:
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        logger.info(
            "chat request session_id=%s request_id=%s stage=%s event=%s elapsed_ms=%s",
            session_id, request_id, stage, event, elapsed_ms,
        )

    return on_stage


@router.post("/api/chat", response_model=ChatResponse)
async def chat(request: ChatRequest, user: dict = Depends(require_user)) -> ChatResponse:
    with owner_scope(str(user["id"])):
        return await _chat_for_authenticated_user(request, user)


async def _chat_for_authenticated_user(request: ChatRequest, user: dict) -> ChatResponse:
    owner_id = str(user["id"])
    session_id = request.session_id or str(uuid.uuid4())
    request_id = str(uuid.uuid4())
    started = time.perf_counter()

    with _tracer.start_as_current_span("chat.turn") as turn_span:
        turn_span.set_attribute("app.session_id", session_id)
        turn_span.set_attribute("app.request_id", request_id)

        # ── Guardrail classification (before pipeline init) ──────────────
        intent = classify(request.query)
        if intent.kind == "general":
            logger.info(
                "chat request session_id=%s request_id=%s intent=general query=%r",
                session_id, request_id, request.query,
            )
            direct = DirectResult(
                submitted_query=request.query, resolved_query=request.query,
            )
            turn_id = await asyncio.to_thread(
                session_store.record_result,
                session_id, cleaned_answer=intent.response, result=direct,
                owner_id=owner_id,
            )
            turn_span.set_attribute("app.turn_id", turn_id)
            return ChatResponse(
                session_id=session_id,
                turn_id=turn_id,
                query=request.query,
                answer=intent.response,
                citations=[],
                india_relevance=None,
                retrieval_metrics={},
                degradations=["guardrail:direct_general"],
                timestamp=datetime.now(timezone.utc).isoformat(),
            )
        if intent.kind == "refusal":
            logger.info(
                "chat request session_id=%s request_id=%s intent=refusal reason=%s query=%r",
                session_id, request_id, intent.reason, request.query,
            )
            direct = DirectResult(
                submitted_query=request.query, resolved_query=request.query,
            )
            turn_id = await asyncio.to_thread(
                session_store.record_result,
                session_id, cleaned_answer=intent.response, result=direct,
                owner_id=owner_id,
            )
            turn_span.set_attribute("app.turn_id", turn_id)
            return ChatResponse(
                session_id=session_id,
                turn_id=turn_id,
                query=request.query,
                answer=intent.response,
                citations=[],
                india_relevance=None,
                retrieval_metrics={},
                degradations=["guardrail:direct_refusal"],
                timestamp=datetime.now(timezone.utc).isoformat(),
            )

        try:
            pipeline = pipeline_holder.get()
        except Exception as exc:  # noqa: BLE001
            logger.exception("failed to initialize the RAG pipeline")
            # Persist the failure for audit even when pipeline init fails.
            # Review 003 / Finding 11: use asyncio.to_thread, store request.query.
            try:
                elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
                await asyncio.to_thread(
                    session_store.record_failure, session_id, None, owner_id=owner_id,
                    submitted_query=request.query, elapsed_ms=elapsed_ms
                )
            except Exception:
                logger.exception("secondary failure while persisting pipeline init failure")
            raise HTTPException(
                status_code=500,
                detail={"error": "pipeline_initialization_failed", "detail": str(exc)},
            ) from exc

        model_name = None
        reasoner_config = getattr(getattr(pipeline, "reasoner", None), "config", None)
        if reasoner_config is not None:
            model_name = reasoner_config.model
        turn_span.set_attribute("llm.model_name", model_name or "unknown")
        turn_span.set_attribute("llm.server_runtime", "sglang")

        # Get bounded conversation memory from the durable store (only successful turns).
        state = await asyncio.to_thread(session_store.get_memory, session_id, owner_id=owner_id)
        from rag_pipeline_updated.conversation import SESSION_MEMORY_KEY
        memory = state[SESSION_MEMORY_KEY] if SESSION_MEMORY_KEY in state else None
        if memory is None:
            from rag_pipeline_updated.conversation import ConversationMemory
            from rag_pipeline_updated.conversation import MAX_MEMORY_MAX_TURNS, MAX_MEMORY_TOTAL_CHARS
            memory = ConversationMemory(
                turns=tuple(),
                max_turns=MAX_MEMORY_MAX_TURNS,
                max_total_chars=MAX_MEMORY_TOTAL_CHARS,
            )

        result: TimedRunResult = await asyncio.to_thread(
            run_rag_timed,
            pipeline,
            request.query,
            memory=memory,
            on_stage=_stage_logger(session_id, request_id, started),
            # T57: activates session-evidence reuse only when the pipeline
            # was built with it enabled (RAG_SESSION_EVIDENCE_REUSE_ENABLED);
            # passing session_id here is otherwise inert (see
            # app_support._retrieve_with_session_evidence_reuse).
            session_id=session_id,
        )
        for _key, _value in _turn_span_attributes(result).items():
            turn_span.set_attribute(_key, _value)

        latency_ms = round((time.perf_counter() - started) * 1000, 1)
        logger.info(
            "chat request session_id=%s request_id=%s query=%r ok=%s failed_stage=%s latency_ms=%s",
            session_id,
            request_id,
            request.query,
            result.ok,
            result.failed_stage,
            latency_ms,
        )

        if not result.ok or result.answer is None or result.evidence is None:
            # Persist the failure outcome atomically before returning.
            elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
            submitted_query = getattr(result, "submitted_query", "") or result.resolved_query or request.query
            turn_id = await asyncio.to_thread(
                session_store.record_failure, session_id, result, owner_id=owner_id,
                submitted_query=submitted_query, elapsed_ms=elapsed_ms
            )
            turn_span.set_attribute("app.turn_id", turn_id)
            raise HTTPException(
                status_code=502,
                detail={
                    "error": "rag_pipeline_failed",
                    "detail": f"pipeline failed at stage '{result.failed_stage}': {result.error}",
                    "turn_id": turn_id,
                },
            )

        # Review 003 / Finding 10: strip citations into displayed answer + structured
        # citations, then pass cleaned_answer back to the store so what the user sees
        # is exactly what gets persisted on restart.
        cleaned_answer, citations = _linkify_citations(
            result.answer.draft, result.evidence,
        )

        # ── Output sanitizer ─────────────────────────────────────────────
        # Sanitise the final answer for system-prompt / credential leakage.
        # If the answer is flagged, replace with a safe refusal and strip
        # citations (they'd be invalid for a refusal answer).
        guardrail_degraded = False
        sanitised_answer = sanitize_answer(cleaned_answer)
        if sanitised_answer != cleaned_answer:
            guardrail_degraded = True
            citations = []
            logger.warning(
                "chat request session_id=%s turn=%s answer blocked by output sanitizer",
                session_id, result.resolved_query,
            )

        citation_rows = [_citation_payload(citation) for citation in citations]

        # Persist the turn atomically (turn + outcome + citations all in one commit).
        # record_result accepts cleaned_answer and citations as explicit parameters.
        turn_id = await asyncio.to_thread(
            session_store.record_result, session_id,
            cleaned_answer=sanitised_answer, citations=citation_rows, result=result, owner_id=owner_id,
        )
        turn_span.set_attribute("app.turn_id", turn_id)

        return ChatResponse(
            session_id=session_id,
            turn_id=turn_id,
            query=result.resolved_query or request.query,
            answer=sanitised_answer,
            citations=citations,
            india_relevance=_india_relevance_out(result),
            retrieval_metrics=result.evidence.metrics.to_dict(),
            degradations=_degradations(result) + (
                ["guardrail:output_sanitizer"] if guardrail_degraded else []
            ),
            routing_diagnostics=dict(result.answer.specialist_routing),
            timestamp=datetime.now(timezone.utc).isoformat(),
        )


def _iso_utc(value) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    return str(value)


@router.get("/api/sessions")
async def list_sessions(limit: int = 50, user: dict = Depends(require_user)) -> dict:
    """List the caller's own conversations, newest first (owner-scoped)."""
    limit = max(1, min(200, limit))
    rows = await asyncio.to_thread(session_store.list_sessions, str(user["id"]), limit)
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


@router.get("/api/sessions/{session_id}/history", response_model=SessionHistoryResponse)
async def get_session_history(session_id: str, user: dict = Depends(require_user)) -> SessionHistoryResponse:
    # Review 003 / Finding 6: use store.get_turns (not history) and to_thread.
    owner_id = str(user["id"])
    turns = await asyncio.to_thread(session_store.get_turns, session_id, owner_id=owner_id)
    capsule_turns = []
    for t in turns:
        from ..schemas.chat import CapsuleSourceRefOut
        src_refs = []
        for sr in (t.get("source_refs_conversation_reference_only") or []):
            if isinstance(sr, dict):
                src_refs.append(CapsuleSourceRefOut(**sr))
            elif isinstance(sr, CapsuleSourceRefOut):
                src_refs.append(sr)
        capsule_turns.append({
            "turn_id": t["turn_id"],
            "submitted_query": t["submitted_query"],
            "resolved_query": t["resolved_query"],
            "as_of": t.get("as_of", ""),
            "topic": t.get("topic", ""),
            "entities": list(t.get("entities", []) or []),
            "query_intent": list(t.get("query_intent", []) or []),
            "dimensions": list(t.get("dimensions", []) or []),
            "answer_outline": list(t.get("answer_outline", []) or []),
            "follow_up_hooks": list(t.get("follow_up_hooks", []) or []),
            "source_refs_conversation_reference_only": src_refs,
            "answer_markdown": t.get("answer_markdown", "") or "",
            "ok": bool(t.get("ok", False)),
            "failed_stage": t.get("failed_stage"),
            "error_text": t.get("error_text", "") or "",
            "error_id": t.get("error_id", "") or "",
            "created_at": t.get("created_at", "") or "",
        })
    return SessionHistoryResponse(
        session_id=session_id,
        turn_count=len(capsule_turns),
        turns=[ConversationTurnOut(**ct) for ct in capsule_turns],
    )


@router.get(
    "/api/sessions/{session_id}/turns/{turn_id}/citations",
    response_model=TurnCitationsResponse,
)
async def get_turn_citations(session_id: str, turn_id: str, user: dict = Depends(require_user)) -> TurnCitationsResponse:
    """Return the source documents referenced by one previously generated answer."""
    # Review 003 / Finding 6: use store.get_citations (not get_citations on
    # a non-existent method) and to_thread.
    citations = await asyncio.to_thread(
        session_store.get_citations, session_id, turn_id, owner_id=str(user["id"])
    )
    if citations is None and not await asyncio.to_thread(
        session_store.turn_exists, session_id, turn_id, owner_id=str(user["id"])
    ):
        raise HTTPException(
            status_code=404,
            detail={
                "error": "citations_not_found",
                "detail": f"no citations recorded for session_id={session_id!r} turn_id={turn_id!r}",
            },
        )
    return TurnCitationsResponse(
        session_id=session_id,
        turn_id=turn_id,
        citations=[CitationOut(**citation) for citation in (citations or [])],
    )


@router.delete("/api/sessions/{session_id}", response_model=SessionDeleteResponse)
async def delete_session(session_id: str, user: dict = Depends(require_user)) -> SessionDeleteResponse:
    cleared = await asyncio.to_thread(session_store.clear, session_id, owner_id=str(user["id"]))
    await asyncio.to_thread(_delete_factchecks, user["id"], session_id)   # saved fact-check cards of this conversation
    return SessionDeleteResponse(session_id=session_id, cleared=cleared)


@router.delete("/api/sessions/{session_id}/turns/{turn_id}", response_model=TurnDeleteResponse)
async def delete_turn(session_id: str, turn_id: str, user: dict = Depends(require_user)) -> TurnDeleteResponse:
    """Drop one Q&A turn from a session's history, leaving the rest intact."""
    deleted = await asyncio.to_thread(session_store.delete_turn, session_id, turn_id, owner_id=str(user["id"]))
    return TurnDeleteResponse(session_id=session_id, turn_id=turn_id, deleted=deleted)
