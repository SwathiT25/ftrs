"""One object's version history, on request: diffs per version, node movement, comments, the too-large fallback, the cache, and the control-API door."""
import pytest
from fastapi.testclient import TestClient

from ingestion_service.api.app import create_app
from ingestion_service.infrastructure.egress import EgressFailed, ResponseTooLarge
from ingestion_service.platform.config import load_settings
from ingestion_service.runner.ledger import Ledger
from ingestion_service.workers import osm_history as oh

API = "https://api.openstreetmap.org/api/0.6"


def node(v, lat, lon, tags, user="u", cs=None, ts=None, visible="true"):
    t = "".join(f'<tag k="{k}" v="{val}"/>' for k, val in tags.items())
    return f'<node id="5" visible="{visible}" version="{v}" changeset="{cs or v}" timestamp="{ts or f"2026-11-0{v}T10:00:00Z"}" user="{user}" uid="{v}" lat="{lat}" lon="{lon}">{t}</node>'


HISTORY = "<osm>" + node(1, 28.0, 77.0, {"name": "Old", "place": "village"}, "a") + node(2, 28.0, 77.0, {"name": "New", "place": "village", "disputed": "yes"}, "b") \
    + node(3, 28.01, 77.0, {"name": "New", "disputed": "yes"}, "c") + "</osm>"
COMMENTS = '<osm><changeset id="2"><tag k="comment" v="fix the name"/></changeset><changeset id="3"><tag k="comment" v="moved it"/></changeset></osm>'


class Eg:
    def __init__(self, routes): self.routes, self.calls = routes, []
    def get(self, url, **kw):
        self.calls.append((url.replace(API, ""), kw))
        for suffix, body in self.routes.items():
            if url.endswith(suffix):
                if isinstance(body, Exception):
                    raise body
                return body.encode()
        raise EgressFailed("HTTP 404")


@pytest.fixture(autouse=True)
def clean_cache():
    oh._cache.clear()
    yield
    oh._cache.clear()


def test_every_version_comes_with_what_changed_and_how_far_a_point_moved():
    r = oh.object_history(Eg({"/node/5/history": HISTORY, "/changesets": COMMENTS}), API, "node", 5)
    assert (r["kind"], r["osm_id"], r["current_version"], r["total_versions"], r["shown"], r["mode"], r["truncated"]) == ("node", 5, 3, 3, 3, "full", False)
    v1, v2, v3 = r["versions"]
    assert v1["changes"] == [] and v1["has_previous"] is False and v1["tags"] == {"name": "Old", "place": "village"}
    assert v2["changes"] == [{"op": "ADDED", "key": "disputed", "old": None, "new": "yes"}, {"op": "CHANGED", "key": "name", "old": "Old", "new": "New"}]       # sorted by tag name
    assert v3["changes"] == [{"op": "REMOVED", "key": "place", "old": "village", "new": None}] and v3["displacement_m"] > 1000
    assert v2["displacement_m"] == 0.0 and v1["displacement_m"] is None
    assert (v2["user"], v2["changeset"], v2["comment"], v3["comment"], v1["comment"]) == ("b", "2", "fix the name", "moved it", "")
    assert all(v["visible"] for v in r["versions"])


def test_only_the_newest_versions_are_returned_but_the_first_of_them_still_has_its_diff():
    r = oh.object_history(Eg({"/node/5/history": HISTORY, "/changesets": COMMENTS}), API, "node", 5, limit=2)
    assert r["shown"] == 2 and r["total_versions"] == 3 and r["truncated"] is True and [v["v"] for v in r["versions"]] == [2, 3]
    assert r["versions"][0]["has_previous"] is True and {c["key"] for c in r["versions"][0]["changes"]} == {"disputed", "name"}        # compared with version 1, which is not shown


def test_a_deleted_version_is_marked():
    xml = "<osm>" + node(1, 1, 1, {"a": "b"}) + node(2, 1, 1, {}, visible="false") + "</osm>"
    r = oh.object_history(Eg({"/node/5/history": xml, "/changesets": "<osm/>"}), API, "node", 5)
    assert [v["visible"] for v in r["versions"]] == [True, False]


def test_a_history_too_large_to_read_is_answered_from_its_latest_versions_and_says_so():
    way = lambda v, tags: f'<way id="9" version="{v}" changeset="{v}" timestamp="2026-11-0{v}T10:00:00Z" user="u" uid="1">' + "".join(f'<nd ref="{i}"/>' for i in range(3)) + "".join(f'<tag k="{k}" v="{x}"/>' for k, x in tags.items()) + "</way>"
    routes = {"/way/9/history": ResponseTooLarge("too big"), "/way/9": "<osm>" + way(5, {"name": "E"}) + "</osm>", "/way/9/4": "<osm>" + way(4, {"name": "D"}) + "</osm>",
              "/way/9/3": "<osm>" + way(3, {"name": "C"}) + "</osm>", "/way/9/2": "<osm>" + way(2, {"name": "B"}) + "</osm>", "/way/9/1": "<osm>" + way(1, {"name": "A"}) + "</osm>", "/changesets": "<osm/>"}
    eg = Eg(routes)
    r = oh.object_history(eg, API, "way", 9, max_bytes=1000)
    assert r["mode"] == "recent" and r["current_version"] == 5 and r["total_versions"] == 5 and [v["v"] for v in r["versions"]] == [1, 2, 3, 4, 5]
    assert r["versions"][4]["changes"] == [{"op": "CHANGED", "key": "name", "old": "D", "new": "E"}]
    assert all(kw.get("max_bytes") == 1000 for _u, kw in eg.calls if "/changesets" not in _u)


def test_answers_are_cached_for_a_few_minutes():
    eg = Eg({"/node/5/history": HISTORY, "/changesets": COMMENTS})
    a = oh.object_history(eg, API, "node", 5, now=100.0)
    n = len(eg.calls)
    assert oh.object_history(eg, API, "node", 5, now=200.0) is a and len(eg.calls) == n
    oh.object_history(eg, API, "node", 5, now=100.0 + oh.CACHE_SECONDS + 1)
    assert len(eg.calls) > n
    for i in range(100, 100 + oh.CACHE_ENTRIES + 5):
        oh._cache[("node", i, 60)] = (1e18, {})
    oh._cache.pop(("node", 5, 60), None)
    oh.object_history(eg, API, "node", 5, now=1.0)
    assert len(oh._cache) <= oh.CACHE_ENTRIES


@pytest.mark.parametrize("kind,osm_id", [("planet", 1), ("node", "abc"), ("node", 0), ("node", -3), ("relation", 10**14)])
def test_anything_that_is_not_an_osm_object_is_refused(kind, osm_id):
    with pytest.raises(oh.BadObject):
        oh.object_history(Eg({}), API, kind, osm_id)


def test_the_control_api_door(monkeypatch):
    s = load_settings({"INGEST_LEDGER_PATH": ":memory:", "INGEST_CONTROL_TOKEN": "tok"})
    c = TestClient(create_app(s, Ledger(":memory:")))
    H = {"authorization": "Bearer tok"}
    assert c.get("/osm/node/5/history").status_code == 401
    seen = []
    monkeypatch.setattr(oh, "object_history", lambda eg, api, kind, oid, limit, mb: seen.append((kind, oid, limit, mb)) or {"ok": True})
    assert c.get("/osm/node/5/history?limit=10", headers=H).json() == {"ok": True} and seen[0][:3] == ("node", 5, 10) and seen[0][3] == 160 * 1024 * 1024
    assert c.get("/osm/node/5/history?limit=999", headers=H).status_code == 422
    monkeypatch.setattr(oh, "object_history", lambda *a: (_ for _ in ()).throw(oh.BadObject("kind must be node, way or relation")))
    assert c.get("/osm/planet/5/history", headers=H).status_code == 422
    monkeypatch.setattr(oh, "object_history", lambda *a: (_ for _ in ()).throw(EgressFailed("HTTP 503")))
    r = c.get("/osm/node/5/history", headers=H)
    assert r.status_code == 502 and "did not answer" in r.json()["detail"]
