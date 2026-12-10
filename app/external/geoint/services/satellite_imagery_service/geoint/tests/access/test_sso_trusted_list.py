"""SNSF sign-in with a LIST of trusted SNSFs (GEOINT_SSO_SNSF_URLS): any listed SNSF can sign people in, nothing else can."""
from __future__ import annotations

import pytest

from geoint.access.errors import InvalidCredentials, PermissionDenied
from geoint.access.sso import SnsfIdentity, SsoSettings, clean_origin

from .conftest import sat_account
from .test_sso_production import IP, REDIRECT, SECRET, FakeProvider

MAIN, SECOND, THIRD = "http://snsf.test", "http://192.168.1.26:8301", "http://10.0.0.48:8301"


@pytest.fixture()
def trio(svc):
    """GeoInt trusts three SNSFs; each has its own fake provider (the main one is svc.sso_client)."""
    svc.sso_settings = SsoSettings("production", MAIN, 8.0, "http://geoint.test", SECRET, MAIN, trusted=(MAIN, SECOND, THIRD))
    main, second, third = FakeProvider(), FakeProvider(), FakeProvider()
    second.account = SnsfIdentity(8, "ravi", "r@x.org", "Ravi S", "user", True)
    third.account = SnsfIdentity(9, "mala", "m@x.org", "Mala T", "user", True)
    svc.sso_client = main
    svc.__dict__["_origin_clients"] = {SECOND: second, THIRD: third}
    for p in (main, second, third):
        p.on_add = lambda ident: sat_account(svc, ident)
        sat_account(svc, p.account)
    return {MAIN: main, SECOND: second, THIRD: third}


def _login(svc, providers, origin, admin):
    """A whole sign-in through ``origin``; approves the newcomer first (the policy default may be 'pending')."""
    def once():
        url, cookie = svc.sso_begin(REDIRECT, origin)
        assert url.startswith(origin + "/sso/authorize?"), url                    # the browser is sent to THAT SNSF
        code, state = providers[origin].issue(url)
        return svc.sso_finish(code, state, cookie, REDIRECT, ip=IP)
    try:
        return once()
    except PermissionDenied as exc:
        assert exc.code == "pending_approval"
    link = next(link for link in svc.list_snsf_links() if link["snsf_username"] == providers[origin].account.username)
    svc.sso_decide(admin, link["user_id"], approve=True, role_ids=["watchstander"], ip=IP)
    return once()


def test_each_trusted_snsf_signs_people_in(svc, trio, admin):
    for origin in (MAIN, SECOND, THIRD):
        out = _login(svc, trio, origin, admin)
        assert out.status == "ok"
        assert svc.authenticate_session(out.session_token, ip=IP).roles == frozenset({"watchstander"})


def test_default_is_the_main_snsf(svc, trio):
    url, _cookie = svc.sso_begin(REDIRECT)
    assert url.startswith(MAIN + "/sso/authorize?")


def test_an_snsf_that_is_not_on_the_list_is_refused(svc, trio):
    for bad in ("http://evil.example:8301", "http://192.168.1.26:9999", "https://192.168.1.26:8301", "javascript:alert(1)",
                "http://user:pw@192.168.1.26:8301", "http://a b"):
        with pytest.raises(PermissionDenied) as e:
            svc.sso_begin(REDIRECT, bad)
        assert e.value.code == "snsf_not_trusted"


def test_a_trusted_snsf_given_with_a_path_is_used_by_its_origin_only(svc, trio):
    url, _ = svc.sso_begin(REDIRECT, "http://192.168.1.26:8301/satellite-imagery")      # the path is dropped, never followed
    assert url.startswith(SECOND + "/sso/authorize?")


def test_case_and_trailing_slash_do_not_matter(svc, trio):
    url, _ = svc.sso_begin(REDIRECT, "HTTP://192.168.1.26:8301/")
    assert url.startswith(SECOND + "/sso/authorize?")


def test_the_chosen_snsf_is_in_the_signed_cookie_and_cannot_be_changed(svc, trio, admin):
    """A code issued by the second SNSF must not be redeemable as if it came from the third (the cookie names the SNSF and is signed)."""
    _login(svc, trio, SECOND, admin)
    url, cookie = svc.sso_begin(REDIRECT, SECOND)
    code, state = trio[SECOND].issue(url)
    payload, sig = cookie.rsplit(".", 1)
    import base64
    import json
    tx = json.loads(base64.urlsafe_b64decode(payload.encode()))
    assert tx["o"] == SECOND
    tx["o"] = THIRD
    forged = base64.urlsafe_b64encode(json.dumps(tx).encode()).decode() + "." + sig
    with pytest.raises(InvalidCredentials):
        svc.sso_finish(code, state, forged, REDIRECT, ip=IP)


def test_a_code_only_works_at_the_snsf_that_issued_it(svc, trio, admin):
    _login(svc, trio, SECOND, admin)
    url, cookie = svc.sso_begin(REDIRECT, THIRD)               # attempt started for the third SNSF
    code, state = trio[SECOND].issue(url)                       # but the code comes from the second
    with pytest.raises(InvalidCredentials):
        svc.sso_finish(code, state, cookie, REDIRECT, ip=IP)    # the third SNSF does not know this code


def test_sessions_follow_the_snsf_they_came_from(svc, trio, admin):
    """Signing out of the second SNSF ends only the sessions that came from it."""
    outs = {o: _login(svc, trio, o, admin) for o in (MAIN, SECOND, THIRD)}
    trio[SECOND].open_jtis.clear()                              # the second SNSF says every sign-in it issued has ended
    assert svc.sso_revalidate() == 1
    assert svc.authenticate_session(outs[MAIN].session_token, ip=IP) is not None
    assert svc.authenticate_session(outs[THIRD].session_token, ip=IP) is not None
    assert svc.authenticate_session(outs[SECOND].session_token, ip=IP) is None


def test_an_snsf_that_is_down_signs_nobody_out(svc, trio, admin):
    out = _login(svc, trio, THIRD, admin)
    trio[THIRD].unreachable = True
    assert svc.sso_revalidate() == 0
    assert svc.authenticate_session(out.session_token, ip=IP) is not None


def test_removing_an_snsf_from_the_list_stops_its_sign_ins(svc, trio, admin):
    _login(svc, trio, SECOND, admin)
    svc.sso_settings = SsoSettings("production", MAIN, 8.0, "http://geoint.test", SECRET, MAIN, trusted=(MAIN, THIRD))
    with pytest.raises(PermissionDenied):
        svc.sso_begin(REDIRECT, SECOND)


def test_info_lists_the_trusted_snsfs(svc, trio):
    assert svc.sso_info()["snsfOrigins"] == [MAIN, SECOND, THIRD]


def test_settings_from_the_environment():
    env = {"GEOINT_SSO_MODE": "production", "GEOINT_SSO_SNSF_URLS": f"{SECOND}, {THIRD}  http://10.0.0.215:8350/"}
    s = SsoSettings.from_env(env)
    assert s.snsf_url == SECOND and s.enabled                                        # the first entry is the main SNSF
    assert s.trust_list == (SECOND, THIRD, "http://10.0.0.215:8350")
    s = SsoSettings.from_env({**env, "GEOINT_SSO_SNSF_URL": MAIN})
    assert s.trust_list[0] == MAIN and set(s.trust_list) == {MAIN, SECOND, THIRD, "http://10.0.0.215:8350"}
    with pytest.raises(ValueError):
        SsoSettings.from_env({"GEOINT_SSO_MODE": "production", "GEOINT_SSO_SNSF_URLS": "http://ok:1 notaurl"})
    with pytest.raises(ValueError):
        SsoSettings.from_env({"GEOINT_SSO_MODE": "production"})                      # still needs at least one SNSF
    assert SsoSettings.from_env({"GEOINT_SSO_MODE": "off"}).trust_list == ()


def test_clean_origin():
    assert clean_origin("HTTP://Host:8301/") == "http://host:8301"
    for bad in ("", "ftp://x", "http://", "http://u:p@h", "http://h h", "//h"):
        assert clean_origin(bad) == "", bad
    assert clean_origin("http://h/path") == "http://h" and clean_origin("http://h?x=1") == "http://h"       # only scheme://host:port is kept
