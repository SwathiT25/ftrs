"""A busy or restarting main backend must not sign people out of the OSM backend (it used to answer 401 for any introspection failure)."""
import httpx
import pytest

from geoint.access import remote_auth
from geoint.access.remote_auth import RemoteAccessGuard, _AuthUnavailable

SCOPE = {"headers": [(b"cookie", b"geoint_session=abc")]}


def _guard(handler):
    g = RemoteAccessGuard(app=None, introspect_url="http://main/introspect", policies=None, enforcing=True, internal_token="t")
    g._client = httpx.Client(transport=httpx.MockTransport(handler))
    return g


def test_valid_session_is_returned():
    g = _guard(lambda r: httpx.Response(200, json={"authenticated": True, "subject": "u1"}))
    assert g._introspect(SCOPE)["subject"] == "u1"


def test_signed_out_session_is_a_real_refusal():
    assert _guard(lambda r: httpx.Response(200, json={"authenticated": False}))._introspect(SCOPE) is None
    assert _guard(lambda r: httpx.Response(401))._introspect(SCOPE) is None


def test_unreachable_main_backend_is_unavailable_not_signed_out():
    def boom(request):
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(_AuthUnavailable):
        _guard(boom)._introspect(SCOPE)
    with pytest.raises(_AuthUnavailable):
        _guard(lambda r: httpx.Response(503))._introspect(SCOPE)


def test_one_hiccup_is_retried():
    calls = {"n": 0}

    def flaky(request):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(200, json={"authenticated": True, "subject": "u2"})

    assert _guard(flaky)._introspect(SCOPE)["subject"] == "u2"
    assert calls["n"] == 2


def test_recently_valid_session_survives_a_blip():
    state = {"up": True}

    def handler(request):
        if state["up"]:
            return httpx.Response(200, json={"authenticated": True, "subject": "u3"})
        raise httpx.ConnectError("down", request=request)

    g = _guard(handler)
    assert g._introspect(SCOPE)["subject"] == "u3"
    for k, (exp, data) in list(g._cache.items()):
        g._cache[k] = (exp - remote_auth._CACHE_TTL_S - 1, data)      # the 10 s fresh window is over
    state["up"] = False
    assert g._introspect(SCOPE)["subject"] == "u3"                   # kept through the blip
