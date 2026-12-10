"""Login must never change an account on a failed attempt, and repeated failures must be throttled. Offline."""

import asyncio
import os
import sys

import pytest
from fastapi import HTTPException

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from auth import security  # noqa: E402
from auth.login_throttle import LoginThrottle, Throttled, client_ip, login_throttle  # noqa: E402
from news_backend.routers import auth as auth_router  # noqa: E402
from news_backend.schemas.auth import LoginRequest  # noqa: E402

CORRECT = "correct horse battery"


class _Client:
    host = "172.19.0.5"          # the nginx container


class _Req:
    client = _Client()

    def __init__(self, real_ip="203.0.113.9"):
        self.headers = {"x-real-ip": real_ip, "user-agent": "pytest"}


def _user(active=True):
    return {
        "id": 7, "username": "alice", "full_name": "Alice", "email": "a@example.org", "phone": "", "role": "user",
        "is_active": active, "created_at": "2026-01-01", "updated_at": "2026-01-01",
        "password_hash": security.hash_password(CORRECT),
    }


@pytest.fixture
def world(monkeypatch):
    calls = {"set_password": [], "record_login": [], "update": [], "tokens": []}
    state = {"user": _user()}

    monkeypatch.setattr(auth_router, "require_auth_ready", lambda: None)
    monkeypatch.setattr(auth_router.user_store, "get_by_username", lambda name: state["user"] if name == "alice" else None)
    monkeypatch.setattr(auth_router.user_store, "set_password", lambda *a, **k: calls["set_password"].append(a))
    monkeypatch.setattr(auth_router.user_store, "update", lambda *a, **k: calls["update"].append((a, k)))
    monkeypatch.setattr(auth_router.user_store, "record_login", lambda *a, **k: calls["record_login"].append(a) or 1)
    monkeypatch.setattr(auth_router.user_store, "get_user_allowed_modules", lambda *a, **k: [])
    monkeypatch.setattr(auth_router, "create_access_token", lambda **k: calls["tokens"].append(k) or ("tok", 3600))
    monkeypatch.setattr(auth_router, "decode_access_token", lambda t: {"jti": "j"})
    monkeypatch.setattr(auth_router.session_store, "record_login", lambda **k: None)
    login_throttle.reset()
    yield calls, state
    login_throttle.reset()


def _login(username, password, ip="203.0.113.9"):
    return asyncio.run(auth_router.login(LoginRequest(username=username, password=password), _Req(ip)))


@pytest.mark.parametrize("attempt", ["x", "1234", "wrong-but-long-enough", "correct horse batterY", CORRECT + " "])
def test_wrong_password_is_401_and_changes_nothing(world, attempt):
    calls, _ = world
    with pytest.raises(HTTPException) as err:
        _login("alice", attempt)
    assert err.value.status_code == 401
    assert calls["set_password"] == [] and calls["update"] == [] and calls["record_login"] == [] and calls["tokens"] == []


@pytest.mark.parametrize("name", ["nobody", "ALICE ", "al ice"])
def test_unknown_username_is_401(world, name):
    calls, _ = world
    with pytest.raises(HTTPException) as err:
        _login(name, "whatever-password")
    assert err.value.status_code == 401 and calls["set_password"] == []


def test_correct_password_logs_in_without_touching_the_password(world):
    calls, _ = world
    response = _login("alice", CORRECT)
    assert response.access_token == "tok" and calls["set_password"] == []


def test_disabled_account_with_wrong_password_is_401_not_403(world):
    _, state = world
    state["user"] = _user(active=False)
    with pytest.raises(HTTPException) as err:
        _login("alice", "wrong-password-here")
    assert err.value.status_code == 401


def test_disabled_account_with_right_password_is_403(world):
    _, state = world
    state["user"] = _user(active=False)
    with pytest.raises(HTTPException) as err:
        _login("alice", CORRECT)
    assert err.value.status_code == 403


def test_repeated_failures_are_throttled_with_429_and_retry_after(world):
    for _ in range(login_throttle.per_user_ip):
        with pytest.raises(HTTPException) as err:
            _login("alice", "wrong-password-here")
        assert err.value.status_code == 401
    with pytest.raises(HTTPException) as blocked:
        _login("alice", CORRECT)                                  # even the right password waits out the lock
    assert blocked.value.status_code == 429 and int(blocked.value.headers["Retry-After"]) >= 1


def test_a_stranger_cannot_lock_the_real_owner_out(world):
    for _ in range(login_throttle.per_user_ip):
        with pytest.raises(HTTPException):
            _login("alice", "guess-guess-guess", ip="198.51.100.77")      # attacker's address
    assert _login("alice", CORRECT, ip="203.0.113.9").access_token == "tok"   # the owner, from their own address


def test_success_clears_the_persons_counter(world):
    for _ in range(login_throttle.per_user_ip - 1):
        with pytest.raises(HTTPException):
            _login("alice", "wrong-password-here")
    assert _login("alice", CORRECT).access_token == "tok"
    for _ in range(login_throttle.per_user_ip - 1):
        with pytest.raises(HTTPException) as err:
            _login("alice", "wrong-password-here")
        assert err.value.status_code == 401


# --- the throttle itself -------------------------------------------------------------------------------------------
class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


def test_window_expires_and_limits_apply_per_key():
    clock = Clock()
    throttle = LoginThrottle(per_user_ip=3, per_ip=50, per_user=50, window_seconds=60, clock=clock)
    for _ in range(3):
        throttle.failure("bob", "1.1.1.1")
    with pytest.raises(Throttled) as err:
        throttle.check("bob", "1.1.1.1")
    assert 1 <= err.value.retry_after <= 61
    throttle.check("bob", "2.2.2.2")                 # another address is unaffected
    throttle.check("carol", "1.1.1.1")               # another account from that address is unaffected
    clock.now += 61
    throttle.check("bob", "1.1.1.1")                 # window passed


def test_per_ip_limit_stops_credential_stuffing():
    throttle = LoginThrottle(per_user_ip=100, per_ip=5, per_user=100, window_seconds=60, clock=Clock())
    for i in range(5):
        throttle.failure(f"user{i}", "9.9.9.9")
    with pytest.raises(Throttled):
        throttle.check("someone-new", "9.9.9.9")


def test_tables_stay_bounded():
    throttle = LoginThrottle(per_user_ip=3, window_seconds=60, max_keys=50, clock=Clock())
    for i in range(500):
        throttle.failure(f"u{i}", f"10.0.{i // 250}.{i % 250}")
    assert len(throttle._events) < 400


def test_client_ip_trusts_x_real_ip_only_from_the_private_proxy():
    assert client_ip("172.19.0.5", "203.0.113.9") == "203.0.113.9"      # behind nginx
    assert client_ip("203.0.113.50", "198.51.100.1") == "203.0.113.50"   # a direct caller (documentation range is NOT a proxy) cannot spoof it
    assert client_ip("8.8.8.8", "198.51.100.1") == "8.8.8.8"
    assert client_ip("192.168.1.10", "198.51.100.1") == "198.51.100.1"   # an internal proxy may set it
    assert client_ip("::1", "198.51.100.1") == "198.51.100.1"
    assert client_ip("172.19.0.5", "not-an-ip") == "172.19.0.5"
    assert client_ip(None, "") == "unknown"


def test_http_exception_handler_keeps_route_headers():
    """A 429's Retry-After must reach the client (the handler used to rebuild the response without headers)."""
    from news_backend import main as news_main

    exc = HTTPException(status_code=429, detail={"error": "too_many_requests", "detail": "slow down"}, headers={"Retry-After": "42"})
    response = asyncio.run(news_main.handle_http_exception(None, exc))
    assert response.status_code == 429 and response.headers["retry-after"] == "42"
