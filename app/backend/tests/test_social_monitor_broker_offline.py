"""Offline contract tests for the parent-mediated Social Monitor broker."""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, HTTPException

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from socialmon_backend import broker
from auth import deps as auth_deps

ASGIClient = httpx.AsyncClient
PLATFORM_TOKEN = "platform-fixture-token"
FRAME_ID = "framefixture1234567890abcdef"
UPSTREAM_TOKEN = "test-upstream-token-never-return-this"


@pytest.fixture
def app(monkeypatch):
    app = FastAPI()
    app.include_router(broker.router)
    monkeypatch.setattr(broker, "_validate_platform_session", _admin_identity)
    monkeypatch.setattr(broker, "decode_access_token", lambda _token: {"jti": "active-jti"})
    monkeypatch.setattr(broker, "_upstream_login", _fake_upstream_login)
    broker._sessions.clear()
    yield app
    broker._sessions.clear()


def request(app, method, path, **kwargs):
    async def send():
        transport = httpx.ASGITransport(app=app)
        async with ASGIClient(transport=transport, base_url="https://offline.test") as client:
            return await client.request(method, path, **kwargs)
    return asyncio.run(send())


def auth_headers(capability=None, frame_id=FRAME_ID, token=PLATFORM_TOKEN):
    headers = {
        "Authorization": f"Bearer {token}",
        "X-Social-Monitor-Frame": frame_id,
    }
    if capability:
        headers["X-Social-Monitor-Capability"] = capability
    return headers


def make_session(app, frame_id=FRAME_ID):
    response = request(
        app,
        "POST",
        "/api/social-monitor/session",
        headers=auth_headers(frame_id=frame_id),
    )
    assert response.status_code == 200
    return response.json()


async def _admin_identity(_token: str) -> dict:
    return {"id": 73, "role": "admin"}


async def _fake_upstream_login() -> str:
    return UPSTREAM_TOKEN


@pytest.fixture
def policy_app(monkeypatch):
    """Use the real broker validator and shared gate with offline identity/policy."""
    app = FastAPI()
    app.include_router(broker.router)
    state = {"allowed": True, "active": True, "role": "admin", "login_calls": 0}

    async def identity(_credentials):
        return {"id": 73, "role": state["role"]}

    def permission(user_id, role, module_key):
        assert (user_id, role, module_key) == (73, "admin", "social-monitor")
        if isinstance(state["allowed"], Exception):
            raise state["allowed"]
        return state["allowed"]

    async def login():
        state["login_calls"] += 1
        return UPSTREAM_TOKEN

    def unexpected_upstream():
        pytest.fail("Denied module policy must not reach upstream configuration")

    monkeypatch.setattr(broker, "get_current_user", identity)
    monkeypatch.setattr(broker, "decode_access_token", lambda _token: {"jti": "active-jti"})
    monkeypatch.setattr(broker.session_store, "is_session_active", lambda _jti: state["active"])
    monkeypatch.setattr(auth_deps.user_store, "is_user_module_allowed", permission)
    monkeypatch.setattr(broker, "_upstream_login", login)
    monkeypatch.setattr(broker, "_upstream_base", unexpected_upstream)
    broker._sessions.clear()
    yield app, state
    broker._sessions.clear()


@pytest.mark.parametrize("policy,status,error", [
    (False, 403, "module_forbidden"),
    (RuntimeError("offline policy outage"), 503, "module_permissions_unavailable"),
])
def test_real_validator_denies_disabled_or_unavailable_module(policy_app, policy, status, error):
    app, state = policy_app
    state["allowed"] = policy
    response = request(app, "POST", "/api/social-monitor/session", headers=auth_headers())
    assert response.status_code == status
    assert response.json()["detail"]["error"] == error
    assert state["login_calls"] == 0
    assert broker._sessions == {}


def test_issued_capability_cannot_bypass_subsequent_global_disable(policy_app):
    app, state = policy_app
    session = make_session(app)
    assert state["login_calls"] == 1
    state["allowed"] = False
    response = request(
        app, "GET", "/api/social-monitor/proxy/platforms",
        headers=auth_headers(session["capability"]),
    )
    assert response.status_code == 403
    assert response.json()["detail"]["error"] == "module_forbidden"
    assert state["login_calls"] == 1
    assert UPSTREAM_TOKEN not in response.text


@pytest.mark.parametrize("role,active,status", [
    ("user", True, 403),
    ("admin", False, 401),
])
def test_real_validator_preserves_admin_and_revocation_checks(policy_app, role, active, status):
    app, state = policy_app
    state.update(role=role, active=active)
    response = request(app, "POST", "/api/social-monitor/session", headers=auth_headers())
    assert response.status_code == status
    assert state["login_calls"] == 0
    assert broker._sessions == {}


def test_session_returns_parent_only_capability_without_cookie_or_upstream_token(app):
    result = make_session(app)

    assert set(result) == {"status", "expires_at", "capability", "frame_id"}
    assert result["status"] == "ready"
    assert result["frame_id"] == FRAME_ID
    assert result["capability"] not in broker._sessions
    assert broker._capability_hash(result["capability"]) in broker._sessions
    assert UPSTREAM_TOKEN not in str(result)
    assert "set-cookie" not in request(
        app,
        "POST",
        "/api/social-monitor/session",
        headers=auth_headers(frame_id="framefixture2234567890abcdef"),
    ).headers


def test_proxy_injects_upstream_token_only_server_side(app, monkeypatch):
    session = make_session(app)
    observed = {}

    class FakeAsyncClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        def stream(self, method, url, **kwargs):
            observed.update(method=method, url=url, headers=kwargs["headers"])
            class FakeResponse:
                status_code = 200
                headers = {"content-type": "application/json"}

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *_args):
                    return None

                async def aiter_bytes(self):
                    yield b'{"ok":true}'
            return FakeResponse()

    monkeypatch.setattr(broker.httpx, "AsyncClient", FakeAsyncClient)
    monkeypatch.setenv("SOCIAL_APP_BROKER_UPSTREAM", "https://monitor.invalid")
    monkeypatch.setenv("SOCIAL_APP_BROKER_EMAIL", "offline-user")
    monkeypatch.setenv("SOCIAL_APP_BROKER_PASSWORD", "offline-secret")

    response = request(
        app,
        "GET",
        "/api/social-monitor/proxy/platforms",
        headers=auth_headers(session["capability"]),
    )

    assert response.status_code == 200
    assert observed["url"] == "https://monitor.invalid/api/platforms"
    assert observed["headers"]["Authorization"] == f"Bearer {UPSTREAM_TOKEN}"
    assert "access-control-allow-origin" not in response.headers
    assert "offline-secret" not in response.text


def test_upstream_401_becomes_broker_502_without_echoing_upstream_token(app, monkeypatch):
    session = make_session(app)
    secret_marker = "fixture-upstream-jwt-must-not-escape"

    class UpstreamResponse:
        status_code = 401
        headers = {"content-type": "application/json"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def aiter_bytes(self):
            yield secret_marker.encode()

    class UpstreamClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        def stream(self, *_args, **_kwargs):
            return UpstreamResponse()

    monkeypatch.setattr(broker.httpx, "AsyncClient", UpstreamClient)
    monkeypatch.setenv("SOCIAL_APP_BROKER_UPSTREAM", "https://monitor.invalid")
    response = request(
        app, "GET", "/api/social-monitor/proxy/platforms",
        headers=auth_headers(session["capability"]),
    )
    assert response.status_code == 502
    assert response.json()["error"] == "upstream_session_expired"
    assert secret_marker not in response.text


def test_invalid_platform_bearer_remains_401_but_capability_expiry_is_410(app, monkeypatch):
    session = make_session(app)
    monkeypatch.setattr(
        broker, "_validate_platform_session",
        lambda _token: (_ for _ in ()).throw(HTTPException(status_code=401, detail="invalid platform")),
    )
    invalid = request(
        app, "GET", "/api/social-monitor/proxy/platforms",
        headers=auth_headers(session["capability"]),
    )
    assert invalid.status_code == 401

    monkeypatch.setattr(broker, "_validate_platform_session", _admin_identity)
    expired = request(
        app, "GET", "/api/social-monitor/proxy/platforms",
        headers=auth_headers("invalid-capability"),
    )
    assert expired.status_code == 410
    assert expired.json()["detail"]["error"] == "broker_capability_expired"


def test_proxy_requires_bearer_capability_and_matching_frame(app):
    session = make_session(app)
    path = "/api/social-monitor/proxy/platforms"

    assert request(app, "GET", path, headers={
        "X-Social-Monitor-Capability": session["capability"],
        "X-Social-Monitor-Frame": FRAME_ID,
    }).status_code == 401
    assert request(app, "GET", path, headers=auth_headers()).status_code == 410
    assert request(app, "GET", path, headers=auth_headers(
        session["capability"], frame_id="otherframe1234567890abcdef",
    )).status_code == 410


def test_capability_is_bound_to_current_user_and_active_jti(app, monkeypatch):
    session = make_session(app)
    monkeypatch.setattr(broker, "_validate_platform_session", _identity(99))
    mismatch_user = request(
        app, "GET", "/api/social-monitor/proxy/platforms",
        headers=auth_headers(session["capability"]),
    )
    assert mismatch_user.status_code == 410

    monkeypatch.setattr(broker, "_validate_platform_session", _admin_identity)
    monkeypatch.setattr(broker, "decode_access_token", lambda _token: {"jti": "new-jti"})
    mismatch_jti = request(
        app, "GET", "/api/social-monitor/proxy/platforms",
        headers=auth_headers(session["capability"]),
    )
    assert mismatch_jti.status_code == 410


def _identity(user_id):
    async def identity(_token):
        return {"id": user_id, "role": "admin"}
    return identity


def test_non_admin_cannot_mint_or_use_capability(app, monkeypatch):
    async def analyst(_token):
        return {"id": 73, "role": "user"}
    monkeypatch.setattr(broker, "_validate_platform_session", analyst)

    response = request(
        app, "POST", "/api/social-monitor/session", headers=auth_headers(),
    )
    assert response.status_code == 403


def test_api_allowlist_rejects_auth_user_admin_and_unknown_paths(app):
    session = make_session(app)
    headers = auth_headers(session["capability"])
    for path in ("auth/me", "auth/login", "users", "admin/users", "other/private"):
        response = request(
            app, "GET", f"/api/social-monitor/proxy/{path}", headers=headers,
        )
        assert response.status_code == 404, path


def test_expired_and_revoked_capabilities_are_rejected(app):
    session = make_session(app)
    key = broker._capability_hash(session["capability"])
    broker._sessions[key].expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    expired = request(
        app, "GET", "/api/social-monitor/proxy/platforms",
        headers=auth_headers(session["capability"]),
    )
    assert expired.status_code == 410
    assert key not in broker._sessions

    session = make_session(app)
    key = broker._capability_hash(session["capability"])
    revoked = request(
        app, "DELETE", "/api/social-monitor/session",
        headers=auth_headers(session["capability"]),
    )
    assert revoked.status_code == 200
    assert key not in broker._sessions
    assert request(
        app, "GET", "/api/social-monitor/proxy/platforms",
        headers=auth_headers(session["capability"]),
    ).status_code == 410


def test_logout_revokes_all_frame_capabilities_for_current_jti(app):
    first = make_session(app, FRAME_ID)
    second_frame = "framefixture2234567890abcdef"
    second = make_session(app, second_frame)
    assert len(broker._sessions) == 2

    response = request(
        app, "DELETE", "/api/social-monitor/session",
        headers=auth_headers(),
    )
    assert response.status_code == 200
    assert not broker._sessions
    for session, frame in ((first, FRAME_ID), (second, second_frame)):
        assert request(
            app, "GET", "/api/social-monitor/proxy/platforms",
            headers=auth_headers(session["capability"], frame_id=frame),
        ).status_code == 410


def test_proxy_bounds_request_and_response_bodies(app, monkeypatch):
    session = make_session(app)
    headers = auth_headers(session["capability"])
    monkeypatch.setattr(broker, "MAX_BODY_BYTES", 16)

    too_large = request(
        app, "GET", "/api/social-monitor/proxy/platforms",
        headers={**headers, "Content-Type": "application/octet-stream"},
        content=b"x" * 17,
    )
    assert too_large.status_code == 413

    emitted = []

    class StreamedResponse:
        status_code = 200
        headers = {"content-type": "application/json"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def aiter_bytes(self):
            for chunk in (b"123", b"45", b"unread"):
                emitted.append(chunk)
                yield chunk

    class OversizedResponseClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        def stream(self, *_args, **_kwargs):
            return StreamedResponse()

    monkeypatch.setattr(broker, "MAX_RESPONSE_BYTES", 4)
    monkeypatch.setattr(broker.httpx, "AsyncClient", OversizedResponseClient)
    monkeypatch.setenv("SOCIAL_APP_BROKER_UPSTREAM", "https://monitor.invalid")
    monkeypatch.setenv("SOCIAL_APP_BROKER_EMAIL", "offline-user")
    monkeypatch.setenv("SOCIAL_APP_BROKER_PASSWORD", "offline-secret")
    response = request(
        app, "GET", "/api/social-monitor/proxy/platforms", headers=headers,
    )
    assert response.status_code == 502
    assert emitted == [b"123", b"45"]  # bounded read stops before consuming the remaining stream


def test_same_frame_replacement_and_session_capacity(app, monkeypatch):
    old = make_session(app)
    current = make_session(app)
    assert len(broker._sessions) == 1
    assert old["capability"] != current["capability"]
    assert request(
        app, "GET", "/api/social-monitor/proxy/platforms",
        headers=auth_headers(old["capability"]),
    ).status_code == 410

    monkeypatch.setattr(broker, "MAX_ACTIVE_SESSIONS", 1)
    make_session(app, FRAME_ID)
    full = request(
        app, "POST", "/api/social-monitor/session",
        headers=auth_headers(frame_id="framefixture2234567890abcdef"),
    )
    assert full.status_code == 503


def test_traversal_auth_routes_and_unapproved_write_methods_are_rejected(app):
    session = make_session(app)
    headers = auth_headers(session["capability"])
    rejected = (
        ("GET", "auth/me"),
        ("GET", "users"),
        ("GET", "platforms/../users"),
        ("GET", "platforms/%2e%2e/users"),
        ("POST", "channels"),
    )
    for method, path in rejected:
        response = request(
            app, method, f"/api/social-monitor/proxy/{path}", headers=headers,
        )
        assert response.status_code == 404, (method, path)


def test_only_public_static_assets_get_wildcard_cors_and_svg_html_are_denied(app, monkeypatch):
    class StaticResponse:
        status_code = 200
        headers = {"content-type": "application/javascript"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def aiter_bytes(self):
            yield b"export const fixture = true"

    class StaticClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        def stream(self, *_args, **_kwargs):
            return StaticResponse()

    monkeypatch.setattr(broker.httpx, "AsyncClient", StaticClient)
    monkeypatch.setenv("SOCIAL_APP_BROKER_UPSTREAM", "https://monitor.invalid")
    js = request(app, "GET", "/api/social-monitor/assets/chunk.mjs")
    assert js.status_code == 200
    assert js.headers["access-control-allow-origin"] == "*"
    assert js.headers["x-content-type-options"] == "nosniff"
    assert "access-control-allow-origin" not in request(
        app, "GET", "/api/social-monitor/proxy/platforms",
        headers=auth_headers("not-a-capability"),
    ).headers
    assert request(app, "GET", "/api/social-monitor/assets/image.svg").status_code == 404
    assert request(app, "GET", "/api/social-monitor/assets/index.html").status_code == 404
