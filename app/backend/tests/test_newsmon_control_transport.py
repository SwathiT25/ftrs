"""News Monitoring -> KeywordScout over the control channel (V.2): same error contract as the HTTP path."""
import pytest

from newsmon_backend import control_transport, trusted_source_client as ts


def _fake(status, payload):
    def call(method, path, params, body, timeout):
        call.seen = (method, path, params, body, timeout)
        return status, payload
    return call


def test_uses_control_when_dsn_set(monkeypatch):
    fake = _fake(200, {"ok": 1})
    monkeypatch.setattr(control_transport, "DSN", "postgresql://x")
    monkeypatch.setattr(control_transport, "call", fake)
    assert ts._request("GET", "/api/ts/stats/overview", params={"a": 1}) == {"ok": 1}
    assert fake.seen[:3] == ("GET", "/api/ts/stats/overview", {"a": 1})


@pytest.mark.parametrize("status,payload,msg", [
    (401, {"detail": "x"}, "relay's account"), (404, {"detail": "nope"}, "HTTP 404"), (200, "<html>", "invalid JSON")])
def test_errors_map_like_http(monkeypatch, status, payload, msg):
    monkeypatch.setattr(control_transport, "DSN", "postgresql://x")
    monkeypatch.setattr(control_transport, "call", _fake(status, payload))
    with pytest.raises(ts.TrustedSourceAPIError, match=msg):
        ts._request("GET", "/api/ts/stats/overview")


def test_channel_failure_is_an_api_error(monkeypatch):
    def boom(*a):
        raise control_transport.ControlError("no answer")
    monkeypatch.setattr(control_transport, "DSN", "postgresql://x")
    monkeypatch.setattr(control_transport, "call", boom)
    with pytest.raises(ts.TrustedSourceAPIError, match="control channel"):
        ts._request("GET", "/api/ts/stats/overview")


def test_http_path_when_unset(monkeypatch):
    monkeypatch.setattr(control_transport, "DSN", "")
    assert not control_transport.enabled()
