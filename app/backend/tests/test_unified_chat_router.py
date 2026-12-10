"""Offline HTTP-level tests for unified_chat.router: auth, validation, gating, ownership, disconnects."""

from __future__ import annotations

import asyncio
import json
import time
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from auth.deps import require_user
from unified_chat import progress as progress_module
from unified_chat import router as router_module
from unified_chat.authorization import Entitlements
from unified_chat.budgets import RequestBudget
from unified_chat.config import UnifiedConfig
from unified_chat.contracts import TurnRequest
from unified_chat.progress import ProgressRegistry

BASE = "/api/unified-chat"
SECRET = "db-password-hunter2 /srv/internal/path"
SESSION = str(uuid4())
TURN = str(uuid4())


class FakeService:
    def __init__(self, enabled=True, hybrid=False):
        self.enabled = enabled
        self.hybrid = hybrid
        self.calls = []
        self.turn_impl = None
        self.delete_result = True

    def _config(self):
        return UnifiedConfig(enabled=self.enabled, hybrid_enabled=self.hybrid)

    def _monotonic(self):
        return time.monotonic()

    async def capabilities(self, entitlements):
        self.calls.append(("capabilities", entitlements))
        return {"enabled": True, "hybrid_enabled": False, "modes": sorted(entitlements.allowed_sources)}

    async def ensure_ready(self):
        self.calls.append(("ensure_ready",))
        return self._config()

    async def list_sessions(self, owner_id, *, allowed_modes, limit=50):
        self.calls.append(("list_sessions", owner_id, set(allowed_modes), limit))
        return [{"session_id": SESSION}]

    async def history(self, owner_id, session_id, allowed_modes):
        self.calls.append(("history", owner_id, session_id, set(allowed_modes)))
        return [{"turn_id": TURN}]

    async def delete_session(self, owner_id, session_id):
        self.calls.append(("delete_session", owner_id, session_id))
        return self.delete_result

    async def delete_turn(self, owner_id, session_id, turn_id):
        self.calls.append(("delete_turn", owner_id, session_id, turn_id))
        return self.delete_result

    async def turn(self, user, request, entitlements, **kw):
        self.calls.append(("turn", user["id"]))
        if self.turn_impl:
            return await self.turn_impl(user, request, entitlements, **kw)
        return {"status": "complete", "mode": "news", "answer": "ok"}


@pytest.fixture
def env(monkeypatch):
    """Fresh registry, fake service, entitlement stub and TestClient with a swappable user."""
    monkeypatch.setattr(progress_module, "registry", ProgressRegistry())
    monkeypatch.setattr(router_module._progress, "registry", progress_module.registry)
    state = {"user": {"id": 7, "role": "user"}, "ent": Entitlements(news=True, social=True), "ent_calls": 0}

    async def entitlements(user, timeout_seconds=3.0):
        state["ent_calls"] += 1
        return state["ent"]

    monkeypatch.setattr(router_module, "current_entitlements", entitlements)
    service = FakeService()
    router_module.install_service(service)
    router_module.app.dependency_overrides[require_user] = lambda: state["user"]
    state["service"] = service
    state["client"] = TestClient(router_module.app, raise_server_exceptions=False)
    yield state
    router_module.app.dependency_overrides.clear()
    router_module._service = None


def as_user(env, user_id):
    env["user"] = {"id": user_id, "role": "user"}


# ------------------------------------------------------------------ auth

AUTH_ROUTES = [
    ("get", "/capabilities"),
    ("post", "/turns"),
    ("post", f"/turns/{TURN}/cancel"),
    ("get", f"/turns/{TURN}/progress"),
    ("get", "/sessions"),
    ("get", f"/sessions/{SESSION}/history"),
    ("delete", f"/sessions/{SESSION}"),
    ("delete", f"/sessions/{SESSION}/turns/{TURN}"),
]


@pytest.mark.parametrize("method,path", AUTH_ROUTES)
def test_every_route_requires_authentication(monkeypatch, method, path):
    service = FakeService()
    router_module.install_service(service)
    import auth.deps as auth_deps

    monkeypatch.setattr(auth_deps, "is_auth_ready", lambda: True)  # otherwise an unconfigured env answers 503
    monkeypatch.setattr(router_module, "current_entitlements", lambda *a, **k: pytest.fail("reached entitlements"))
    router_module.app.dependency_overrides.clear()
    try:
        client = TestClient(router_module.app, raise_server_exceptions=False)
        kwargs = {"json": {"message": "hi"}} if method == "post" and path == "/turns" else {}
        response = getattr(client, method)(BASE + path, **kwargs)
        assert response.status_code in (401, 403), response.text
        assert service.calls == []
        bad = getattr(client, method)(BASE + path, headers={"Authorization": "Bearer not.a.token"}, **kwargs)
        assert bad.status_code == 401
        assert service.calls == []
    finally:
        router_module._service = None


def test_user_without_numeric_identity_is_401(env):
    env["user"] = {"id": "abc", "role": "user"}
    r = env["client"].get(f"{BASE}/sessions")
    assert r.status_code == 401 and r.json()["detail"] == {"error": "invalid_user_identity"}
    env["user"] = {"role": "user"}
    assert env["client"].delete(f"{BASE}/sessions/{SESSION}").status_code == 401
    assert all(c[0] != "delete_session" for c in env["service"].calls)


# ------------------------------------------------------------------ malformed ids

@pytest.mark.parametrize("method,path", [
    ("get", "/sessions/not-a-uuid/history"),
    ("delete", "/sessions/not-a-uuid"),
    ("delete", f"/sessions/not-a-uuid/turns/{TURN}"),
    ("delete", f"/sessions/{SESSION}/turns/not-a-uuid"),
    ("get", "/turns/not-a-uuid/progress"),
    ("post", "/turns/not-a-uuid/cancel"),
    ("get", "/sessions/12345/history"),
    ("post", "/turns/%27%3B--/cancel"),
])
def test_malformed_uuids_are_422_before_any_service_or_entitlement_call(env, method, path):
    r = getattr(env["client"], method)(BASE + path)
    assert r.status_code == 422
    assert env["service"].calls == [] and env["ent_calls"] == 0


def test_malformed_uuid_is_422_even_when_feature_disabled(env):
    env["service"].enabled = False
    assert env["client"].get(f"{BASE}/sessions/zzz/history").status_code == 422


def test_uuid_is_canonicalised_before_reaching_the_service(env):
    r = env["client"].delete(f"{BASE}/sessions/{SESSION.upper()}")
    assert r.status_code == 200 and r.json()["session_id"] == SESSION
    assert ("delete_session", "7", SESSION) in env["service"].calls


def test_sessions_limit_bounds(env):
    for bad in ("0", "101", "x"):
        assert env["client"].get(f"{BASE}/sessions?limit={bad}").status_code == 422
    assert env["client"].get(f"{BASE}/sessions?limit=100").status_code == 200


# ------------------------------------------------------------------ disabled / entitlement gates

def test_disabled_feature_is_404_on_turns_sessions_history_delete(env):
    env["service"].enabled = False
    c = env["client"]
    responses = [
        c.post(f"{BASE}/turns", json={"message": "hi"}),
        c.get(f"{BASE}/sessions"),
        c.get(f"{BASE}/sessions/{SESSION}/history"),
        c.delete(f"{BASE}/sessions/{SESSION}"),
        c.delete(f"{BASE}/sessions/{SESSION}/turns/{TURN}"),
    ]
    for r in responses:
        assert r.status_code == 404 and r.json()["detail"] == {"error": "unified_chat_disabled"}
    assert env["ent_calls"] == 0 and env["service"].calls == []


def test_disabled_capabilities_reports_false_without_entitlement_lookup(env):
    env["service"].enabled = False
    r = env["client"].get(f"{BASE}/capabilities")
    assert r.status_code == 200
    assert r.json() == {"enabled": False, "hybrid_enabled": False, "modes": []}
    assert env["ent_calls"] == 0 and env["service"].calls == []


def test_disabled_by_default_env_with_real_config(env, monkeypatch):
    """Without the flag the real service config (read from the environment) is disabled."""
    from unified_chat.service import UnifiedChatService

    monkeypatch.delenv("UNIFIED_CHAT_ENABLED", raising=False)
    router_module.install_service(UnifiedChatService(repository=object()))
    r = env["client"].get(f"{BASE}/capabilities")
    assert r.json()["enabled"] is False and env["ent_calls"] == 0
    assert env["client"].get(f"{BASE}/sessions").status_code == 404


def test_capabilities_enabled_passes_live_entitlements(env):
    env["ent"] = Entitlements(news=True, social=False)
    r = env["client"].get(f"{BASE}/capabilities")
    assert r.status_code == 200 and r.json()["modes"] == ["news"]
    assert env["ent_calls"] == 1


@pytest.mark.parametrize("method,path", [
    ("get", "/sessions"),
    ("get", f"/sessions/{SESSION}/history"),
    ("delete", f"/sessions/{SESSION}"),
    ("delete", f"/sessions/{SESSION}/turns/{TURN}"),
])
def test_no_entitled_source_is_403_and_never_touches_persistence(env, method, path):
    env["ent"] = Entitlements(news=False, social=False)
    r = getattr(env["client"], method)(BASE + path)
    assert r.status_code == 403 and r.json()["detail"] == {"error": "no_allowed_chat_mode"}
    assert env["service"].calls == []


def test_history_and_list_scope_modes_to_entitlements(env):
    env["ent"] = Entitlements(news=False, social=True)
    env["service"].hybrid = True
    env["client"].get(f"{BASE}/sessions")
    env["client"].get(f"{BASE}/sessions/{SESSION}/history")
    modes = [c[-1] if c[0] == "history" else c[2] for c in env["service"].calls if c[0] in ("history", "list_sessions")]
    assert modes == [{"social"}, {"social"}]  # hybrid never offered without both sources


def test_hybrid_mode_only_with_both_sources_and_flag(env):
    env["service"].hybrid = True
    env["client"].get(f"{BASE}/sessions")
    assert ("list_sessions", "7", {"news", "social", "hybrid"}, 50) in env["service"].calls


def test_calls_are_bound_to_the_authenticated_owner(env):
    as_user(env, 42)
    env["client"].get(f"{BASE}/sessions")
    env["client"].get(f"{BASE}/sessions/{SESSION}/history")
    env["client"].delete(f"{BASE}/sessions/{SESSION}/turns/{TURN}")
    owners = {c[1] for c in env["service"].calls if c[0] != "ensure_ready"}
    assert owners == {"42"}


def test_delete_of_unknown_or_foreign_rows_is_404(env):
    env["service"].delete_result = False
    r = env["client"].delete(f"{BASE}/sessions/{SESSION}")
    assert r.status_code == 404 and r.json()["detail"] == {"error": "session_not_found"}
    r = env["client"].delete(f"{BASE}/sessions/{SESSION}/turns/{TURN}")
    assert r.status_code == 404 and r.json()["detail"] == {"error": "turn_not_found"}


# ------------------------------------------------------------------ progress / cancel ownership

def test_progress_and_cancel_are_owner_scoped(env):
    rid = str(uuid4())
    tracker = progress_module.registry.begin("7", rid)

    class Task:
        cancelled_calls = 0

        def done(self):
            return False

        def cancel(self):
            Task.cancelled_calls += 1

    tracker.task = Task()
    budget = RequestBudget()
    tracker.attach_budget(budget)

    as_user(env, 8)
    assert env["client"].get(f"{BASE}/turns/{rid}/progress").status_code == 404
    r = env["client"].post(f"{BASE}/turns/{rid}/cancel")
    assert r.status_code == 404 and r.json()["detail"] == {"error": "turn_not_running"}
    assert not budget.cancelled and Task.cancelled_calls == 0 and not tracker.cancel_requested

    as_user(env, 7)
    snap = env["client"].get(f"{BASE}/turns/{rid}/progress")
    assert snap.status_code == 200 and snap.json()["request_id"] == rid
    ok = env["client"].post(f"{BASE}/turns/{rid}/cancel")
    assert ok.status_code == 200 and ok.json() == {"cancelled": True, "request_id": rid}
    assert budget.cancelled and Task.cancelled_calls == 1


def test_progress_body_never_contains_query_or_owner(env):
    rid = str(uuid4())
    progress_module.registry.begin("7", rid)
    body = env["client"].get(f"{BASE}/turns/{rid}/progress").json()
    assert set(body) == {"request_id", "stage", "label", "elapsed_ms", "updated_at"}


def test_cancel_after_finish_is_404_but_progress_still_readable(env):
    rid = str(uuid4())
    progress_module.registry.begin("7", rid).finish("done")
    assert env["client"].post(f"{BASE}/turns/{rid}/cancel").status_code == 404
    assert env["client"].get(f"{BASE}/turns/{rid}/progress").json()["stage"] == "done"


def test_progress_and_cancel_do_not_require_feature_flag_or_entitlements(env):
    """Documented behaviour: they only consult the owner-keyed in-process registry."""
    env["service"].enabled = False
    env["ent"] = Entitlements(news=False, social=False)
    rid = str(uuid4())
    progress_module.registry.begin("7", rid)
    assert env["client"].get(f"{BASE}/turns/{rid}/progress").status_code == 200
    assert env["ent_calls"] == 0


# ------------------------------------------------------------------ turns

def test_turn_happy_path_returns_service_result_and_registers_tracker(env):
    seen = {}

    async def impl(user, request, entitlements, *, tracker, **kw):
        seen["tracker"] = tracker
        seen["entitlements"] = entitlements
        return {"status": "complete", "mode": "social", "answer": "hello"}

    env["service"].turn_impl = impl
    rid = str(uuid4())
    r = env["client"].post(f"{BASE}/turns", json={"message": "hi", "request_id": rid})
    assert r.status_code == 200 and r.json()["answer"] == "hello"
    assert seen["tracker"].owner_id == "7" and seen["tracker"].request_id == rid
    assert progress_module.registry.get("7", rid) is seen["tracker"]
    assert progress_module.registry.get("8", rid) is None


@pytest.mark.parametrize("body", [
    {}, {"message": ""}, {"message": "   "}, {"message": "x" * 4001}, {"message": "hi", "stream": "yes please"},
    {"message": "hi", "mode": "bogus"}, {"message": "hi", "request_id": "nope"},
    {"message": "hi", "session_id": "nope"}, {"message": "hi", "depth": "deep"},
])
def test_invalid_turn_bodies_are_422_and_never_reach_service(env, body):
    assert env["client"].post(f"{BASE}/turns", json=body).status_code == 422
    assert env["service"].calls == [] and env["ent_calls"] == 0


def test_http_exception_details_from_service_pass_through_unchanged(env):
    detail = {"error": "mode_forbidden", "detail": "You are not authorized for the requested chat mode."}

    async def impl(*a, **kw):
        raise HTTPException(status_code=403, detail=detail)

    env["service"].turn_impl = impl
    r = env["client"].post(f"{BASE}/turns", json={"message": "hi"})
    assert r.status_code == 403 and r.json() == {"detail": detail}

    async def conflict(*a, **kw):
        raise HTTPException(status_code=409, detail={"error": "request_in_progress"})

    env["service"].turn_impl = conflict
    r = env["client"].post(f"{BASE}/turns", json={"message": "hi"})
    assert r.status_code == 409 and r.json() == {"detail": {"error": "request_in_progress"}}


def test_unexpected_turn_exception_does_not_leak_text(env):
    async def impl(*a, **kw):
        raise RuntimeError(SECRET)

    env["service"].turn_impl = impl
    r = env["client"].post(f"{BASE}/turns", json={"message": "hi"})
    assert r.status_code == 500
    assert "hunter2" not in r.text and "/srv/internal" not in r.text


@pytest.mark.parametrize("method,path", [
    ("get", "/capabilities"), ("get", "/sessions"), ("get", f"/sessions/{SESSION}/history"),
    ("delete", f"/sessions/{SESSION}"), ("delete", f"/sessions/{SESSION}/turns/{TURN}"),
])
def test_unexpected_service_exceptions_on_other_routes_do_not_leak(env, method, path):
    async def boom(*a, **kw):
        raise RuntimeError(SECRET)

    for name in ("capabilities", "list_sessions", "history", "delete_session", "delete_turn"):
        setattr(env["service"], name, boom)
    r = getattr(env["client"], method)(BASE + path)
    assert r.status_code == 500 and "hunter2" not in r.text and "/srv/internal" not in r.text


def test_service_http_errors_on_history_pass_through(env):
    async def missing(*a, **kw):
        raise HTTPException(status_code=404, detail={"error": "session_not_found"})

    env["service"].history = missing
    r = env["client"].get(f"{BASE}/sessions/{SESSION}/history")
    assert r.status_code == 404 and r.json() == {"detail": {"error": "session_not_found"}}


def test_turn_cancelled_by_owner_returns_409(env):
    async def impl(user, request, entitlements, *, tracker, **kw):
        asyncio.get_running_loop().call_later(0.05, tracker.cancel)
        await asyncio.sleep(30)

    env["service"].turn_impl = impl
    r = env["client"].post(f"{BASE}/turns", json={"message": "hi"})
    assert r.status_code == 409 and r.json()["detail"] == {"error": "turn_cancelled"}


def test_turn_is_504_when_deadline_already_consumed(env):
    class Late(FakeService):
        def _config(self):
            return UnifiedConfig(enabled=True, deadline_seconds=1)

        def _monotonic(self):
            return 1e9

    router_module.install_service(Late())
    r = env["client"].post(f"{BASE}/turns", json={"message": "hi"})
    # ingress is stamped by middleware at time.monotonic(); a service clock far ahead means the budget is gone
    assert r.status_code == 504 and r.json()["detail"] == {"error": "unified_chat_deadline_exceeded"}


# ------------------------------------------------------------------ client disconnect

class _Req:
    """Minimal stand-in for starlette Request; is_disconnected flips after N polls."""

    class state:  # noqa: N801
        pass

    def __init__(self, disconnect_after):
        self.polls = 0
        self.disconnect_after = disconnect_after

    async def is_disconnected(self):
        self.polls += 1
        return self.polls > self.disconnect_after


def _drive(env_state, request, user_id=3):
    return asyncio.run(router_module.create_turn(TurnRequest(message="hello"), request, {"id": user_id}))


def test_disconnect_cancels_service_task_and_budget_after_several_polls(env, monkeypatch):
    monkeypatch.setattr(router_module, "_DISCONNECT_POLL_SECONDS", 0.01)
    state = {}

    async def impl(user, request, entitlements, *, tracker, **kw):
        state["budget"] = RequestBudget()
        tracker.attach_budget(state["budget"])
        state["tracker"] = tracker
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            state["task_cancelled"] = True
            raise

    env["service"].turn_impl = impl
    req = _Req(disconnect_after=2)
    with pytest.raises(HTTPException) as err:
        _drive(env, req)
    assert err.value.status_code == 499 and err.value.detail == {"error": "client_disconnected"}
    assert req.polls == 3  # polled while the turn ran, not just once
    assert state["task_cancelled"] is True
    assert state["budget"].cancelled and state["tracker"].cancel_requested
    assert state["tracker"].task.cancelled() or state["tracker"].task.done()


def test_no_disconnect_check_result_cancels_nothing(env, monkeypatch):
    monkeypatch.setattr(router_module, "_DISCONNECT_POLL_SECONDS", 0.01)

    async def impl(user, request, entitlements, *, tracker, **kw):
        await asyncio.sleep(0.05)
        return {"status": "complete", "mode": "news"}

    env["service"].turn_impl = impl
    req = _Req(disconnect_after=10**9)
    result = _drive(env, req)
    assert result["status"] == "complete" and req.polls >= 1
    tracker = progress_module.registry._entries[("3", next(k[1] for k in progress_module.registry._entries))]
    assert not tracker.cancel_requested


def test_handler_cancellation_cancels_tracker_task_and_budget(env, monkeypatch):
    """Server-side cancellation of the handler (BaseException path) must not orphan the turn."""
    monkeypatch.setattr(router_module, "_DISCONNECT_POLL_SECONDS", 0.01)
    state = {}

    async def impl(user, request, entitlements, *, tracker, **kw):
        state["budget"] = RequestBudget()
        tracker.attach_budget(state["budget"])
        state["tracker"] = tracker
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            state["task_cancelled"] = True
            raise

    env["service"].turn_impl = impl

    async def scenario():
        handler = asyncio.ensure_future(router_module.create_turn(
            TurnRequest(message="hello"), _Req(disconnect_after=10**9), {"id": 3}))
        await asyncio.sleep(0.08)
        handler.cancel()
        with pytest.raises(asyncio.CancelledError):
            await handler
        await asyncio.sleep(0.05)

    asyncio.run(scenario())
    assert state["tracker"].cancel_requested and state["budget"].cancelled
    assert state["task_cancelled"] is True


def _root_span_exporter(monkeypatch):
    trace_sdk = pytest.importorskip("opentelemetry.sdk.trace")
    exporter_module = pytest.importorskip("opentelemetry.sdk.trace.export.in_memory_span_exporter")
    from opentelemetry import trace
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor

    provider = trace_sdk.TracerProvider()
    exporter = exporter_module.InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "get_tracer", provider.get_tracer)
    return exporter


def test_root_span_has_question_answer_session_user_and_metadata(env, monkeypatch):
    exporter = _root_span_exporter(monkeypatch)

    async def impl(user, request, entitlements, **kw):
        return {"status": "complete", "mode": "news", "answer_markdown": "The answer.",
                "session_id": SESSION, "turn_id": TURN, "request_id": str(request.request_id),
                "citations": [{"id": "N-001"}], "timings_ms": {"total": 12.5},
                "resolved_question": {"query": "standalone q"}}

    env["service"].turn_impl = impl
    _drive(env, _Req(disconnect_after=10**6), user_id=3)
    root = next(s for s in exporter.get_finished_spans() if s.name == "unified_chat.request")
    attrs = root.attributes
    assert attrs["openinference.span.kind"] == "CHAIN"
    assert attrs["input.value"] == "hello"
    assert attrs["output.value"] == "The answer."
    assert attrs["session.id"] == SESSION
    assert attrs["user.id"] == "3"
    meta = json.loads(attrs["metadata"])
    assert meta["citations"] == 1 and meta["resolved_question"] == "standalone q"
    assert meta["timings_ms"] == {"total": 12.5} and meta["turn_id"] == TURN


def test_root_span_marks_http_errors_and_content_off_drops_text(env, monkeypatch):
    exporter = _root_span_exporter(monkeypatch)
    from opentelemetry.trace import StatusCode

    async def impl(user, request, entitlements, **kw):
        raise HTTPException(status_code=502, detail={"error": "unified_chat_turn_failed"})

    env["service"].turn_impl = impl
    with pytest.raises(HTTPException):
        _drive(env, _Req(disconnect_after=10**6))
    root = next(s for s in exporter.get_finished_spans() if s.name == "unified_chat.request")
    assert root.status.status_code == StatusCode.ERROR
    assert root.attributes["status"] == "http_502"
    assert root.attributes["error.code"] == "unified_chat_turn_failed"

    exporter.clear()
    monkeypatch.setenv("UNIFIED_CHAT_TRACE_CONTENT", "false")
    with pytest.raises(HTTPException):
        _drive(env, _Req(disconnect_after=10**6))
    root = next(s for s in exporter.get_finished_spans() if s.name == "unified_chat.request")
    assert "input.value" not in root.attributes and "user.id" not in root.attributes
    assert root.attributes["status"] == "http_502"


def test_tracing_failure_does_not_fail_request(env, monkeypatch):
    from opentelemetry import trace

    monkeypatch.setattr(trace, "get_tracer", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("down")))

    async def impl(user, request, entitlements, **kw):
        return {"status": "complete", "mode": "news", "answer_markdown": "fine"}

    env["service"].turn_impl = impl
    result = _drive(env, _Req(disconnect_after=10**6))
    assert result["answer_markdown"] == "fine"
