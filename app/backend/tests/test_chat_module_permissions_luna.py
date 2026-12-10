"""Offline regressions for fail-closed News/Social module authorization."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI, HTTPException

from auth import deps, user_store as user_store_module


@pytest.mark.parametrize(
    "row, role, expected",
    [
        ({"global_module_key": None, "globally_enabled": None, "permission_user_id": None,
          "user_enabled": None, "user_status": None}, "user", True),
        ({"global_module_key": "news-media", "globally_enabled": True, "permission_user_id": None,
          "user_enabled": None, "user_status": None}, "user", True),
        ({"global_module_key": "news-media", "globally_enabled": False, "permission_user_id": 8,
          "user_enabled": True, "user_status": "approved"}, "admin", False),
        ({"global_module_key": None, "globally_enabled": None, "permission_user_id": 8,
          "user_enabled": True, "user_status": "approved"}, "user", True),
        ({"global_module_key": None, "globally_enabled": None, "permission_user_id": 8,
          "user_enabled": False, "user_status": "approved"}, "user", False),
        ({"global_module_key": None, "globally_enabled": None, "permission_user_id": 8,
          "user_enabled": True, "user_status": "pending"}, "user", False),
        ({"global_module_key": None, "globally_enabled": None, "permission_user_id": 8,
          "user_enabled": False, "user_status": "rejected"}, "admin", True),
    ],
)
def test_policy_read_combines_global_and_user_state_in_one_parameterized_query(
    monkeypatch, row, role, expected
):
    cursor = MagicMock()
    cursor.fetchone.return_value = row
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cursor
    pool = MagicMock()
    pool.getconn.return_value = conn
    monkeypatch.setattr(user_store_module, "_get_pool", lambda: pool)

    assert user_store_module.user_store.is_user_module_allowed(8, role, "news-media") is expected

    sql, params = cursor.execute.call_args.args
    assert "LEFT JOIN global_module_settings" in sql
    assert "LEFT JOIN user_module_permissions" in sql
    assert params == ("news-media", 8)
    assert pool.getconn.call_count == pool.putconn.call_count == 1


def test_unknown_module_denies_without_database_lookup(monkeypatch):
    monkeypatch.setattr(user_store_module, "_get_pool", lambda: pytest.fail("unexpected DB lookup"))
    assert user_store_module.user_store.is_user_module_allowed(8, "user", "unknown") is False


def test_missing_policy_snapshot_is_a_lookup_failure(monkeypatch):
    cursor = MagicMock()
    cursor.fetchone.return_value = None
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cursor
    pool = MagicMock()
    pool.getconn.return_value = conn
    monkeypatch.setattr(user_store_module, "_get_pool", lambda: pool)

    with pytest.raises(RuntimeError, match="policy snapshot"):
        user_store_module.user_store.is_user_module_allowed(8, "user", "news-media")
    conn.rollback.assert_called_once()


@pytest.mark.parametrize("allowed, status", [(True, None), (False, 403)])
def test_shared_gate_allows_only_explicit_true(monkeypatch, allowed, status):
    async def inline_to_thread(fn, *args):
        return fn(*args)

    monkeypatch.setattr(deps.asyncio, "to_thread", inline_to_thread)
    monkeypatch.setattr(user_store_module.user_store, "is_user_module_allowed", lambda *_: allowed)

    async def run():
        if status:
            with pytest.raises(HTTPException) as err:
                await deps.enforce_module_access(8, "user", "news-media")
            assert err.value.status_code == status
        else:
            assert await deps.enforce_module_access(8, "user", "news-media") is None

    asyncio.run(run())


def test_permission_lookup_failure_is_503_not_authentication_failure(monkeypatch):
    async def failing_to_thread(fn, *args):
        raise ValueError("offline lookup failure")

    monkeypatch.setattr(deps.asyncio, "to_thread", failing_to_thread)

    async def run():
        with pytest.raises(HTTPException) as err:
            await deps.enforce_module_access(8, "user", "social-media")
        assert err.value.status_code == 503
        assert err.value.detail["error"] == "module_permissions_unavailable"

    asyncio.run(run())


def test_social_dev_identity_is_not_silently_granted_module_access(monkeypatch):
    async def failing_to_thread(fn, *args):
        raise ValueError("user id must be an integer")

    monkeypatch.setattr(deps.asyncio, "to_thread", failing_to_thread)

    async def run():
        with pytest.raises(HTTPException) as err:
            await deps.enforce_module_access("dev-user", "admin", "social-media")
        assert err.value.status_code == 503

    asyncio.run(run())


def test_news_chat_router_applies_module_guard_to_every_route():
    from news_backend.routers.chat import router

    assert len(router.dependencies) == 1
    guard = router.dependencies[0].dependency
    assert callable(guard)
    assert "news-media" in {cell.cell_contents for cell in guard.__closure__}


def test_denied_news_request_stops_before_pipeline_or_session_side_effects(monkeypatch):
    from news_backend.routers import chat as chat_router

    app = FastAPI()
    app.include_router(chat_router.router)

    async def fixture_user():
        return {"id": 8, "role": "user"}

    app.dependency_overrides[deps.get_current_user] = fixture_user

    async def offline_to_thread(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    monkeypatch.setattr(chat_router.asyncio, "to_thread", offline_to_thread)
    monkeypatch.setattr(user_store_module.user_store, "is_user_module_allowed", lambda *_: False)
    monkeypatch.setattr(
        chat_router.pipeline_holder,
        "get",
        lambda: pytest.fail("denied request reached pipeline"),
    )
    monkeypatch.setattr(
        chat_router.session_store,
        "record_failure",
        lambda *_args, **_kwargs: pytest.fail("denied request wrote session state"),
    )

    response = _asgi_request(app, "POST", "/api/chat", {"query": "fixture"})
    assert response[0] == 403
    assert response[1]["detail"]["error"] == "module_forbidden"


def _asgi_request(app, method, path, payload=None, state=None):
    body = json.dumps(payload).encode() if payload is not None else b""
    headers = [(b"host", b"offline.test")]
    if payload is not None:
        headers.extend([(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())])
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": method, "scheme": "http", "path": path, "raw_path": path.encode(),
        "query_string": b"", "root_path": "", "headers": headers,
        "server": ("offline.test", 80), "client": ("offline.test", 1),
        "state": state or {}, "extensions": {},
    }
    messages = []
    received = False

    async def receive():
        nonlocal received
        if received:
            return {"type": "http.disconnect"}
        received = True
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        messages.append(message)

    asyncio.run(app(scope, receive, send))
    start = next(message for message in messages if message["type"] == "http.response.start")
    response_body = b"".join(message.get("body", b"") for message in messages if message["type"] == "http.response.body")
    return start["status"], json.loads(response_body)


@pytest.mark.parametrize(
    "method,path,payload",
    [
        ("POST", "/api/chat", {"query": "fixture"}),
        ("GET", "/api/sessions", None),
        ("GET", "/api/sessions/session-a/history", None),
        ("GET", "/api/sessions/session-a/turns/turn-a/citations", None),
        ("DELETE", "/api/sessions/session-a", None),
        ("DELETE", "/api/sessions/session-a/turns/turn-a", None),
    ],
)
def test_every_news_session_route_denies_before_handler(monkeypatch, method, path, payload):
    from news_backend.routers import chat as chat_router

    app = FastAPI()
    app.include_router(chat_router.router)

    async def fixture_user():
        return {"id": 8, "role": "user"}

    async def inline_to_thread(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    app.dependency_overrides[deps.get_current_user] = fixture_user
    monkeypatch.setattr(chat_router.asyncio, "to_thread", inline_to_thread)
    monkeypatch.setattr(user_store_module.user_store, "is_user_module_allowed", lambda *_: False)
    monkeypatch.setattr(chat_router.pipeline_holder, "get", lambda: pytest.fail("denied request reached pipeline"))
    monkeypatch.setattr(chat_router.session_store, "get_turns", lambda *_a, **_k: pytest.fail("denied request read history"))
    monkeypatch.setattr(chat_router.session_store, "clear", lambda *_a, **_k: pytest.fail("denied request cleared session"))
    monkeypatch.setattr(chat_router.session_store, "delete_turn", lambda *_a, **_k: pytest.fail("denied request deleted turn"))

    status, response = _asgi_request(app, method, path, payload)
    assert status == 403
    assert response["detail"]["error"] == "module_forbidden"


def test_social_query_and_session_routes_use_module_guard():
    from social_media_service import api

    guarded = {
        "/api/query",
        "/api/social/sessions",
        "/api/social/sessions/{session_id}/history",
        "/api/social/sessions/{session_id}",
        "/api/social/sessions/{session_id}/turns/{turn_id}",
    }
    routes = {route.path: route for route in api.app.routes if getattr(route, "path", None) in guarded}
    assert set(routes) == guarded
    assert all(any(dep.call is api.require_social_module_access for dep in route.dependant.dependencies)
               for route in routes.values())


@pytest.mark.parametrize(
    "method,path,payload",
    [
        ("POST", "/api/query", {"query": "fixture"}),
        ("GET", "/api/social/sessions", None),
        ("GET", "/api/social/sessions/session-a/history", None),
        ("DELETE", "/api/social/sessions/session-a", None),
        ("DELETE", "/api/social/sessions/session-a/turns/turn-a", None),
    ],
)
def test_every_social_session_route_denies_before_handler(monkeypatch, method, path, payload):
    from social_media_service import api
    from social_media_service.platform.auth import AuthenticatedCaller

    async def inline_to_thread(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    monkeypatch.setattr(api.asyncio, "to_thread", inline_to_thread)
    monkeypatch.setattr(user_store_module.user_store, "is_user_module_allowed", lambda *_: False)
    monkeypatch.setattr(api, "answer_query", lambda *_a, **_k: pytest.fail("denied request reached query pipeline"))
    monkeypatch.setattr(api.session_store, "get_history", lambda *_a, **_k: pytest.fail("denied request read history"))
    monkeypatch.setattr(api.session_store, "clear", lambda *_a, **_k: pytest.fail("denied request cleared session"))
    monkeypatch.setattr(api.session_store, "delete_turn", lambda *_a, **_k: pytest.fail("denied request deleted turn"))

    injected_caller = AuthenticatedCaller(user_id="8", roles=frozenset({"user"}))
    status, response = _asgi_request(
        api.app, method, path, payload,
        state={"authenticated_caller": injected_caller},
    )
    assert status == 403
    assert response["detail"]["error"] == "module_forbidden"
