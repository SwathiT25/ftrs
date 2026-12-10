"""SSO provider endpoints: off by default, one-time code, PKCE, exact redirect, fresh account check."""
from __future__ import annotations

import base64
import hashlib
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from auth.deps import get_current_user
from news_backend.routers import sso

SECRET = "s" * 40
REDIRECT = "http://geoint.test/fortress/access/sso/callback"
VERIFIER = "v" * 50
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
STATE = "state-state-state-1234"
ACCOUNT = {"id": 7, "username": "asha", "full_name": "Asha K", "email": "a@x.org", "role": "user", "is_active": True}


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("SNSF_SSO_GEOINT_SECRET", SECRET)
    monkeypatch.setenv("SNSF_SSO_GEOINT_REDIRECT_URIS", REDIRECT)
    sso._codes.clear()
    sso._redeem_failures.clear()
    sso._check_calls.clear()
    app = FastAPI()
    app.include_router(sso.router)
    app.dependency_overrides[get_current_user] = lambda: dict(ACCOUNT)
    state = {"user": dict(ACCOUNT), "active": True}
    monkeypatch.setattr(sso.session_store, "is_session_active", lambda jti: state["active"])
    monkeypatch.setattr(sso, "decode_access_token", lambda t: {"jti": "jti-1"})
    monkeypatch.setattr(sso.user_store, "list_users", lambda: [dict(ACCOUNT), {**ACCOUNT, "id": 8, "username": "boss", "is_active": False, "password_hash": "x"}])
    monkeypatch.setattr(sso.user_store, "get_by_id", lambda uid: state["user"])
    c = TestClient(app)
    c.state = state
    return c


def _code(c, **over):
    body = {"client_id": "geoint", "redirect_uri": REDIRECT, "state": STATE, "code_challenge": CHALLENGE, **over}
    return c.post("/api/auth/sso/code", json=body, headers={"Authorization": "Bearer t"})


def _redeem(c, code, **over):
    body = {"client_id": "geoint", "code": code, "code_verifier": VERIFIER, "redirect_uri": REDIRECT, **over}
    return c.post("/api/auth/sso/redeem", json=body, headers={"X-SSO-Client-Secret": over.pop("secret", SECRET)})


def _extract(resp):
    from urllib.parse import parse_qs, urlparse
    q = parse_qs(urlparse(resp.json()["redirect_to"]).query)
    return q["code"][0], q["state"][0]


def test_off_unless_configured(monkeypatch):
    monkeypatch.delenv("SNSF_SSO_GEOINT_SECRET", raising=False)
    app = FastAPI(); app.include_router(sso.router)
    app.dependency_overrides[get_current_user] = lambda: dict(ACCOUNT)
    c = TestClient(app)
    assert _code(c).status_code == 404
    assert c.post("/api/auth/sso/redeem", json={"client_id": "geoint", "code": "x", "code_verifier": VERIFIER, "redirect_uri": REDIRECT}).status_code == 404


def test_short_secret_keeps_it_off(monkeypatch):
    monkeypatch.setenv("SNSF_SSO_GEOINT_SECRET", "short")
    monkeypatch.setenv("SNSF_SSO_GEOINT_REDIRECT_URIS", REDIRECT)
    app = FastAPI(); app.include_router(sso.router)
    app.dependency_overrides[get_current_user] = lambda: dict(ACCOUNT)
    assert _code(TestClient(app)).status_code == 404


def test_happy_path_returns_identity_and_state(client):
    code, state = _extract(_code(client))
    assert state == STATE
    r = _redeem(client, code)
    assert r.status_code == 200 and r.json()["user"] == {**ACCOUNT}


def test_code_is_single_use(client):
    code, _ = _extract(_code(client))
    assert _redeem(client, code).status_code == 200
    assert _redeem(client, code).status_code == 400


def test_wrong_verifier_burns_the_code(client):
    code, _ = _extract(_code(client))
    assert _redeem(client, code, code_verifier="w" * 50).status_code == 400
    assert _redeem(client, code).status_code == 400


def test_redirect_must_match_exactly(client):
    assert _code(client, redirect_uri=REDIRECT + "/x").status_code == 400
    assert _code(client, redirect_uri="http://evil.test/cb").status_code == 400
    code, _ = _extract(_code(client))
    assert _redeem(client, code, redirect_uri="http://evil.test/cb").status_code == 400


def test_wrong_client_secret_is_refused_and_does_not_consume_the_code(client):
    code, _ = _extract(_code(client))
    r = client.post("/api/auth/sso/redeem", json={"client_id": "geoint", "code": code, "code_verifier": VERIFIER, "redirect_uri": REDIRECT},
                    headers={"X-SSO-Client-Secret": "x" * 40})
    assert r.status_code == 401
    assert _redeem(client, code).status_code == 200


def test_expired_code(client, monkeypatch):
    code, _ = _extract(_code(client))
    sso._codes[code]["exp"] = time.monotonic() - 1
    assert _redeem(client, code).status_code == 400


def test_disabled_account_is_refused_at_redeem(client):
    code, _ = _extract(_code(client))
    client.state["user"] = {**ACCOUNT, "is_active": False}
    assert _redeem(client, code).status_code == 400


def test_code_needs_a_signed_in_person(monkeypatch):
    monkeypatch.setenv("SNSF_SSO_GEOINT_SECRET", SECRET)
    monkeypatch.setenv("SNSF_SSO_GEOINT_REDIRECT_URIS", REDIRECT)
    app = FastAPI(); app.include_router(sso.router)
    r = TestClient(app).post("/api/auth/sso/code", json={"client_id": "geoint", "redirect_uri": REDIRECT, "state": STATE, "code_challenge": CHALLENGE})
    assert r.status_code in (401, 503)


def test_session_check_reports_ended_sessions_and_disabled_accounts(client):
    H = {"X-SSO-Client-Secret": SECRET}
    body = {"sessions": [{"jti": "j1", "user_id": 7}]}
    assert client.post("/api/auth/sso/sessions/check", json=body, headers=H).json() == {"closed": []}
    client.state["active"] = False                                    # signed out of SNSF
    assert client.post("/api/auth/sso/sessions/check", json=body, headers=H).json() == {"closed": ["j1"]}
    client.state["active"] = True
    client.state["user"] = {**ACCOUNT, "is_active": False}            # account disabled
    assert client.post("/api/auth/sso/sessions/check", json=body, headers=H).json() == {"closed": ["j1"]}
    client.state["user"] = None                                       # account deleted
    assert client.post("/api/auth/sso/sessions/check", json=body, headers=H).json() == {"closed": ["j1"]}


def test_session_check_and_users_need_the_client_secret(client):
    assert client.post("/api/auth/sso/sessions/check", json={"sessions": []}, headers={"X-SSO-Client-Secret": "x" * 40}).status_code == 401
    assert client.get("/api/auth/sso/users").status_code == 401


def test_users_lists_everyone_without_credentials(client):
    r = client.get("/api/auth/sso/users", headers={"X-SSO-Client-Secret": SECRET})
    users = r.json()["users"]
    assert [u["username"] for u in users] == ["asha", "boss"] and users[1]["is_active"] is False
    assert all(set(u) == {"id", "username", "full_name", "email", "role", "is_active"} for u in users)


def test_redeem_returns_the_snsf_session_id(client, monkeypatch):
    monkeypatch.setattr(sso, "decode_access_token", lambda t: {"jti": "jti-123"})
    r = _code(client)
    code, _ = _extract(r)
    assert _redeem(client, code).json()["session"] == {"id": "jti-123"}


def test_a_closed_snsf_session_cannot_start_a_geoint_session(client):
    client.state["active"] = False                                    # signed out of SNSF; the stateless token is still "valid"
    r = _code(client)
    assert r.status_code == 401 and r.json()["detail"]["error"] == "session_ended"


def test_signing_out_within_the_codes_lifetime_voids_it(client):
    code, _ = _extract(_code(client))
    client.state["active"] = False
    assert _redeem(client, code).status_code == 400


def test_only_the_geoint_address_is_needed_and_only_its_callback_is_accepted(monkeypatch):
    monkeypatch.setenv("SNSF_SSO_GEOINT_SECRET", SECRET)
    monkeypatch.delenv("SNSF_SSO_GEOINT_REDIRECT_URIS", raising=False)
    monkeypatch.setenv("SNSF_SSO_GEOINT_URL", "https://geoint.example.org:9000/some/page/")
    ok = lambda u: sso._redirect_allowed(u, *sso._config()[1:])
    assert ok("https://geoint.example.org:9000/fortress/access/sso/callback")
    assert ok("https://geoint.example.org:9000/access/sso/callback")
    assert not ok("http://geoint.example.org:9000/fortress/access/sso/callback")        # other scheme
    assert not ok("https://geoint.example.org:9001/fortress/access/sso/callback")       # other port
    assert not ok("https://evil.example.org:9000/fortress/access/sso/callback")         # other host
    assert not ok("https://geoint.example.org:9000/fortress/access/sso/callback?x=1")   # query
    assert not ok("https://geoint.example.org:9000/a/b/access/sso/callback")            # not the callback shape
    assert not ok("https://geoint.example.org:9000/other")


def test_no_secret_needed_the_geoint_address_alone_turns_it_on(monkeypatch):
    monkeypatch.delenv("SNSF_SSO_GEOINT_SECRET", raising=False)
    monkeypatch.setenv("SNSF_SSO_GEOINT_URL", "https://geoint.example.org")
    cfg = sso._config()
    assert cfg is not None and cfg[0] == "" and cfg[2] == "https://geoint.example.org"


def test_a_secret_that_is_set_but_too_short_keeps_it_off(monkeypatch):
    monkeypatch.setenv("SNSF_SSO_GEOINT_SECRET", "short")
    monkeypatch.setenv("SNSF_SSO_GEOINT_URL", "https://geoint.example.org")
    assert sso._config() is None


def test_without_a_secret_pkce_alone_protects_the_exchange(client, monkeypatch):
    monkeypatch.delenv("SNSF_SSO_GEOINT_SECRET", raising=False)
    monkeypatch.setenv("SNSF_SSO_GEOINT_URL", "http://geoint.test")
    code, _ = _extract(_code(client))
    body = {"client_id": "geoint", "code": code, "code_verifier": "w" * 50, "redirect_uri": REDIRECT}
    assert client.post("/api/auth/sso/redeem", json=body).status_code == 400               # wrong verifier: refused (and the code is burnt)
    code, _ = _extract(_code(client))
    ok = {**body, "code": code, "code_verifier": VERIFIER}
    assert client.post("/api/auth/sso/redeem", json=ok).status_code == 200                  # right verifier, no secret


def test_without_a_secret_the_session_check_works_on_the_sign_in_id_and_listing_is_closed(client, monkeypatch):
    monkeypatch.delenv("SNSF_SSO_GEOINT_SECRET", raising=False)
    monkeypatch.setenv("SNSF_SSO_GEOINT_URL", "http://geoint.test")
    assert client.post("/api/auth/sso/sessions/check", json={"sessions": [{"jti": "j1"}]}).json() == {"closed": []}
    client.state["active"] = False
    assert client.post("/api/auth/sso/sessions/check", json={"sessions": [{"jti": "j1"}]}).json() == {"closed": ["j1"]}
    assert client.get("/api/auth/sso/users").status_code == 404
