import json

import pytest

from fortress_collect import control as c


def test_hex_request_is_normalised():
    assert c.validate_request("adsb", "fr24_lookup", {"hex": " 800ABC "}) == {"hex": "800abc", "reason": ""}


@pytest.mark.parametrize("lane,kind,payload,why", [
    ("adsb", "fr24_lookup", {"hex": "80abc"}, "6-digit"),
    ("adsb", "fr24_lookup", {"hex": "800abc", "cmd": "rm"}, "unexpected"),
    ("news", "fr24_lookup", {"hex": "800abc"}, "belongs to lane adsb"),
    ("adsb", "shell", {}, "unknown request kind"),
    ("news", "refetch_url", {"url": "file:///etc/passwd"}, "must be http"),
    ("news", "refetch_url", {"url": "http://169.254.169.254/latest"}, "not an IP"),
    ("news", "refetch_url", {"url": "https://u:p@site.example/"}, "no credentials"),
    ("imagery", "planet_scene", {"bbox": [70, 20, 80, 30], "date_from": "2026-12-01", "date_to": "2026-12-02"}, "4 square degrees"),
    ("imagery", "planet_scene", {"bbox": [77, 28, 78, 29], "date_from": "2026-12-03", "date_to": "2026-12-02"}, "in order"),
    ("adsb", "fr24_lookup", ["800abc"], "JSON object"),
])
def test_bad_requests_are_refused_with_a_reason(lane, kind, payload, why):
    with pytest.raises(c.Refused, match=why):
        c.validate_request(lane, kind, payload)


def test_scene_ok():
    p = c.validate_request("imagery", "planet_scene", {"bbox": [77, 28, 78, 29], "date_from": "2026-12-01", "date_to": "2026-12-02"})
    assert p["bbox"] == [77.0, 28.0, 78.0, 29.0] and p["max_cloud"] == 30


def test_targets():
    assert c.validate_target("hex", "800ABC") == "800abc"
    for kind, value in [("hex", "zz"), ("keyword", ""), ("keyword", "a\nb"), ("sql", "x")]:
        with pytest.raises(c.Refused):
            c.validate_target(kind, value)


def test_write_targets_is_atomic_and_formatted(tmp_path):
    out = tmp_path / "kw.txt"
    c.write_targets(["Ladakh", "ಬೆಂಗಳೂರು"], str(out), "lines")
    assert out.read_text(encoding="utf-8") == "Ladakh\nಬೆಂಗಳೂರು\n"
    c.write_targets(["a"], str(out), "json")
    assert json.loads(out.read_text(encoding="utf-8")) == ["a"]
    assert not (tmp_path / "kw.txt.tmp").exists()


class FakeCursor:
    def __init__(self, rows):
        self.rows, self.sql = rows, []
        self.rowcount = 0

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.sql.append((sql, params))

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None


class FakeConn:
    def __init__(self, rows):
        self.cur = FakeCursor(rows)
        self.commits = 0

    def cursor(self):
        return self.cur

    def commit(self):
        self.commits += 1


def test_claim_refuses_a_bad_payload_and_takes_the_next():
    conn = FakeConn([(1, "fr24_lookup", {"hex": "nothex"}), (2, "fr24_lookup", json.dumps({"hex": "800ABC"}))])
    req = c.claim(conn, "adsb", ["fr24_lookup"], "adsb.photos#1")
    assert req == c.Request(2, "fr24_lookup", {"hex": "800abc", "reason": ""})
    refusal = [p for s, p in conn.cur.sql if s.startswith("UPDATE control.requests SET status = %s")][0]
    assert refusal[0] == "refused" and refusal[3] == 1 and "6-digit" in refusal[2]


# --- ks_api (News Monitoring -> KeywordScout over the control channel, 05/12) ---
import pytest as _pytest  # noqa: E402

from fortress_collect import control as _c  # noqa: E402


@_pytest.mark.parametrize("method,path", [
    ("GET", "/api/ts/stats/overview"), ("GET", "/api/ts/pipelines/runs/42/log"), ("GET", "/openapi.json"),
    ("POST", "/api/ts/sources"), ("POST", "/api/ts/multi-article/collect"), ("POST", "/api/search"),
    ("PUT", "/api/ts/keywords/17"), ("PATCH", "/api/ts/sources/9/toggle"), ("DELETE", "/api/ts/sources/abc-1"),
])
def test_ks_api_allows_the_dashboard_routes(method, path):
    out = _c.validate_request("news", "ks_api", {"method": method, "path": path, "params": {"limit": 5, "x": None}})
    assert out["method"] == method and out["params"] == {"limit": 5}


@_pytest.mark.parametrize("payload", [
    {"method": "GET", "path": "/api/auth/me"},                       # not a monitoring route
    {"method": "POST", "path": "/api/auth/signup"},
    {"method": "DELETE", "path": "/api/ts/sources"},                  # no id: would be a bulk delete
    {"method": "GET", "path": "/api/ts/stats/../../admin"},
    {"method": "GET", "path": "/api/ts//stats"},
    {"method": "TRACE", "path": "/api/ts/stats/overview"},
    {"method": "GET", "path": "/api/ts/stats/overview", "timeout": 5000},
    {"method": "GET", "path": "/api/ts/stats/overview", "params": {"a": {"nested": 1}}},
    {"method": "GET", "path": "/api/ts/stats/overview", "url": "http://evil"},   # unexpected field
])
def test_ks_api_refuses_everything_else(payload):
    with _pytest.raises(_c.Refused):
        _c.validate_request("news", "ks_api", payload)


def test_ks_api_is_news_lane_only():
    with _pytest.raises(_c.Refused):
        _c.validate_request("social", "ks_api", {"method": "GET", "path": "/api/ts/stats/overview"})


# --- aircraft_photo + social target kinds (05/12) ---
def test_photo_airframe_and_type():
    a = _c.validate_request("adsb", "aircraft_photo", {"what": "airframe", "key": "800abc", "hex": "800ABC", "reg": "vt-anb"})
    assert a == {"what": "airframe", "key": "800ABC", "hex": "800ABC", "reg": "VT-ANB"}
    t = _c.validate_request("adsb", "aircraft_photo", {"what": "type", "key": "A320", "type_code": "A320", "model": "Airbus A320"})
    assert t["type_code"] == "A320"


@_pytest.mark.parametrize("payload", [
    {"what": "airframe", "key": "800ABC", "hex": "800ABD"},
    {"what": "airframe", "key": "zz", "hex": "zz"},
    {"what": "type", "key": "A320; drop"},
    {"what": "url", "key": "x"},
    {"what": "type", "key": "A320", "url": "http://x"},
])
def test_photo_refused(payload):
    with _pytest.raises(_c.Refused):
        _c.validate_request("adsb", "aircraft_photo", payload)


def test_social_target_kinds():
    assert _c.validate_target("hashtag", " #kashmir ") == "#kashmir"
    assert _c.validate_target("aggression_keyword", "x") == "x"
    with _pytest.raises(_c.Refused):
        _c.validate_target("shell", "x")


def test_fr24_search_tracks_and_registry_sync_requests():
    s = _c.validate_request("adsb", "fr24_search", {
        "mode": "registrations",
        "values": [" vt-anb ", "800abc"],
        "from": "2026-12-01T00:00:00Z",
        "to": "2026-12-02T00:00:00Z",
    })
    assert s["values"] == ["VT-ANB", "800ABC"]
    t = _c.validate_request("adsb", "fr24_tracks", {"flight_id": "3a1f2c90"})
    assert t == {"flight_id": "3a1f2c90"}
    r = _c.validate_request("adsb", "registry_sync", {"sources": ["FAA", "opensky"], "update_existing": True})
    assert r == {"sources": ["faa", "opensky"], "update_existing": True}

    for kind, bad in [
        ("fr24_search", {"mode": "sql", "values": ["A"], "from": "2026-12-01T00:00:00Z", "to": "2026-12-02T00:00:00Z"}),
        ("fr24_search", {"mode": "registrations", "values": [], "from": "2026-12-01T00:00:00Z", "to": "2026-12-02T00:00:00Z"}),
        ("fr24_tracks", {"flight_id": "../etc/passwd"}),
        ("registry_sync", {"sources": ["unknown"], "update_existing": None}),
    ]:
        with _pytest.raises(_c.Refused):
            _c.validate_request("adsb", kind, bad)


def test_fr24_recovery_gate_blocks_default_and_shadow(monkeypatch):
    from fortress_collect.control_relay import AdsbLane

    monkeypatch.setenv("FR24_API_TOKEN", "token-secret")
    monkeypatch.delenv("FR24_RECOVERY_ENABLED", raising=False)
    monkeypatch.delenv("WRITE_MODE", raising=False)
    tok, blocked = AdsbLane._fr24_recovery_gate()
    assert tok is None and blocked[0]["http_status"] == 503

    monkeypatch.setenv("FR24_RECOVERY_ENABLED", "true")
    monkeypatch.setenv("WRITE_MODE", "shadow")
    tok, blocked = AdsbLane._fr24_recovery_gate()
    assert tok is None and blocked[0]["http_status"] == 503

    monkeypatch.setenv("WRITE_MODE", "landing")
    tok, blocked = AdsbLane._fr24_recovery_gate()
    assert tok == "secret" and blocked is None
