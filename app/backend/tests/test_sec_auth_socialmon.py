"""Offline tests: socialmon JWT pinning and fail-closed module RBAC bridge."""

import importlib
import os
import sys
import time

import jwt
import pytest
from fastapi import HTTPException

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from socialmon_backend import dependencies as deps  # noqa: E402
from socialmon_backend.services import auth_service  # noqa: E402


def test_sec_socialmon_rejects_none_algorithm_env(monkeypatch):
    monkeypatch.setenv("JWT_ALGORITHM", "none")
    mod = importlib.reload(auth_service)
    try:
        assert mod.JWT_ALGORITHM == "HS256"
    finally:
        monkeypatch.delenv("JWT_ALGORITHM")
        importlib.reload(auth_service)


def test_sec_socialmon_token_without_exp_rejected(monkeypatch):
    monkeypatch.setenv("JWT_SECRET_KEY", "k" * 40)
    forever = jwt.encode({"sub": "1"}, "k" * 40, algorithm="HS256")
    assert auth_service.decode_access_token(forever) is None
    ok = jwt.encode({"sub": "1", "exp": int(time.time()) + 60}, "k" * 40, algorithm="HS256")
    assert auth_service.decode_access_token(ok)["sub"] == "1"
    none_tok = jwt.encode({"sub": "1", "exp": int(time.time()) + 60}, None, algorithm="none")
    assert auth_service.decode_access_token(none_tok) is None


def _bridge(monkeypatch, row, allowed):
    import auth.security as sec
    import auth.user_store as ustore

    class Store:
        def get_by_id(self, uid):
            return row

        def is_user_module_allowed(self, uid, role, key):
            if isinstance(allowed, Exception):
                raise allowed
            return allowed

        def get_user_allowed_modules(self, *a):
            raise AssertionError("fail-open helper must not be used")

    monkeypatch.setattr(sec, "decode_access_token", lambda t: {"sub": "5"})
    monkeypatch.setattr(ustore, "user_store", Store())


USER = {"id": 5, "username": "u", "full_name": "U", "role": "user", "is_active": True}


def test_sec_socialmon_module_lookup_failure_is_503_not_grant(monkeypatch):
    _bridge(monkeypatch, USER, RuntimeError("db down"))
    with pytest.raises(HTTPException) as e:
        deps._platform_user("tok")
    assert e.value.status_code == 503


def test_sec_socialmon_denied_module_blocks_user(monkeypatch):
    _bridge(monkeypatch, USER, False)
    u = deps._platform_user("tok")
    with pytest.raises(HTTPException) as e:
        deps.require_module_access(u)
    assert e.value.status_code == 403


def test_sec_socialmon_allowed_user_and_admin_pass(monkeypatch):
    _bridge(monkeypatch, USER, True)
    assert deps.require_module_access(deps._platform_user("tok"))["id"] == 5
    _bridge(monkeypatch, {**USER, "role": "admin"}, RuntimeError("never asked for admin"))
    assert deps.require_module_access(deps._platform_user("tok"))["role"] == "admin"
