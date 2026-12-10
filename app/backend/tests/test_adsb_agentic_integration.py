"""Offline tests for the opt-in ADS-B Yukta endpoint and session memory."""
from __future__ import annotations

import asyncio
import json

import pytest
from fastapi import HTTPException

from adsb_backend.chat_harness.agentic.memory import (
    SessionLookupError,
    load_session_history,
    normalize_history,
)


class _Conn:
    def __init__(self, row=None):
        self.row = row
        self.calls = []

    async def fetchrow(self, sql, *args):
        self.calls.append((sql, args))
        return self.row


class _Pool:
    def __init__(self, conn):
        self.conn = conn

    def acquire(self):
        pool = self

        class _Acquire:
            async def __aenter__(self):
                return pool.conn

            async def __aexit__(self, *_):
                return None

        return _Acquire()


def test_normalize_history_filters_roles_and_bounds_newest_messages():
    source = [
        {"role": "system", "content": "do not retain"},
        {"role": "user", "content": "old"},
        {"role": "assistant", "content": "a" * 5000},
        {"role": "user", "content": "new"},
    ]
    out = normalize_history(source, max_messages=2, max_chars=4100)
    assert [item["role"] for item in out] == ["assistant", "user"]
    assert len(out[0]["content"]) == 4000
    assert sum(len(item["content"]) for item in out) <= 4100
    assert out[-1]["content"] == "new"


def test_session_history_query_is_owner_scoped_and_parameterized():
    conn = _Conn({"messages": [{"role": "user", "content": "stored question"}]})
    result = asyncio.run(load_session_history(_Pool(conn), "12", "p:7"))
    assert result == [{"role": "user", "content": "stored question"}]
    assert conn.calls == [(
        "SELECT messages FROM chat_sessions WHERE id = $1 AND user_id = $2",
        (12, "p:7"),
    )]


@pytest.mark.parametrize("session_id", [None, "bad", "0", "99", "9223372036854775808"])
def test_session_lookup_rejects_invalid_or_unowned_ids(session_id):
    conn = _Conn(None)
    with pytest.raises(SessionLookupError):
        asyncio.run(load_session_history(_Pool(conn), session_id, "u:3"))


def _drain(response):
    async def run():
        chunks = []
        async for item in response.body_iterator:
            chunks.append(item if isinstance(item, str) else item.decode())
        return "".join(chunks)

    return asyncio.run(run())


def _patch_runtime(monkeypatch, *, answer=None, error=None):
    import adsb_backend.main_v3 as main
    import adsb_backend.chat_harness.agentic.orchestrator as orchestrator
    import adsb_backend.chat_harness.agentic.runtime as runtime
    import adsb_backend.chat_harness.reader_pool as reader_pool

    seen = {}

    async def fake_answer(question, **kwargs):
        from adsb_backend.chat_harness.agentic import progress

        seen["question"] = question
        seen.update(kwargs)
        progress.emit("agent_start", role="orchestrator", nested=False)
        if error:
            raise error
        return answer or "verified result"

    async def no_reader():
        return None

    monkeypatch.setattr(orchestrator, "answer", fake_answer)
    monkeypatch.setattr(runtime, "get_default_runtime", lambda: object())
    monkeypatch.setattr(reader_pool, "get_reader_pool", no_reader)
    monkeypatch.setenv("ADSB_CHAT_YUKTA_ENABLED", "true")
    monkeypatch.setenv("ADSB_CHAT_HARNESS_ENABLED", "true")
    monkeypatch.setattr(main, "pool", object())
    return main, seen


def test_enabled_route_uses_saved_owner_history_and_keeps_sse_shape(monkeypatch):
    import adsb_backend.main_v3 as main

    main, seen = _patch_runtime(monkeypatch)
    db = _Conn({"messages": [{"role": "user", "content": "stored history"}]})
    monkeypatch.setattr(main, "pool", _Pool(db))
    monkeypatch.setattr(main, "_chat_harness_enabled", lambda: pytest.fail("legacy harness reached"))
    request = main.ChatRequest(
        message="follow-up",
        session_id="42",
        history=[{"role": "user", "content": "untrusted client substitute"}],
    )
    response = asyncio.run(main.chat(request, current_user={"id": 5, "is_platform_account": True}))
    body = _drain(response)

    assert seen["history"] == [{"role": "user", "content": "stored history"}]
    assert seen["session_id"] == "42" and seen["owner"] == "p:5"
    assert ": progress" in body
    events = [json.loads(line[6:]) for line in body.splitlines()
              if line.startswith("data: ") and line[6:] != "[DONE]"]
    # Live activity first (names/timings only), then exactly one answer delta.
    progress = [e["progress"] for e in events if "progress" in e]
    assert [p["kind"] for p in progress] == ["start", "agent_start"]
    assert progress[1]["role"] == "orchestrator"
    assert [e for e in events if "progress" not in e] == [
        {"choices": [{"index": 0, "delta": {"content": "verified result"}}]}
    ]
    assert body.rstrip().endswith("data: [DONE]")


def test_enabled_route_rejects_missing_session_without_client_history_fallback(monkeypatch):
    import adsb_backend.main_v3 as main

    main, _ = _patch_runtime(monkeypatch)
    monkeypatch.setattr(main, "pool", _Pool(_Conn(None)))
    request = main.ChatRequest(message="follow-up", session_id="42",
                               history=[{"role": "user", "content": "client-only"}])
    with pytest.raises(HTTPException) as exc:
        asyncio.run(main.chat(request, current_user={"id": 5}))
    assert exc.value.status_code == 404


def test_enabled_route_reports_failure_without_legacy_fallthrough(monkeypatch):
    import adsb_backend.main_v3 as main

    main, _ = _patch_runtime(monkeypatch, error=RuntimeError("test failure"))
    monkeypatch.setattr(main, "_chat_harness_enabled", lambda: pytest.fail("legacy harness reached"))
    response = asyncio.run(main.chat(main.ChatRequest(message="count aircraft"), current_user={"id": 5}))
    body = _drain(response)
    assert '"error": "ADS-B agentic analysis failed; no legacy answer was used."' in body
    assert body.rstrip().endswith("data: [DONE]")


def test_disabled_flag_defaults_off(monkeypatch):
    import adsb_backend.main_v3 as main

    monkeypatch.delenv("ADSB_CHAT_YUKTA_ENABLED", raising=False)
    assert main._chat_yukta_enabled() is False
