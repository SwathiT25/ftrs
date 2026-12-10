"""SNSF sign-in, production mode: SP-initiated, state + PKCE in a signed cookie, one-time code redeemed server-to-server."""
from __future__ import annotations

import base64
import hashlib
from urllib.parse import parse_qs, urlparse

import pytest

from geoint.access.errors import InvalidCredentials, NotFound, PermissionDenied, TooManyAttempts
from geoint.access.sso import SnsfIdentity, SsoSettings, SsoUnavailable

from .conftest import sat_account

IP = "203.0.113.9"
REDIRECT = "http://geoint.test/fortress/access/sso/callback"
SECRET = "c" * 40


class FakeProvider:
    """Plays SNSF: issues codes bound to the PKCE challenge, redeems each once."""

    def __init__(self):
        self.codes = {}
        self.down = False
        self.account = SnsfIdentity(7, "asha", "a@x.org", "Asha K", "user", True)
        self.open_jtis = set()
        self.accounts = []
        self.unreachable = False
        self.on_add = None

    def issue(self, authorize_url, identity=None):
        q = {k: v[0] for k, v in parse_qs(urlparse(authorize_url).query).items()}
        assert q["client_id"] == "geoint" and q["redirect_uri"] == REDIRECT
        code = "code-" + hashlib.sha1(authorize_url.encode()).hexdigest()
        self.codes[code] = (q["code_challenge"], identity or self.account)
        return code, q["state"]

    def redeem(self, code, verifier, redirect_uri):
        if self.down:
            raise SsoUnavailable("down")
        entry = self.codes.pop(code, None)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        if not entry or entry[0] != challenge or redirect_uri != REDIRECT:
            raise InvalidCredentials("bad")
        ident = entry[1]
        if self.on_add:
            self.on_add(ident)
        jti = "jti-" + code
        self.open_jtis.add(jti)
        return SnsfIdentity(ident.snsf_user_id, ident.username, ident.email, ident.full_name, ident.role, ident.active, jti)

    def closed_sessions(self, refs):
        if self.unreachable:
            raise SsoUnavailable("down")
        return {j for j, _u in refs if j not in self.open_jtis}

    def list_accounts(self):
        if self.unreachable:
            raise SsoUnavailable("down")
        return list(self.accounts)


@pytest.fixture()
def prod(svc):
    svc.sso_settings = SsoSettings("production", "http://snsf.test", 8.0, "http://geoint.test", SECRET, "http://snsf.test")
    p = FakeProvider()
    svc.sso_client = p
    p.on_add = lambda ident: sat_account(svc, ident)
    sat_account(svc, p.account)
    return p


def _begin(svc, prod):
    url, cookie = svc.sso_begin(REDIRECT)
    code, state = prod.issue(url)
    return code, state, cookie


def test_start_points_at_snsf_with_pkce_and_state(svc, prod):
    url, cookie = svc.sso_begin(REDIRECT)
    p = urlparse(url)
    q = parse_qs(p.query)
    assert f"{p.scheme}://{p.netloc}{p.path}" == "http://snsf.test/sso/authorize"
    assert q["client_id"] == ["geoint"] and len(q["code_challenge"][0]) == 43 and len(q["state"][0]) >= 16
    assert "verifier" not in url and "." in cookie


def test_full_flow_pending_then_approved(svc, prod, admin):
    code, state, cookie = _begin(svc, prod)
    with pytest.raises(PermissionDenied) as e:
        svc.sso_finish(code, state, cookie, REDIRECT, ip=IP)
    assert e.value.code == "pending_approval"
    svc.sso_decide(admin, svc.list_snsf_links()[0]["user_id"], approve=True, role_ids=["watchstander"], ip=IP)
    code, state, cookie = _begin(svc, prod)
    out = svc.sso_finish(code, state, cookie, REDIRECT, ip=IP)
    assert out.status == "ok"
    assert svc.authenticate_session(out.session_token, ip=IP).roles == frozenset({"watchstander"})


def _approved(svc, prod, admin):
    code, state, cookie = _begin(svc, prod)
    with pytest.raises(PermissionDenied):
        svc.sso_finish(code, state, cookie, REDIRECT, ip=IP)
    svc.sso_decide(admin, svc.list_snsf_links()[0]["user_id"], approve=True, role_ids=["watchstander"], ip=IP)


def test_state_mismatch_is_refused(svc, prod, admin):
    _approved(svc, prod, admin)
    code, _state, cookie = _begin(svc, prod)
    with pytest.raises(InvalidCredentials):
        svc.sso_finish(code, "attacker-chosen-state", cookie, REDIRECT, ip=IP)


def test_cookie_from_another_attempt_or_forged_is_refused(svc, prod, admin):
    _approved(svc, prod, admin)
    code, state, cookie = _begin(svc, prod)
    _c2, _s2, other_cookie = _begin(svc, prod)
    with pytest.raises(InvalidCredentials):
        svc.sso_finish(code, state, other_cookie, REDIRECT, ip=IP)          # wrong verifier/state pair
    payload, sig = cookie.rsplit(".", 1)
    with pytest.raises(InvalidCredentials):
        svc.sso_finish(code, state, payload + "." + "0" * len(sig), REDIRECT, ip=IP)
    with pytest.raises(InvalidCredentials):
        svc.sso_finish(code, state, "", REDIRECT, ip=IP)


def test_code_cannot_be_replayed(svc, prod, admin):
    _approved(svc, prod, admin)
    code, state, cookie = _begin(svc, prod)
    assert svc.sso_finish(code, state, cookie, REDIRECT, ip=IP).status == "ok"
    with pytest.raises(InvalidCredentials):
        svc.sso_finish(code, state, cookie, REDIRECT, ip=IP)


def test_attempt_expires(svc, prod, admin, clock):
    _approved(svc, prod, admin)
    code, state, cookie = _begin(svc, prod)
    clock.advance(minutes=11)
    with pytest.raises(InvalidCredentials):
        svc.sso_finish(code, state, cookie, REDIRECT, ip=IP)


def test_snsf_down_fails_closed(svc, prod, admin):
    _approved(svc, prod, admin)
    code, state, cookie = _begin(svc, prod)
    prod.down = True
    with pytest.raises(SsoUnavailable):
        svc.sso_finish(code, state, cookie, REDIRECT, ip=IP)


def test_callback_flood_is_throttled(svc, prod):
    for _ in range(5):
        with pytest.raises(InvalidCredentials):
            svc.sso_finish("x", "y", "", REDIRECT, ip=IP)
    with pytest.raises(TooManyAttempts):
        svc.sso_finish("x", "y", "", REDIRECT, ip=IP)
    with pytest.raises(InvalidCredentials):          # someone else is not locked out by this caller
        svc.sso_finish("x", "y", "", REDIRECT, ip="198.51.100.4")


def test_modes_do_not_cross(svc, prod):
    with pytest.raises(NotFound):
        svc.sso_login("asha", "pw", ip=IP)                                    # no password box in production
    svc.sso_settings = SsoSettings("development", "http://snsf.test")
    with pytest.raises(NotFound):
        svc.sso_begin(REDIRECT)


def test_production_needs_nothing_but_the_snsf_address(monkeypatch):
    base = {"GEOINT_SSO_MODE": "production", "GEOINT_SSO_SNSF_URL": "http://s:1"}
    s = SsoSettings.from_env(base)                                    # no secret, no own address, no role, no database: all optional
    assert s.client_secret == "" and s.public_url == "" and s.auto_role == "watchstander" and s.sat_db_dsn == ""
    assert s.snsf_public_url == "http://s:1" and s.app_url == "http://s:1/satellite-imagery"
    with pytest.raises(ValueError):
        SsoSettings.from_env({**base, "GEOINT_SSO_CLIENT_SECRET": "short"})                # a secret, if given, must be strong
    s = SsoSettings.from_env({**base, "GEOINT_SSO_CLIENT_SECRET": SECRET, "GEOINT_SSO_SNSF_PUBLIC_URL": "https://portal.example.org/",
                              "GEOINT_SSO_SNSF_APP_PATH": "/sat", "GEOINT_SSO_PUBLIC_URL": "http://g:2/"})
    assert s.client_secret == SECRET and s.app_url == "https://portal.example.org/sat" and s.public_url == "http://g:2"
    assert SsoSettings.from_env({**base, "GEOINT_SSO_APP_URL": "x", "GEOINT_SSO_SNSF_APP_URL": "http://x/y"}).app_url == "http://x/y"
    assert SsoSettings.from_env({**base, "GEOINT_SSO_AUTO_APPROVE_ROLE": ""}).auto_role == ""          # explicitly empty = approve by hand
    with pytest.raises(ValueError):
        SsoSettings.from_env({**base, "GEOINT_SSO_PUBLIC_URL": "ftp://nope"})


def test_without_a_secret_no_secret_header_is_sent(svc):
    from geoint.access.sso import SnsfClient
    assert SnsfClient(SsoSettings("production", "http://snsf.test"))._auth() == {}
    assert SnsfClient(SsoSettings("production", "http://snsf.test", 8.0, "", SECRET))._auth() == {"X-SSO-Client-Secret": SECRET}


def test_only_development_has_a_password_page(svc):
    svc.sso_settings = SsoSettings("production", "http://snsf.test", 8.0, "", SECRET)
    assert svc.password_login_allowed() is False and svc.sso_info()["appUrl"].endswith("/satellite-imagery") is False
    svc.sso_settings = SsoSettings("development", "http://snsf.test")
    assert svc.password_login_allowed() is True and svc.sso_info()["appUrl"] == ""


def test_start_up_check_warns_about_localhost_and_unreachable_snsf(svc, caplog):
    import logging
    svc.sso_settings = SsoSettings("production", "http://127.0.0.1:1", 1.0, "", SECRET)
    with caplog.at_level(logging.WARNING, logger="geoint.access"):
        svc._sso_selfcheck()
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "container" in text and "NOT reachable" in text
