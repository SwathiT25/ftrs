"""The post-start check accepts an SNSF that frames any address this GeoInt is really reachable on."""
from __future__ import annotations

from geoint.ops import verify

BASE = "http://10.0.0.241:8301"


class _Resp:
    status = 302

    def getheader(self, name):
        return BASE + "/sso/authorize?x=1"


class _Conn:
    def __init__(self, *a, **k): pass
    def request(self, *a, **k): pass
    def getresponse(self): return _Resp()
    def close(self): pass


def _run(monkeypatch, seen):
    monkeypatch.setenv("GEOINT_UI_PORT", "8096"); monkeypatch.setenv("GEOINT_TLS_PORT", "8443")
    monkeypatch.setenv("GEOINT_ACCESS_ALLOWED_ORIGINS", "http://192.168.1.26:8096,http://10.0.0.241:8096,http://10.0.0.241:8301,http://10.0.0.241:9002,https://10.0.0.241:8443")
    monkeypatch.setenv("FORTRESS_PUBLIC_BASE_URL", "")
    monkeypatch.setattr(verify.http.client, "HTTPConnection", _Conn)
    monkeypatch.setattr(verify, "post_json", lambda *a, **k: (200, {}))
    monkeypatch.setattr(verify, "get", lambda *a, **k: (200, {}, b""))
    monkeypatch.setattr(verify, "snsf_frame_address", lambda base: seen)
    verify.RESULTS.clear(); verify.TODO.clear()
    own = verify.own_origins()
    verify.check_snsf("http://frontend", BASE, next(o for o in own if o.startswith("http://")), own)
    return [r for r in verify.RESULTS if "frames" in r[2] or "not this GeoInt" in r[2]]


def test_own_origins_are_this_geoints_ports_only(monkeypatch):
    monkeypatch.setenv("GEOINT_UI_PORT", "8096"); monkeypatch.setenv("GEOINT_TLS_PORT", "8443")
    monkeypatch.setenv("GEOINT_ACCESS_ALLOWED_ORIGINS", "http://192.168.1.26:8096,http://10.0.0.241:8301,https://10.0.0.241:8443")
    assert verify.own_origins() == ["http://192.168.1.26:8096", "https://10.0.0.241:8443"]


def test_an_snsf_that_frames_this_geoint_on_8096_is_ok(monkeypatch):
    out = _run(monkeypatch, ["http://10.0.0.241:8096"])
    assert [r[0] for r in out] == ["OK"]


def test_an_snsf_that_frames_another_geoint_is_reported_not_hidden(monkeypatch):
    out = _run(monkeypatch, ["http://10.0.0.241:8196"])
    assert [r[0] for r in out] == ["WARN"] and "not this GeoInt" in out[0][2]
