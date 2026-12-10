"""FastAPI backend exposing the unified (both-flows) pipeline for UI integration.

    POST /api/v1/query   {"query": "...", "history": [...]}  -> {success, flow, summary, ...}
    POST /api/v1/query/stream  (same JSON body)               -> SSE: progress, token, token_reset, done
    GET  /api/v1/query/stream?query=...                       -> SSE (no history; kept for old clients)
    GET  /api/v1/health                            -> {"status": "ok"}

All routing + NL2SQL-template + change-detection work stays server-side; the
client only ever sees structured JSON. `flow` tells the UI whether the answer came
from the live engine (imagery available) or the analytics engine (tabular result).

Run:
    .venv/bin/python -m analytics_rag.api
    # or: uvicorn analytics_rag.api:app --host 0.0.0.0 --port 8100
"""
from __future__ import annotations

import contextvars
import json
import logging
import os
import queue
import threading
import time
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from geoint.modules.assistant.application.dispatcher import DispatcherError, UnifiedPipeline
from geoint.modules.assistant.application.pipeline import PipelineError
from geoint.platform.dates import dmy_in_text
logger = logging.getLogger(__name__)
logger.info("Assistant API ready")

router = APIRouter(tags=["assistant"])

app = FastAPI(title="Satellite Unified RAG API",
              description="Routes to live change detection (Flow 1) or analytics (Flow 2).",
              version="1.0.0")

_CORS = os.environ.get("API_CORS_ORIGINS", "")
app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in _CORS.split(",") if o.strip()],
                   allow_methods=["*"], allow_headers=["*"])

_pipeline: Optional[UnifiedPipeline] = None
_lock = threading.Lock()
_SENTINEL = object()


def _get_pipeline() -> UnifiedPipeline:
    global _pipeline
    with _lock:
        if _pipeline is None:
            from geoint.modules.assistant.infrastructure.tracing import init_phoenix_tracing
            init_phoenix_tracing()
            _pipeline = UnifiedPipeline()
        return _pipeline


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., max_length=20000)
    # For assistant turns: the `context` string the API returned with that
    # answer (location, dates, SQL used) so follow-ups resolve reliably.
    context: Optional[str] = Field(default=None, max_length=4000)


class QueryRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=4000,
                       description="Natural language question (either flow).")
    # Prior turns of this conversation, oldest first, so follow-ups ("and in
    # 2023?", "show that for Galwan") resolve. The agent uses the last 8.
    history: Optional[List[ChatTurn]] = Field(default=None, max_length=40)
    # "change_detection" (default) reproduces the original single-purpose
    # behavior exactly -- only live/analytics are ever offered. "hybrid" also
    # offers Flow 3 (general knowledge -- definitions, conversions, general
    # questions with no region+time and no stored-data lookup). See
    # dispatcher.py's UnifiedPipeline.run for what this actually changes.
    mode: Literal["change_detection", "hybrid"] = Field(
        "hybrid",
        description=(
            "'change_detection' (default): only live change-detection and "
            "stored-analytics questions are handled, same as before this field "
            "existed. 'hybrid': also answers general-knowledge questions "
            "(definitions, unit conversions, explanations) that name no region+time."
        ),
    )


class ImagePaths(BaseModel):
    """Local file paths from the change-detection service's own `files` field."""
    mask: Optional[str] = None
    overlay: Optional[str] = None
    heatmap: Optional[str] = None
    pgw: Optional[str] = None
    prj: Optional[str] = None


class ChangeDetectionDetails(BaseModel):
    """Flow 1's deterministic figures for the UI's stat card + imagery lookup.
    Built from `fact` (live_pipeline.py) rather than the raw CD
    service result, since `fact` is the only place carrying center_lat/
    center_lon/comparison_period/duration -- without them the frontend's
    boundsFromChangeDetection() can't resolve an AOI, so "View before/after
    imagery" silently never renders."""
    location_name: Optional[str] = None
    center_lat: Optional[float] = None
    center_lon: Optional[float] = None
    total_region_area_sq_km: Optional[float] = None
    pre_date: Optional[str] = None
    post_date: Optional[str] = None
    comparison_period: Optional[str] = None
    analysis_duration: Optional[str] = None
    area_changed_sq_km: Optional[float] = None
    area_changed_sq_m: Optional[float] = None
    change_percentage: Optional[float] = None
    # Read verbatim from the generated GeoJSON's metadata.image/metadata.cloud/
    # statistics blocks (see live_change_detection.py's
    # extract_geojson_stats) -- None on a run predating this feature, or one
    # with no GeoJSON output.
    image_total_pixels: Optional[int] = None
    changed_pixels: Optional[int] = None
    feature_count: Optional[int] = None
    significant_feature_count: Optional[int] = None
    valid_pixels: Optional[int] = None
    valid_area_sq_km: Optional[float] = None
    cloud_excluded_pixels: Optional[int] = None
    cloud_excluded_area_sq_km: Optional[float] = None
    cloud_before_pixels: Optional[int] = None
    cloud_before_area_sq_km: Optional[float] = None
    cloud_before_percentage: Optional[float] = None
    cloud_after_pixels: Optional[int] = None
    cloud_after_area_sq_km: Optional[float] = None
    cloud_after_percentage: Optional[float] = None
    cloud_scenario: Optional[str] = None
    cloud_data_quality: Optional[str] = None
    images: ImagePaths = Field(default_factory=ImagePaths)
    file_id: Optional[str] = None


class QueryResponse(BaseModel):
    success: bool
    flow: Optional[str] = None            # "live" | "analytics" | "general" | "greeting" (hybrid mode only, last two) | "unknown"
    summary: Optional[str] = None         # the answer shown to the user (LLM summary if used)
    summary_deterministic: Optional[str] = None  # analytics: code-formatted answer (fallback/verbatim)
    intent: Optional[Dict[str, Any]] = None
    rows: Optional[Any] = None            # analytics tabular rows (if any)
    sql: Optional[str] = None             # analytics: the SQL that ran (debug/trust)
    change_detection: Optional[ChangeDetectionDetails] = None  # live: CD facts + image paths
    notes: Optional[List[str]] = None     # disclosures: adjusted dates, inferred years, ...
    context: Optional[str] = None         # conversation memory; send back with the next turn
    error: Optional[str] = None


def _build_change_detection(result: Dict[str, Any]) -> Optional[ChangeDetectionDetails]:
    """Flow 1 (live) only. `fact` (not the raw CD service result under `result`)
    is the source of truth here -- it's the same deterministic object handed to
    the summarizer LLM, so the stat card/imagery lookup can never disagree with
    the prose answer."""
    fact = result.get("fact")
    cd_result = result.get("result")
    if fact is None or cd_result is None:
        return None
    output_files = cd_result.get("output_files") or {}
    return ChangeDetectionDetails(
        location_name=fact.get("location_name"),
        center_lat=fact.get("center_lat"),
        center_lon=fact.get("center_lon"),
        total_region_area_sq_km=fact.get("total_region_area_sqkm"),
        pre_date=fact.get("pre_date"),
        post_date=fact.get("post_date"),
        comparison_period=fact.get("comparison_period"),
        analysis_duration=fact.get("duration_human"),
        area_changed_sq_km=fact.get("area_changed_sqkm"),
        area_changed_sq_m=fact.get("area_changed_sqm"),
        change_percentage=fact.get("change_percentage"),
        image_total_pixels=fact.get("image_total_pixels"),
        changed_pixels=fact.get("changed_pixels"),
        feature_count=fact.get("feature_count"),
        significant_feature_count=fact.get("significant_feature_count"),
        valid_pixels=fact.get("valid_pixels"),
        valid_area_sq_km=fact.get("valid_area_sqkm"),
        cloud_excluded_pixels=fact.get("cloud_excluded_pixels"),
        cloud_excluded_area_sq_km=fact.get("cloud_excluded_area_sqkm"),
        cloud_before_pixels=fact.get("cloud_before_pixels"),
        cloud_before_area_sq_km=fact.get("cloud_before_area_sqkm"),
        cloud_before_percentage=fact.get("cloud_before_percentage"),
        cloud_after_pixels=fact.get("cloud_after_pixels"),
        cloud_after_area_sq_km=fact.get("cloud_after_area_sqkm"),
        cloud_after_percentage=fact.get("cloud_after_percentage"),
        cloud_scenario=fact.get("cloud_scenario"),
        cloud_data_quality=fact.get("cloud_data_quality"),
        images=ImagePaths(
            mask=output_files.get("mask"),
            overlay=output_files.get("overlay"),
            heatmap=output_files.get("heatmap"),
            pgw=output_files.get("pgw"),
            prj=output_files.get("prj"),
        ),
        file_id=cd_result.get("file_id"),
    )


def _hide_server_paths(cd: Optional[ChangeDetectionDetails]) -> Optional[ChangeDetectionDetails]:
    """Region-limited accounts see the results (served by file_id), not the server folders they sit in."""
    from geoint.sdk import scope as _scope

    if cd is None or _scope.visible_locations() is None or cd.images is None:
        return cd
    from pathlib import PurePosixPath

    cd.images = ImagePaths(**{k: (PurePosixPath(v).name if isinstance(v, str) and v else v) for k, v in cd.images.model_dump().items()})
    return cd


def _build_response(result: Dict[str, Any]) -> QueryResponse:
    def human_text(value: Any) -> Any:
        return dmy_in_text(value) if isinstance(value, str) else value

    return QueryResponse(
        success=True,
        flow=result.get("flow"),
        summary=human_text(result.get("answer")),
        summary_deterministic=human_text(result.get("answer_deterministic")),
        intent=result.get("intent"),
        rows=result.get("rows"),
        sql=result.get("sql"),
        change_detection=_hide_server_paths(
            _build_change_detection(result) if result.get("flow") == "live" else None
        ),
        notes=[human_text(note) for note in (result.get("notes") or [])],
        context=result.get("context"),
    )


def _history(request_history: Optional[List[ChatTurn]]) -> Optional[List[Dict[str, str]]]:
    if not request_history:
        return None
    return [{"role": t.role, "content": t.content, "context": t.context} for t in request_history]


@router.post("/api/v1/query", response_model=QueryResponse)
@router.post("/query", response_model=QueryResponse)
@router.post("/chat", response_model=QueryResponse)
def query(request: QueryRequest) -> QueryResponse:
    t_start = time.time()
    logger.info("Assistant query started: mode=%s query=%r", request.mode, request.query)
    try:
        from geoint.modules.assistant.infrastructure.tracing import traced_run
        result = traced_run(_get_pipeline(), request.query, mode=request.mode, history=_history(request.history))
    except DispatcherError as exc:
        duration = time.time() - t_start
        logger.error("Assistant query failed: status=502 duration=%.2fs query=%r error=%s", duration, request.query, exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except PipelineError as exc:
        # A database/CD dependency failure is a user-visible assistant result,
        # not an unhandled web-server crash. Keep the HTTP contract stable so
        # the chat panel can display the actionable message and remain usable.
        duration = time.time() - t_start
        logger.error("Assistant pipeline failed: status=200 duration=%.2fs query=%r error=%s", duration, request.query, exc)
        return QueryResponse(success=False, summary=dmy_in_text(str(exc)), error=dmy_in_text(str(exc)))
    except Exception as exc:
        duration = time.time() - t_start
        logger.exception("Assistant query failed: status=500 duration=%.2fs query=%r", duration, request.query)
        raise HTTPException(status_code=500, detail="An unexpected error occurred.")

    duration = time.time() - t_start
    ans_snippet = (result.get("answer") or "")[:120].replace("\n", " ")
    logger.info(
        "Assistant query completed: status=200 duration=%.2fs flow=%s intent=%s answer=%r",
        duration, result.get("flow"), result.get("intent"), ans_snippet,
    )
    return _build_response(result)


def _sse(event: str, data: Dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _stream(query: str, mode: str, history: Optional[List[Dict[str, str]]]) -> StreamingResponse:
    t_start = time.time()
    query = (query or "").strip()
    logger.info("Assistant stream started: mode=%s query=%r history_turns=%d", mode, query, len(history or []))
    if not query:
        def _empty():
            yield _sse("error", {"message": "Query must not be empty."})
        return StreamingResponse(_empty(), media_type="text/event-stream")

    events: "queue.Queue[Any]" = queue.Queue()
    box: Dict[str, Any] = {}

    def on_token(piece: Optional[str]) -> None:
        # None = discard the draft so far (the model switched to a tool call,
        # or the engine fell back); otherwise an incremental text chunk.
        events.put(("token_reset", {}) if piece is None else ("token", {"text": piece}))

    def worker():
        try:
            from geoint.modules.assistant.infrastructure.tracing import traced_run
            box["result"] = traced_run(
                _get_pipeline(), query, on_progress=lambda m: events.put(("progress", {"message": m})),
                mode=mode, on_token=on_token, history=history,
            )
        except Exception as exc:
            duration = time.time() - t_start
            logger.error("Assistant stream failed: duration=%.2fs query=%r error=%s", duration, query, exc)
            box["error"] = str(exc)
        finally:
            events.put(_SENTINEL)

    # The worker must run in a COPY of this request's context: the account's region scope lives in a ContextVar, and a plain
    # thread starts with an empty one, which would answer a region-limited user's streamed question as if it had no limits.
    context = contextvars.copy_context()
    threading.Thread(target=context.run, args=(worker,), daemon=True).start()

    def generate():
        event_count = 0
        while True:
            item = events.get()
            if item is _SENTINEL:
                break
            event_count += 1
            name, payload = item
            yield _sse(name, payload)
        if "error" in box:
            yield _sse("error", {"message": box["error"]})
            return
        duration = time.time() - t_start
        flow = (box.get("result") or {}).get("flow")
        logger.info(
            "Assistant stream completed: status=200 duration=%.2fs flow=%s events=%d",
            duration, flow, event_count,
        )
        yield _sse("done", _build_response(box.get("result") or {}).model_dump(mode="json"))

    return StreamingResponse(generate(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/api/v1/query/stream")
@router.get("/query/stream")
def query_stream(query: str, mode: Literal["change_detection", "hybrid"] = "hybrid") -> StreamingResponse:
    return _stream(query, mode, None)


@router.post("/api/v1/query/stream")
@router.post("/query/stream")
def query_stream_post(request: QueryRequest) -> StreamingResponse:
    return _stream(request.query, request.mode, _history(request.history))


# ----------------------------------------------------------------------------------------------------------- saved chats (per user)
# The browser sends a question, gets ids back at once and then only READS the saved conversation. The answer is made in the background
# and written to the database as it goes, so minimising, closing or refreshing the panel never loses it (see chat_store.py).
class ChatSend(BaseModel):
    query: str = Field(..., min_length=1, max_length=4000)
    conversation_id: Optional[str] = Field(default=None, max_length=64)
    mode: Literal["change_detection", "hybrid"] = "hybrid"


class ChatRename(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)


_chat_ready = False


def _chat():
    """The chat store, after the one-time restart recovery (an answer still marked running was lost with the previous process)."""
    global _chat_ready
    from geoint.modules.assistant.infrastructure import chat_store
    with _lock:
        if not _chat_ready:
            chat_store.recover_interrupted()
            _chat_ready = True
    return chat_store


def _run_for_chat(query: str, *, on_progress, on_token, history, mode):
    from geoint.modules.assistant.infrastructure.tracing import traced_run
    return traced_run(_get_pipeline(), query, on_progress=on_progress, mode=mode, on_token=on_token, history=history)


def _chat_response(result: Dict[str, Any]) -> Dict[str, Any]:
    return _build_response(result).model_dump(mode="json")


def _chat_on_result(result: Dict[str, Any], owner: str, message_id: str) -> Optional[str]:
    """Keep a fresh change-detection answer in the same database tables the scans use (so trend and history see it too)."""
    if result.get("flow") != "live":
        return None
    from geoint.modules.assistant.infrastructure.change_store import store_chat_change_result
    return store_chat_change_result(result, owner=owner, message_id=message_id)


@router.get("/api/v1/chat/conversations")
def chat_conversations(limit: int = 50) -> Dict[str, Any]:
    store = _chat()
    return {"conversations": store.list_conversations(store.current_owner(), limit)}


@router.post("/api/v1/chat/conversations")
def chat_new_conversation() -> Dict[str, Any]:
    store = _chat()
    return store.create_conversation(store.current_owner())


@router.patch("/api/v1/chat/conversations/{conversation_id}")
def chat_rename(conversation_id: str, body: ChatRename) -> Dict[str, Any]:
    store = _chat()
    if not store.rename_conversation(store.current_owner(), conversation_id, body.title):
        raise HTTPException(status_code=404, detail="Conversation not found.")
    return {"ok": True}


@router.delete("/api/v1/chat/conversations/{conversation_id}")
def chat_delete(conversation_id: str) -> Dict[str, Any]:
    store = _chat()
    if not store.delete_conversation(store.current_owner(), conversation_id):
        raise HTTPException(status_code=404, detail="Conversation not found.")
    return {"ok": True}


@router.get("/api/v1/chat/conversations/{conversation_id}/messages")
def chat_messages(conversation_id: str, after_seq: int = 0) -> Dict[str, Any]:
    store = _chat()
    messages = store.get_messages(store.current_owner(), conversation_id, after_seq)
    if messages is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    return {"conversation_id": conversation_id, "messages": messages}


@router.post("/api/v1/chat/messages")
def chat_send(body: ChatSend) -> Dict[str, Any]:
    store = _chat()
    try:
        return store.start_answer(store.current_owner(), body.conversation_id, body.query, body.mode,
                                  _run_for_chat, _chat_response, _chat_on_result)
    except LookupError:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    except RuntimeError as exc:
        if str(exc) == "busy":
            raise HTTPException(status_code=409, detail="An answer is still being made for this chat. Wait for it or press Stop.")
        raise


@router.post("/api/v1/chat/messages/{message_id}/cancel")
def chat_cancel(message_id: str) -> Dict[str, Any]:
    store = _chat()
    return {"cancelled": store.cancel_answer(store.current_owner(), message_id)}


@router.get("/api/v1/health")
@router.get("/health")
def health() -> Dict[str, str]:
    return {"status": "ok"}


app.include_router(router)


def main() -> None:
    import uvicorn
    uvicorn.run(app, host=os.environ.get("API_HOST", "0.0.0.0"),
                port=int(os.environ.get("API_PORT", "8100")))


if __name__ == "__main__":
    main()
