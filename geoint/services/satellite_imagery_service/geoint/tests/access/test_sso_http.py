"""Production SNSF sign-in over HTTP: public start/callback routes through the real guard, cookie and redirects."""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import pytest

from geoint.access.sso import SnsfIdentity, SsoSettings

from .http_harness import Harness
from .test_sso_production import REDIRECT, SECRET, FakeProvider

ACCESS = "/fortress/access"


@pytest.fixture()
def h(tmp_path, monkeypatch):
    harness = Harness(tmp_path, monkeypatch)
    harness.svc.sso_settings = SsoSettings("production", "http://snsf.test", 8.0, "http://geoint.test", SECRET, "http://snsf.test")
    harness.provider = FakeProvider()
    harness.svc.sso_client = harness.provider
    yield harness
    harness.svc.store.close()


def _start(h, c):
    r = c.get(f"{ACCESS}/sso/start", follow_redirects=False)
    assert r.status_code == 302, r.text
    return r


def test_start_redirects_to_snsf_and_sets_a_scoped_httponly_cookie(h):
    c = h.client()
    r = _start(h, c)
    assert urlparse(r.headers["location"]).netloc == "snsf.test"
    cookie = r.headers["set-cookie"]
    assert cookie.startswith("geoint_sso_tx=") and "HttpOnly" in cookie and "Path=/fortress/access/sso" in cookie and "SameSite=lax" in cookie
    assert r.headers["cache-control"] == "no-store"


def test_callback_unapproved_goes_back_with_a_reason_and_no_session(h):
    c = h.client()
    start = _start(h, c)
    code, state = h.provider.issue(start.headers["location"])
    r = c.get(f"{ACCESS}/sso/callback", params={"code": code, "state": state}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/?sso_error=pending_approval"
    assert "_session=" not in "".join(r.headers.get_list("set-cookie")).replace('_session=""', "")
    assert c.get(f"{ACCESS}/session").json()["authenticated"] is False


def test_callback_approved_signs_in_and_enters_the_app(h):
    admin = h.root_principal()
    c = h.client()
    start = _start(h, c)
    code, state = h.provider.issue(start.headers["location"])
    c.get(f"{ACCESS}/sso/callback", params={"code": code, "state": state}, follow_redirects=False)
    h.svc.sso_decide(admin, h.svc.list_snsf_links()[0]["user_id"], approve=True, role_ids=["watchstander"])
    start = _start(h, c)
    code, state = h.provider.issue(start.headers["location"])
    r = c.get(f"{ACCESS}/sso/callback", params={"code": code, "state": state}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/#sso=1"
    assert c.get(f"{ACCESS}/session").json()["authenticated"] is True


def test_callback_without_our_cookie_or_with_wrong_state_fails(h):
    c = h.client()
    start = _start(h, c)
    code, state = h.provider.issue(start.headers["location"])
    other = h.client()                                           # a different browser: no attempt cookie
    assert other.get(f"{ACCESS}/sso/callback", params={"code": code, "state": state}, follow_redirects=False).headers["location"] == "/?sso_error=failed"
    assert c.get(f"{ACCESS}/sso/callback", params={"code": "x", "state": "nope"}, follow_redirects=False).headers["location"] == "/?sso_error=failed"


def test_routes_are_404_when_not_in_production(h):
    h.svc.sso_settings = SsoSettings("off")
    assert h.client().get(f"{ACCESS}/sso/start", follow_redirects=False).status_code == 404
    assert h.client().get(f"{ACCESS}/sso/callback", params={"code": "a", "state": "b"}, follow_redirects=False).headers["location"] == "/?sso_error=failed"


def test_geoint_derives_its_own_address_from_the_request_nothing_is_configured(h):
    h.svc.sso_settings = SsoSettings("production", "http://snsf.test", 8.0, "", SECRET, "http://snsf.test")
    c = h.client()
    q = parse_qs(urlparse(c.get(f"{ACCESS}/sso/start", follow_redirects=False).headers["location"]).query)
    assert q["redirect_uri"] == ["http://testserver/fortress/access/sso/callback"]
    # a forwarded address is believed only from a trusted proxy (the test client is not one), so it cannot be spoofed
    spoof = c.get(f"{ACCESS}/sso/start", headers={"X-Forwarded-Host": "evil.example", "X-Forwarded-Proto": "https"}, follow_redirects=False)
    assert parse_qs(urlparse(spoof.headers["location"]).query)["redirect_uri"] == ["http://testserver/fortress/access/sso/callback"]


def test_a_pinned_public_address_wins(h):
    h.svc.sso_settings = SsoSettings("production", "http://snsf.test", 8.0, "https://geoint.example.org", SECRET, "http://snsf.test")
    q = parse_qs(urlparse(h.client().get(f"{ACCESS}/sso/start", follow_redirects=False).headers["location"]).query)
    assert q["redirect_uri"] == ["https://geoint.example.org/fortress/access/sso/callback"]


def test_start_with_a_trusted_snsf_goes_there_and_an_unlisted_one_is_refused(h):
    h.svc.sso_settings = SsoSettings("production", "http://snsf.test", 8.0, "http://geoint.test", SECRET, "http://snsf.test",
                                     trusted=("http://snsf.test", "http://192.168.1.26:8301"))
    c = h.client()
    r = c.get(f"{ACCESS}/sso/start", params={"snsf": "http://192.168.1.26:8301"}, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].startswith("http://192.168.1.26:8301/sso/authorize?")
    bad = c.get(f"{ACCESS}/sso/start", params={"snsf": "http://evil.example"}, follow_redirects=False)
    assert bad.status_code == 403 and "set-cookie" not in bad.headers
    main = c.get(f"{ACCESS}/sso/start", follow_redirects=False)                                    # no parameter: the main SNSF
    assert main.status_code == 302 and urlparse(main.headers["location"]).netloc == "snsf.test"
