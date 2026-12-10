"""Dedicated authenticated FastAPI child for unified chat."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import Any
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse

from auth.deps import require_user
from .authorization import available_modes, current_entitlements
from .contracts import TurnRequest
from . import progress as _progress
from . import streaming as _streaming
from .persistence import get_repository
from chat_factchecks import store as _factchecks
from .service import UnifiedChatService
from .tracing import (
    bind_session, mark_error, set_io, set_metadata, set_session, set_span_attributes, span,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/unified-chat", tags=["unified-chat"])
_DISCONNECT_POLL_SECONDS = 1.0

_service: UnifiedChatService | None = None


def install_service(service: UnifiedChatService) -> None:
    """Install runtime stages during explicit application composition/tests."""
    global _service
    _service = service


def _get_service() -> UnifiedChatService:
    global _service
    if _service is None:
        _service = UnifiedChatService(repository=get_repository())
    return _service


def _owner_id(user: dict[str, Any]) -> str:
    try:
        return str(int(user["id"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=401, detail={"error": "invalid_user_identity"}) from exc


@router.get("/capabilities")
async def capabilities(user: dict = Depends(require_user)) -> dict[str, Any]:
    service = _get_service()
    # Disabled feature returns before module-entitlement DB reads or unified
    # persistence probes; require_user remains the shared authentication gate.
    if not service._config().enabled:
        return {"enabled": False, "hybrid_enabled": False, "modes": []}
    entitlements = await current_entitlements(user)
    return await service.capabilities(entitlements)


@router.post("/turns")
async def create_turn(
    request: TurnRequest,
    http_request: Request,
    user: dict = Depends(require_user),
) -> dict[str, Any]:
    initial_mode = request.mode.value if request.mode is not None else "default"
    if request.session_id:
        bind_session(request.session_id)
    with span("unified_chat.request", {"mode": initial_mode, "status": "started"}, kind="CHAIN") as request_span:
        set_io(request_span, input=request.message)
        set_session(request_span, session_id=request.session_id, user_id=user.get("id"))
        try:
            service = _get_service()
            if not service._config().enabled:
                raise HTTPException(status_code=404, detail={"error": "unified_chat_disabled"})
            ingress = getattr(http_request.state, "unified_ingress_monotonic", None)
            deadline_remaining = service._config().deadline_seconds - (
                service._monotonic() - ingress if ingress is not None else 0.0
            )
            if deadline_remaining <= 0:
                raise HTTPException(status_code=504, detail={"error": "unified_chat_deadline_exceeded"})
            with span("unified_chat.authorization"):
                entitlements = await current_entitlements(user, timeout_seconds=deadline_remaining)
            if request.stream:
                # Validation, auth, feature and deadline errors above stay real HTTP statuses; from here on
                # the turn's own outcome (including its errors) arrives as events, traced by the stream's own span.
                set_span_attributes(request_span, {"status": "streaming"})
                return StreamingResponse(
                    _stream_turn(service, user, request, entitlements, http_request, ingress),
                    media_type="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
                )
            tracker, task = _start_turn(service, user, request, entitlements, http_request, ingress, emit=None)
            try:
                # Poll for a client disconnect while the turn runs; a gone client
                # must not keep model/retrieval work (or the session claim) alive.
                while True:
                    done, _ = await asyncio.wait({task}, timeout=_DISCONNECT_POLL_SECONDS)
                    if done:
                        break
                    if await http_request.is_disconnected():
                        tracker.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                        raise HTTPException(status_code=499, detail={"error": "client_disconnected"})
            except BaseException:
                # Handler cancelled (server-side disconnect handling) or any error:
                # never leave the turn running unobserved.
                tracker.cancel()
                raise
            if task.cancelled():
                raise HTTPException(status_code=409, detail={"error": "turn_cancelled"})
            result = task.result()
            selected_mode = result.get("mode")
            if selected_mode not in {"news", "social", "hybrid"}:
                selected_mode = initial_mode
            response_status = result.get("status")
            if response_status not in {"complete", "partial", "failed", "clarification_required"}:
                response_status = "error"
            set_span_attributes(request_span, {
                "mode": selected_mode,
                "status": response_status,
            })
            _trace_result(request_span, result, user, selected_mode, response_status)
            return result
        except HTTPException as exc:
            set_span_attributes(request_span, {"status": f"http_{exc.status_code}"})
            detail = exc.detail.get("error") if isinstance(exc.detail, dict) else exc.detail
            mark_error(request_span, f"http_{exc.status_code}: {detail}")
            set_span_attributes(request_span, {"error.code": str(detail)})
            raise
        except Exception:
            set_span_attributes(request_span, {"status": "error"})
            raise


def _start_turn(service, user, request, entitlements, http_request, ingress, *, emit):
    """Register the turn and start it with an AnswerStream bound (streaming.py): the answer's time to first
    token is measured for every turn, and its text is forwarded to ``emit`` when the client streams."""
    tracker = _progress.registry.begin(_owner_id(user), str(request.request_id))
    token = _streaming.bind(_streaming.AnswerStream(started_at=ingress, emit=emit))
    try:
        # ensure_future copies the current context, so the task (and its model-call threads) keeps the stream.
        task = asyncio.ensure_future(service.turn(
            user,
            request,
            entitlements,
            ingress_time=ingress,
            ingress_as_of=getattr(http_request.state, "unified_ingress_as_of", None),
            tracker=tracker,
        ))
    finally:
        _streaming.reset(token)
    task.add_done_callback(lambda t: t.cancelled() or t.exception())
    tracker.task = task
    return tracker, task


def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(jsonable_encoder(data), ensure_ascii=False)}\n\n"


async def _stream_turn(service, user, request, entitlements, http_request, ingress):
    """Server-sent events for one turn: ``progress`` (stage changes), ``answer_start`` (ttft_ms, writer_ttft_ms),
    ``delta`` (answer text as the final writer produces it), ``answer_reset`` (the writer started over: drop
    what was shown), then exactly one ``final`` (the same body the JSON route returns) or ``error``
    ({status, error}). The streamed text is the raw draft; ``final`` carries the post-processed answer with
    citations, which replaces it. A gone client cancels the turn, as on the JSON route."""
    mode = request.mode.value if request.mode is not None else "default"
    with span("unified_chat.request", {"mode": mode, "status": "started", "stream": True}, kind="CHAIN") as request_span:
        set_io(request_span, input=request.message)
        set_session(request_span, session_id=request.session_id, user_id=user.get("id"))
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        tracker, task = _start_turn(service, user, request, entitlements, http_request, ingress,
                                    emit=lambda event: loop.call_soon_threadsafe(queue.put_nowait, event))
        last_stage = None
        try:
            while True:
                getter = asyncio.ensure_future(queue.get())
                done, _ = await asyncio.wait({task, getter}, timeout=_DISCONNECT_POLL_SECONDS,
                                             return_when=asyncio.FIRST_COMPLETED)
                if getter in done:
                    event = dict(getter.result())
                    yield _sse(event.pop("type"), event)
                    continue
                getter.cancel()
                if task in done:
                    while not queue.empty():
                        event = dict(queue.get_nowait())
                        yield _sse(event.pop("type"), event)
                    break
                snapshot = tracker.snapshot()
                if snapshot.get("stage") != last_stage:
                    last_stage = snapshot.get("stage")
                    yield _sse("progress", snapshot)
                else:
                    yield ": keep-alive\n\n"
                if await http_request.is_disconnected():
                    tracker.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    return
            if task.cancelled():
                yield _sse("error", {"status": 409, "error": "turn_cancelled"})
                return
            exc = task.exception()
            if isinstance(exc, HTTPException):
                detail = exc.detail if isinstance(exc.detail, dict) else {"error": str(exc.detail)}
                mark_error(request_span, f"http_{exc.status_code}: {detail.get('error')}")
                yield _sse("error", {"status": exc.status_code, **detail})
                return
            if exc is not None:
                logger.warning("Unified streamed turn failed (%s)", type(exc).__name__)
                set_span_attributes(request_span, {"status": "error"})
                yield _sse("error", {"status": 500, "error": "internal_error"})
                return
            result = task.result()
            selected = result.get("mode") if result.get("mode") in {"news", "social", "hybrid"} else mode
            status = result.get("status") if result.get("status") in {
                "complete", "partial", "failed", "clarification_required"} else "error"
            set_span_attributes(request_span, {"mode": selected, "status": status})
            _trace_result(request_span, result, user, selected, status)
            yield _sse("final", result)
        except BaseException:
            # Client gone (generator closed/cancelled) or any error: never leave the turn running unobserved.
            tracker.cancel()
            raise


def _trace_result(request_span, result: dict[str, Any], user: dict, mode: str, status: str) -> None:
    """Root-span output + metadata (content mode only; failure-isolated)."""
    try:
        set_io(request_span, output=result.get("answer_markdown", ""))
        set_session(request_span, session_id=result.get("session_id"), user_id=user.get("id"))
        resolved = result.get("resolved_question")
        set_metadata(request_span, {
            "mode": mode,
            "status": status,
            "request_id": result.get("request_id"),
            "turn_id": result.get("turn_id"),
            "citations": len(result.get("citations") or ()),
            "quality": result.get("quality"),
            "timings_ms": result.get("timings_ms"),
            "mode_selection": result.get("mode_selection"),
            "resolved_question": resolved.get("query") if isinstance(resolved, dict) else None,
        })
        if status in {"failed", "error"}:
            mark_error(request_span, f"turn status {status}")
    except Exception:
        pass


def _request_uuid(request_id: str) -> str:
    try:
        return str(uuid.UUID(request_id))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail={"error": "invalid_request_id"}) from exc


@router.post("/turns/{request_id}/cancel")
async def cancel_turn(request_id: str, user: dict = Depends(require_user)) -> dict[str, Any]:
    """Cancel this caller's running turn; 404 when none is running for them."""
    canonical = _request_uuid(request_id)
    tracker = _progress.registry.running(_owner_id(user), canonical)
    if tracker is None or not tracker.cancel():
        raise HTTPException(status_code=404, detail={"error": "turn_not_running"})
    return {"cancelled": True, "request_id": canonical}


@router.get("/turns/{request_id}/progress")
async def turn_progress(request_id: str, user: dict = Depends(require_user)) -> dict[str, Any]:
    """Stage of this caller's turn; 404 for unknown, expired or other-owner ids."""
    canonical = _request_uuid(request_id)
    tracker = _progress.registry.get(_owner_id(user), canonical)
    if tracker is None:
        raise HTTPException(status_code=404, detail={"error": "turn_not_found"})
    return tracker.snapshot()


@router.get("/sessions")
async def list_sessions(
    limit: int = Query(default=50, ge=1, le=100), user: dict = Depends(require_user)
) -> dict[str, Any]:
    service = _get_service()
    if not service._config().enabled:
        raise HTTPException(status_code=404, detail={"error": "unified_chat_disabled"})
    entitlements = await current_entitlements(user)
    if not entitlements.allowed_sources:
        raise HTTPException(status_code=403, detail={"error": "no_allowed_chat_mode"})
    config = await service.ensure_ready()
    modes = set(available_modes(entitlements, hybrid_enabled=config.hybrid_enabled))
    rows = await service.list_sessions(_owner_id(user), allowed_modes=modes, limit=limit)
    return {"sessions": rows}


@router.get("/sessions/{session_id}/history")
async def session_history(session_id: str, user: dict = Depends(require_user)) -> dict[str, Any]:
    try:
        canonical_id = str(uuid.UUID(session_id))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail={"error": "invalid_session_id"}) from exc
    service = _get_service()
    if not service._config().enabled:
        raise HTTPException(status_code=404, detail={"error": "unified_chat_disabled"})
    entitlements = await current_entitlements(user)
    if not entitlements.allowed_sources:
        raise HTTPException(status_code=403, detail={"error": "no_allowed_chat_mode"})
    config = await service.ensure_ready()
    modes = set(available_modes(entitlements, hybrid_enabled=config.hybrid_enabled))
    turns = await service.history(_owner_id(user), canonical_id, modes)
    return {"turns": turns}


# ---- fact-check cards saved under chat answers (Fake News & Propaganda module) -----------------------------------------
# One owner-scoped store for every chat mode: the card belongs to (person, conversation, answer). Needs the table from
# chat_factchecks/migrations/001_chat_factchecks.sql, created on first use; if the database is unavailable these answer 503
# and the chat simply shows no saved cards.

@router.put("/factchecks")
async def save_factcheck(body: dict[str, Any], user: dict = Depends(require_user)) -> dict[str, Any]:
    session_id = str(body.get("session_id") or "").strip()
    if not session_id or len(session_id) > 128:
        raise HTTPException(status_code=422, detail={"error": "invalid_session_id"})
    try:
        key = await asyncio.to_thread(
            _factchecks.save, int(_owner_id(user)), session_id, body.get("question"), body.get("text"), body.get("card")
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"error": "invalid_factcheck", "message": str(exc)}) from exc
    except _factchecks.FactCheckStorageUnavailable as exc:
        raise HTTPException(status_code=503, detail={"error": "factcheck_storage_unavailable"}) from exc
    return {"saved": True, "key": key}


@router.post("/factchecks/lookup")
async def lookup_factchecks(body: dict[str, Any], user: dict = Depends(require_user)) -> dict[str, Any]:
    session_id = str(body.get("session_id") or "").strip()
    items = body.get("items")
    if not session_id or len(session_id) > 128 or not isinstance(items, list):
        raise HTTPException(status_code=422, detail={"error": "invalid_request"})
    pairs = [(it.get("question"), it.get("text")) for it in items[: _factchecks.MAX_ITEMS_PER_LOOKUP] if isinstance(it, dict)]
    try:
        cards = await asyncio.to_thread(_factchecks.lookup, int(_owner_id(user)), session_id, pairs)
    except _factchecks.FactCheckStorageUnavailable as exc:
        raise HTTPException(status_code=503, detail={"error": "factcheck_storage_unavailable"}) from exc
    return {"results": cards}


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str, user: dict = Depends(require_user)) -> dict[str, Any]:
    try:
        canonical_id = str(uuid.UUID(session_id))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail={"error": "invalid_session_id"}) from exc
    service = _get_service()
    if not service._config().enabled:
        raise HTTPException(status_code=404, detail={"error": "unified_chat_disabled"})
    entitlements = await current_entitlements(user)
    if not entitlements.allowed_sources:
        raise HTTPException(status_code=403, detail={"error": "no_allowed_chat_mode"})
    await service.ensure_ready()
    deleted = await service.delete_session(_owner_id(user), canonical_id)
    if not deleted:
        raise HTTPException(status_code=404, detail={"error": "session_not_found"})
    await asyncio.to_thread(_factchecks.delete_session, int(_owner_id(user)), canonical_id)   # its saved fact-check cards go with it
    return {"deleted": True, "session_id": canonical_id}


@router.delete("/sessions/{session_id}/turns/{turn_id}")
async def delete_turn(session_id: str, turn_id: str, user: dict = Depends(require_user)) -> dict[str, Any]:
    try:
        canonical_session_id = str(uuid.UUID(session_id))
        canonical_turn_id = str(uuid.UUID(turn_id))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail={"error": "invalid_turn_or_session_id"}) from exc
    service = _get_service()
    if not service._config().enabled:
        raise HTTPException(status_code=404, detail={"error": "unified_chat_disabled"})
    entitlements = await current_entitlements(user)
    if not entitlements.allowed_sources:
        raise HTTPException(status_code=403, detail={"error": "no_allowed_chat_mode"})
    await service.ensure_ready()
    deleted = await service.delete_turn(_owner_id(user), canonical_session_id, canonical_turn_id)
    if not deleted:
        raise HTTPException(status_code=404, detail={"error": "turn_not_found"})
    return {"deleted": True, "session_id": canonical_session_id, "turn_id": canonical_turn_id}


app = FastAPI(title="Unified Chat API")
app.include_router(router)


class _CaptureIngressTime:
    """Pure ASGI middleware: stamp the ingress clock into ``request.state``.

    Not ``@app.middleware("http")``: BaseHTTPMiddleware wraps ``receive``, and
    behind it ``Request.is_disconnected()`` never reports a closed client, so
    ``create_turn`` could not cancel abandoned turns (verified live on 8400).
    """

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            import time

            state = scope.setdefault("state", {})
            state["unified_ingress_monotonic"] = time.monotonic()
            state["unified_ingress_as_of"] = datetime.now(timezone.utc)
        await self.inner(scope, receive, send)


app.add_middleware(_CaptureIngressTime)
