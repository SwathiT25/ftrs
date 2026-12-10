"""SNSF sign-in for a GeoInt framed by another site over plain http: no cookie, the page keeps a secret and sends it back with the code."""
from __future__ import annotations

import hashlib

import pytest

from geoint.access.errors import InvalidCredentials, PermissionDenied
from geoint.access.sso import SsoSettings

from .conftest import sat_account
from .test_sso_production import IP, REDIRECT, SECRET, FakeProvider

MAIN, SECOND = "http://snsf.test", "http://192.168.1.26:8301"
BIND = "A" * 43                                          # the page's secret (random in the browser)


def _bh(bind: str = BIND) -> str:
    return hashlib.sha256(bind.encode()).hexdigest()


@pytest.fixture()
def two(svc, admin):
    svc.sso_settings = SsoSettings("production", MAIN, 8.0, "http://geoint.test", SECRET, MAIN, trusted=(MAIN, SECOND))
    main, second = FakeProvider(), FakeProvider()
    svc.sso_client = main
    svc.__dict__["_origin_clients"] = {SECOND: second}
    for p in (main, second):
        p.on_add = lambda ident: sat_account(svc, ident)
        sat_account(svc, p.account)
    # approve the person once so sign-ins complete (the policy default may be 'pending')
    try:
        _signin(svc, {MAIN: main, SECOND: second}, SECOND)
    except PermissionDenied:
        link = next(link for link in svc.list_snsf_links() if link["snsf_username"] == second.account.username)
        svc.sso_decide(admin, link["user_id"], approve=True, role_ids=["watchstander"], ip=IP)
    return {MAIN: main, SECOND: second}


def _signin(svc, providers, origin, bind=BIND):
    url = svc.sso_begin_bound(REDIRECT, origin, _bh())
    assert url.startswith(origin + "/sso/authorize?") and "state=b." in url
    code, state = providers[origin].issue(url)
    return svc.sso_finish_bound(code, state, bind, REDIRECT, ip=IP)


def test_bound_sign_in_works_without_a_cookie(svc, two):
    out = _signin(svc, two, SECOND)
    assert out.status == "ok" and svc.authenticate_session(out.session_token, ip=IP) is not None


def test_the_wrong_secret_cannot_finish_it(svc, two):
    url = svc.sso_begin_bound(REDIRECT, SECOND, _bh())
    code, state = two[SECOND].issue(url)                  # someone who only saw the redirect URL has code + state but not the secret
    with pytest.raises(InvalidCredentials):
        svc.sso_finish_bound(code, state, "B" * 43, REDIRECT, ip=IP)


def test_a_code_works_once(svc, two):
    url = svc.sso_begin_bound(REDIRECT, SECOND, _bh())
    code, state = two[SECOND].issue(url)
    svc.sso_finish_bound(code, state, BIND, REDIRECT, ip=IP)
    with pytest.raises(InvalidCredentials):
        svc.sso_finish_bound(code, state, BIND, REDIRECT, ip=IP)


def test_a_changed_state_is_refused(svc, two):
    url = svc.sso_begin_bound(REDIRECT, SECOND, _bh())
    code, state = two[SECOND].issue(url)
    kind, nonce, exp, idx, tag = state.split(".")
    for bad in (f"{kind}.{nonce}.{int(exp) + 999}.{idx}.{tag}", f"{kind}.{nonce}.{exp}.0.{tag}", f"{kind}.{nonce}.{exp}.{idx}.{'0' * 24}",
                f"x.{nonce}.{exp}.{idx}.{tag}", "garbage", "b.a.b.c.d", ""):
        with pytest.raises(InvalidCredentials):
            svc.sso_finish_bound(code, bad, BIND, REDIRECT, ip=IP)


def test_an_untrusted_snsf_or_a_bad_secret_hash_is_refused(svc, two):
    for origin in ("http://evil.example:8301", "http://192.168.1.26:9999"):
        with pytest.raises(PermissionDenied):
            svc.sso_begin_bound(REDIRECT, origin, _bh())
    for bad in ("", "short", "G" * 64, _bh()[:-1]):
        with pytest.raises(PermissionDenied):
            svc.sso_begin_bound(REDIRECT, SECOND, bad)


def test_an_expired_attempt_is_refused(svc, two):
    url = svc.sso_begin_bound(REDIRECT, SECOND, _bh())
    code, state = two[SECOND].issue(url)
    real = svc._now
    from datetime import timedelta
    svc._now = lambda: real() + timedelta(seconds=2000)
    try:
        with pytest.raises(InvalidCredentials):
            svc.sso_finish_bound(code, state, BIND, REDIRECT, ip=IP)
    finally:
        svc._now = real


def test_the_session_follows_the_snsf_sign_out(svc, two):
    out = _signin(svc, two, SECOND)
    two[SECOND].open_jtis.clear()
    assert svc.sso_revalidate() == 1
    assert svc.authenticate_session(out.session_token, ip=IP) is None
