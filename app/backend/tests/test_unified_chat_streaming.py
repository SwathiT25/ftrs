"""Streamed final answers (streaming.py, router SSE route, llm stream tap) and time to first token."""
from __future__ import annotations

import asyncio
import json
import time

from fastapi import HTTPException

from unified_chat import streaming
from unified_chat.budgets import RequestBudget
from unified_chat.config import UnifiedConfig
from unified_chat.llm import UnifiedYuktaLLM, _tap_stream
from .test_unified_chat_router import BASE, env  # noqa: F401 - fixture


def _events(response):
    out = []
    for block in response.text.split("\n\n"):
        lines = [line for line in block.splitlines() if not line.startswith(":")]
        if not lines:
            continue
        name = next(line[7:] for line in lines if line.startswith("event: "))
        data = json.loads(next(line[6:] for line in lines if line.startswith("data: ")))
        out.append((name, data))
    return out


def test_stream_route_sends_answer_start_deltas_then_final(env):  # noqa: F811
    async def impl(user, request, entitlements, **kw):
        stream = streaming.current()
        stream.writer_started()
        await asyncio.sleep(0.05)
        stream.delta("Hello ")
        stream.delta("world")
        return {"status": "complete", "mode": "news", "answer_markdown": "Hello world [N-001]",
                "timings_ms": stream.timings()}

    env["service"].turn_impl = impl
    r = env["client"].post(f"{BASE}/turns", json={"message": "hi", "stream": True})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    events = [(name, data) for name, data in _events(r) if name != "progress"]
    names = [name for name, _ in events]
    assert names == ["answer_reset", "answer_start", "delta", "delta", "final"]
    start = events[1][1]
    assert start["ttft_ms"] >= start["writer_ttft_ms"] >= 40          # slept 50 ms before the first token
    assert "".join(d["text"] for n, d in events if n == "delta") == "Hello world"
    assert events[-1][1]["answer_markdown"] == "Hello world [N-001]"


def test_stream_route_reports_service_http_errors_as_events(env):  # noqa: F811
    async def impl(*a, **kw):
        raise HTTPException(status_code=409, detail={"error": "request_conflict"})

    env["service"].turn_impl = impl
    r = env["client"].post(f"{BASE}/turns", json={"message": "hi", "stream": True})
    assert r.status_code == 200
    assert _events(r)[-1] == ("error", {"status": 409, "error": "request_conflict"})


def test_json_route_still_measures_ttft_without_emitting(env):  # noqa: F811
    seen = {}

    async def impl(user, request, entitlements, **kw):
        stream = streaming.current()
        seen["bound"] = stream is not None
        stream.writer_started()
        stream.delta("x")                                            # no emit: nothing to send, no error
        return {"status": "complete", "mode": "news", "answer": "ok", "timings_ms": stream.timings()}

    env["service"].turn_impl = impl
    r = env["client"].post(f"{BASE}/turns", json={"message": "hi"})
    assert r.status_code == 200 and seen["bound"] and "ttft_ms" in r.json()["timings_ms"]


def test_offline_writer_streams_only_when_asked_and_bound():
    llm = UnifiedYuktaLLM(config=UnifiedConfig(enabled=True), offline_call=lambda prompt, tokens: "the answer")
    events = []
    token = streaming.bind(streaming.AnswerStream(emit=events.append))
    try:
        asyncio.run(llm.complete_text("question", budget=RequestBudget(timeout_seconds=10)))
        assert events == []                                          # stream not requested
        result = asyncio.run(llm.complete_text("question", budget=RequestBudget(timeout_seconds=10), stream=True))
    finally:
        streaming.reset(token)
    assert result.answer_markdown == "the answer"
    assert [e["type"] for e in events] == ["answer_reset", "answer_start", "delta"]
    assert events[-1]["text"] == "the answer"


def test_tap_passes_chunk_text_through_and_leaves_lines_untouched():
    data = [b'data: {"choices":[{"delta":{"content":"Hel"}}]}',
            b'data: {"choices":[{"delta":{"content":"lo"},"finish_reason":"stop"}]}', b"data: [DONE]"]
    lines = [data[0], b"", b": ping", b"event: x", data[1], data[2]]

    class Response:
        def iter_lines(self):
            return iter(lines)

    events = []
    stream = streaming.AnswerStream(emit=events.append)
    response = Response()
    _tap_stream(response, stream)
    assert list(response.iter_lines()) == data       # only data lines reach Yukta's parser
    assert [e["text"] for e in events if e["type"] == "delta"] == ["Hel", "lo"]


def test_timings_are_empty_until_the_first_token():
    stream = streaming.AnswerStream(started_at=time.monotonic() - 2.0)
    assert stream.timings() == {}
    stream.writer_started()
    stream.delta("a")
    timings = stream.timings()
    assert timings["ttft_ms"] >= 2000 and timings["writer_ttft_ms"] < 1000
