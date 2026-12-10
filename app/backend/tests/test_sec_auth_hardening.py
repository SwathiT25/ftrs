"""Offline tests for the auth/session-layer hardening. Fake pool and cursors only."""

import asyncio
import os
import sys

import pytest
from fastapi import HTTPException

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from auth import user_store as us  # noqa: E402
from news_backend.routers import auth as auth_router  # noqa: E402
from news_backend.routers import users as users_router  # noqa: E402


class FakeCursor:
    """Records SQL; `rules` maps a SQL substring to a list of rows (fetchone pops one)."""

    def __init__(self, rules=None):
        self.sql = []
        self.rules = rules or {}
        self._last = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.sql.append((sql, params))
        self._last = None
        for frag, rows in self.rules.items():
            if frag in sql:
                self._last = rows
                break

    def fetchone(self):
        if self._last:
            return self._last.pop(0) if len(self._last) > 1 else self._last[0]
        return None


class FakeConn:
    def __init__(self, cur):
        self.cur = cur
        self.commits = 0

    def cursor(self, **kw):
        return self.cur

    def commit(self):
        self.commits += 1


@pytest.fixture
def store(monkeypatch):
    def install(cur):
        conn = FakeConn(cur)
        monkeypatch.setattr(us, "_get_pool", lambda: object())
        monkeypatch.setattr(us, "_acquire", lambda pool: conn)
        monkeypatch.setattr(us, "_release", lambda pool, c: None)
        monkeypatch.setattr(us, "_safe_rollback", lambda c: None)
        return conn

    return install


# --- login lookup ambiguity -------------------------------------------------

def test_sec_get_by_username_orders_exact_username_first(store):
    cur = FakeCursor()
    store(cur)
    us.user_store.get_by_username("Alice@Corp.com")
    sql, params = cur.sql[0]
    assert "lower(full_name)" not in sql
    assert "ORDER BY (lower(username) = %s) DESC, id ASC LIMIT 1" in sql
    assert params == ("alice@corp.com",) * 3


# --- identifier collisions --------------------------------------------------

def test_sec_create_rejects_username_equal_to_existing_email(store):
    cur = FakeCursor({"lower(email) = %s": [{"x": 1}]})
    store(cur)
    with pytest.raises(us.DuplicateUsernameError):
        us.user_store.create(username="victim@corp.com", password="longenough1", email="a@b.co")
    assert not any("INSERT INTO app_users" in s for s, _ in cur.sql)


def test_sec_create_rejects_email_equal_to_existing_username(store):
    cur = FakeCursor({"lower(username) = %s": [{"x": 1}]})
    store(cur)
    with pytest.raises(ValueError, match="already in use"):
        us.user_store.create(username="mallory", password="longenough1", email="admin@corp.com")
    assert not any("INSERT INTO app_users" in s for s, _ in cur.sql)


def test_sec_update_email_collision_checked(store):
    cur = FakeCursor({"lower(username) = %s": [{"x": 1}]})
    store(cur)
    with pytest.raises(ValueError):
        us.user_store.update(5, email="boss")  # no '@' -> invalid first
    with pytest.raises(ValueError, match="already in use"):
        us.user_store.update(5, email="boss@corp.com")
    assert not any(s.startswith("UPDATE app_users") for s, _ in cur.sql)


# --- OTP single use ---------------------------------------------------------

def test_sec_otp_consume_retires_all_unused_codes(store):
    good = us.hash_password("123456")
    cur = FakeCursor({"SELECT id, otp_hash": [{"id": 9, "otp_hash": good, "attempts": 0}]})
    conn = store(cur)
    assert us.user_store.verify_and_consume_password_reset_otp(3, "123456") is True
    upd = [s for s, _ in cur.sql if s.startswith("UPDATE password_reset_otps")]
    assert upd and "WHERE user_id = %s AND used_at IS NULL" in upd[0]
    assert conn.commits == 1


def test_sec_otp_wrong_code_counts_attempt_and_fails(store):
    cur = FakeCursor({"SELECT id, otp_hash": [{"id": 9, "otp_hash": us.hash_password("111111"), "attempts": 0}]})
    store(cur)
    assert us.user_store.verify_and_consume_password_reset_otp(3, "222222") is False
    assert any("attempts = attempts + 1" in s for s, _ in cur.sql)


def test_sec_otp_locked_after_max_attempts(store):
    cur = FakeCursor({"SELECT id, otp_hash": [{"id": 9, "otp_hash": us.hash_password("111111"), "attempts": us.OTP_MAX_ATTEMPTS}]})
    store(cur)
    assert us.user_store.verify_and_consume_password_reset_otp(3, "111111") is False


def test_sec_new_otp_retires_older_unused(store):
    cur = FakeCursor()
    store(cur)
    otp = us.user_store.create_password_reset_otp(3)
    assert len(otp) == 6 and otp.isdigit()
    sqls = [s for s, _ in cur.sql]
    retire = next(i for i, s in enumerate(sqls) if s.startswith("UPDATE password_reset_otps"))
    insert = next(i for i, s in enumerate(sqls) if s.startswith("INSERT INTO password_reset_otps"))
    assert retire < insert


# --- change-password uses id-based hash -------------------------------------

def _run(coro):
    return asyncio.run(coro)


def test_sec_change_password_verifies_hash_of_caller_id(monkeypatch):
    seen = {}

    class Fake:
        def get_password_hash(self, uid):
            seen["uid"] = uid
            return us.hash_password("correct-horse")

        def get_by_username(self, *_):
            raise AssertionError("must not look up by username/email")

        def set_password(self, uid, pw):
            seen["set"] = (uid, pw)

    async def tt(fn, *a, **k):
        return fn(*a, **k)

    monkeypatch.setattr(auth_router, "user_store", Fake())
    monkeypatch.setattr(auth_router.asyncio, "to_thread", tt)
    req = auth_router.ChangePasswordRequest(current_password="correct-horse", new_password="new-password-1")
    _run(auth_router.change_password(req, {"id": 4, "username": "x@y.z"}))
    assert seen == {"uid": 4, "set": (4, "new-password-1")}
    bad = auth_router.ChangePasswordRequest(current_password="wrong-pass", new_password="new-password-1")
    with pytest.raises(HTTPException) as e:
        _run(auth_router.change_password(bad, {"id": 4, "username": "x@y.z"}))
    assert e.value.status_code == 401


# --- change-request payload -------------------------------------------------

@pytest.mark.parametrize("payload", [
    {"new_password": "hunter2hunter2"},
    {"profile": {"Password": "x"}},
    {"a": [{"api_token": "x"}]},
    ["not", "a", "dict"],
    "string",
    {"blob": "x" * 9000},
])
def test_sec_change_request_rejects_bad_payloads(payload):
    with pytest.raises(HTTPException) as e:
        auth_router._validate_change_payload(payload)
    assert e.value.status_code in (400, 413)


def test_sec_change_request_accepts_legitimate_payloads():
    auth_router._validate_change_payload({"full_name": "A B", "email": "a@b.co"})
    auth_router._validate_change_payload({"module_key": "s2-grid", "enable": True})
    auth_router._validate_change_payload({"alert_codes": [1, 2], "email_alerts": True, "sms_alerts": False})


def test_sec_module_access_approval_rejects_unknown_module(store):
    req = {"id": 1, "user_id": 2, "request_type": "module_access",
           "payload": {"module_key": "../evil", "enable": True}, "status": "pending"}
    cur = FakeCursor({"FROM user_change_requests WHERE id": [req]})
    store(cur)
    with pytest.raises(ValueError, match="unknown module_key"):
        us.user_store.approve_change_request(1)
    assert not any("INSERT INTO user_module_permissions" in s for s, _ in cur.sql)


# --- bootstrap admin --------------------------------------------------------

@pytest.mark.parametrize("pw", ["admin123", "Password123!", "aaaaaaaaaaaa", "admin-user"])
def test_sec_bootstrap_rejects_weak_password(pw):
    with pytest.raises(ValueError, match="too weak"):
        us._reject_weak_bootstrap_password(pw, "admin-user")


def test_sec_bootstrap_accepts_strong_and_never_overwrites_existing(monkeypatch):
    us._reject_weak_bootstrap_password("v7!Kq-92xLmP_w4Z", "admin-user")

    class A:
        bootstrap_admin_username = "admin-user"
        bootstrap_admin_password = "admin123"  # weak, but account exists -> untouched, no raise

        def has_bootstrap_admin(self):
            return True

    class S:
        def get_by_username(self, u):
            return {"id": 1}

        def set_password(self, *a):
            raise AssertionError("overwrote existing admin")

    monkeypatch.setattr(us, "AUTH", A())
    monkeypatch.setattr(us, "user_store", S())
    assert us.seed_bootstrap_admin() == "exists"


# --- admin router -----------------------------------------------------------

def test_sec_users_router_is_admin_gated_and_notes_sanitised():
    deps = [d.dependency for d in users_router.router.dependencies]
    assert users_router.require_admin in deps
    assert users_router._notes({"admin_notes": {"x": 1}}) == ""
    assert users_router._notes({"admin_notes": "y" * 5000}) == "y" * 2000
    assert users_router._notes(None) == ""


def test_sec_audit_logs_limit_is_bounded():
    import inspect
    default = inspect.signature(users_router.get_audit_logs).parameters["limit"].default
    metas = {type(m).__name__: m for m in default.metadata}
    assert metas["Ge"].ge == 1 and metas["Le"].le == 1000


def test_sec_every_user_admin_route_requires_admin():
    for r in users_router.router.routes:
        assert users_router.require_admin in [d.dependency for d in users_router.router.dependencies], r.path
