"""One object as it was at a moment: the Overpass query, the shapes, the cut XML, the too-large fallback, the cache."""
import pytest

from ingestion_service.infrastructure.egress import ResponseTooLarge
from ingestion_service.workers import osm_snapshot as snap
from ingestion_service.workers.osm_history import BadObject

WAY = '<osm><way id="9" version="3" timestamp="2026-01-02T03:04:05Z" user="bob" changeset="7"><nd ref="1" lat="28.0" lon="77.0"/><nd ref="2" lat="28.1" lon="77.0"/>' \
      '<nd ref="3" lat="28.1" lon="77.1"/><nd ref="1" lat="28.0" lon="77.0"/><tag k="barrier" v="fence"/></way></osm>'
REL = '<osm><relation id="5" version="2" timestamp="2026-01-02T03:04:05Z" user="a" changeset="1"><member type="way" ref="9" role="outer"><nd lat="1" lon="2"/><nd lat="1" lon="3"/></member>' \
      '<member type="node" ref="4" role="admin_centre" lat="1.5" lon="2.5"/><tag k="boundary" v="administrative"/></relation></osm>'
NODE = '<osm><node id="4" version="1" timestamp="2026-01-01T00:00:00Z" user="u" changeset="1" lat="28.5" lon="77.5"><tag k="name" v="X"/></node></osm>'


class Eg:
    def __init__(self, *answers): self.answers, self.calls = list(answers), []
    def post_any(self, urls, **kw):                        # what the snapshot calls: the servers to try
        return self.post(urls[0], **kw)

    def post(self, url, **kw):
        self.calls.append((url, kw["data"]["data"], kw.get("max_bytes")))
        a = self.answers.pop(0)
        if isinstance(a, Exception): raise a
        return a.encode()


@pytest.fixture(autouse=True)
def fresh():
    snap._cache.clear(); yield; snap._cache.clear()


def test_a_closed_way_is_a_polygon_and_the_query_carries_the_date():
    eg = Eg(WAY)
    r = snap.snapshot(eg, "https://o/api", "way", 9, "2026-01-02T03:04:05Z")
    assert 'date:"2026-01-02T03:04:05Z"' in eg.calls[0][1] and "way(9)" in eg.calls[0][1] and "out meta geom" in eg.calls[0][1]
    assert r["features"][0]["geometry"]["type"] == "Polygon" and r["tags"] == {"barrier": "fence"} and r["version"] == 3 and "<way" in r["xml"]


def test_no_date_means_now_and_a_node_is_a_point():
    eg = Eg(NODE)
    r = snap.snapshot(eg, "u", "node", 4)
    assert "date:" not in eg.calls[0][1] and r["features"][0]["geometry"] == {"type": "Point", "coordinates": [77.5, 28.5]}


def test_a_relation_gives_its_way_lines_and_node_members_with_roles():
    r = snap.snapshot(Eg(REL), "u", "relation", 5)
    assert [(f["geometry"]["type"], f["properties"]["role"]) for f in r["features"]] == [("LineString", "outer"), ("Point", "admin_centre")]


def test_a_too_large_object_falls_back_to_its_bounding_box_and_says_so():
    bounds = '<osm><relation id="5" version="2" timestamp="2026-01-02T03:04:05Z" user="a" changeset="1"><bounds minlat="1" minlon="2" maxlat="3" maxlon="4"/></relation></osm>'
    eg = Eg(ResponseTooLarge("big"), bounds)
    r = snap.snapshot(eg, "u", "relation", 5)
    assert r["detail"] == "bounds" and r["note"] and r["features"][0]["properties"]["role"] == "bounds" and "out meta bounds" in eg.calls[1][1]


def test_long_xml_is_cut_for_the_screen_but_its_size_is_reported():
    big = "<osm>" + NODE[5:-6] + "<!--" + "x" * 200_000 + "--></osm>"
    r = snap.snapshot(Eg(big), "u", "node", 4)
    assert r["xml_cut"] and r["xml_bytes"] > snap.SHOW_XML_BYTES and len(r["xml"]) < snap.SHOW_XML_BYTES + 200


def test_answers_are_cached_and_bad_input_is_refused():
    eg = Eg(NODE)
    a = snap.snapshot(eg, "u", "node", 4, None, now=1.0); b = snap.snapshot(eg, "u", "node", 4, None, now=2.0)
    assert a is b and len(eg.calls) == 1
    for bad in (("planet", 1, None), ("node", "x", None), ("node", 1, "yesterday"), ("node", 1, '2026-01-01T00:00:00Z" ;out')):
        with pytest.raises(BadObject): snap.snapshot(Eg(NODE), "u", *bad)


def test_an_object_that_did_not_exist_yet_is_reported_not_found():
    r = snap.snapshot(Eg("<osm></osm>"), "u", "way", 9, "2001-01-01T00:00:00Z")
    assert r["found"] is False and r["features"] == []


class EgGet:
    def __init__(self, *a): self.answers, self.calls = list(a), []
    def get(self, url, **kw):
        self.calls.append(url); a = self.answers.pop(0)
        if isinstance(a, Exception): raise a
        return a.encode()


def test_one_version_xml_comes_from_the_api_with_node_and_member_counts_and_is_cached():
    snap._vcache.clear()
    xml = '<osm><way id="9" version="3"><nd ref="1"/><nd ref="2"/><tag k="a" v="b"/></way></osm>'
    eg = EgGet(xml)
    r = snap.version_xml(eg, "https://o/api/0.6/", "way", 9, 3, now=1.0)
    assert eg.calls == ["https://o/api/0.6/way/9/3"] and r["nodes"] == 2 and r["members"] == 0 and r["found"] and "<nd ref=\"1\"/>" in r["xml"]
    snap.version_xml(eg, "https://o/api/0.6/", "way", 9, 3, now=2.0)
    assert len(eg.calls) == 1
    for bad in (0, "x", -1):
        with pytest.raises(BadObject): snap.version_xml(eg, "u", "way", 9, bad)
    big = snap.version_xml(EgGet(ResponseTooLarge("x")), "u", "relation", 1, 5)
    assert big["xml"] == "" and "too large" in big["note"]


FULL_WAY = ('<osm><node id="1" lat="28.0" lon="77.0"/><node id="2" lat="28.1" lon="77.0"/><node id="3" lat="28.1" lon="77.1"/>'
            '<way id="9" version="3" timestamp="2026-01-02T03:04:05Z" user="bob" changeset="7"><nd ref="1"/><nd ref="2"/><nd ref="3"/><nd ref="1"/><tag k="barrier" v="fence"/></way></osm>')
FULL_REL = ('<osm><node id="1" lat="1" lon="2"/><node id="2" lat="1" lon="3"/><node id="4" lat="1.5" lon="2.5"/><way id="9"><nd ref="1"/><nd ref="2"/></way>'
            '<relation id="5" version="2" timestamp="2026-01-02T03:04:05Z" user="a" changeset="1"><member type="way" ref="9" role="outer"/><member type="node" ref="4" role="admin_centre"/><tag k="boundary" v="administrative"/></relation></osm>')


class EgFast(EgGet):
    def post(self, *a, **k): raise AssertionError("Overpass must not be asked when the API answers")
    def post_any(self, *a, **k): raise AssertionError("Overpass must not be asked when the API answers")


def test_the_current_shape_comes_from_the_osm_api_without_overpass():
    snap._cache.clear()
    eg = EgFast(FULL_WAY)
    r = snap.snapshot(eg, "https://o/api", "way", 9, None, api="https://a/api/0.6")
    assert eg.calls == ["https://a/api/0.6/way/9/full"] and r["features"][0]["geometry"]["type"] == "Polygon" and r["version"] == 3 and r["tags"] == {"barrier": "fence"} and "<way" in r["xml"]
    snap._cache.clear()
    rel = snap.snapshot(EgFast(FULL_REL), "u", "relation", 5, None, api="https://a")
    assert [f["geometry"]["type"] for f in rel["features"]] == ["LineString", "Point"] and rel["features"][1]["properties"]["role"] == "admin_centre"


def test_a_dated_shape_or_a_failing_api_still_goes_to_overpass():
    snap._cache.clear()
    class Both(EgGet):
        def post(self, url, **kw): self.calls.append("post"); return WAY.encode()
        def post_any(self, urls, **kw): return self.post(urls[0], **kw)
    eg = Both(ResponseTooLarge("big"))
    r = snap.snapshot(eg, "u", "way", 9, None, api="https://a")                      # API too large: fall back
    assert eg.calls == ["https://a/way/9/full", "post"] and r["features"][0]["geometry"]["type"] == "Polygon"
    snap._cache.clear()
    eg2 = Both()
    snap.snapshot(eg2, "u", "way", 9, "2026-01-02T03:04:05Z", api="https://a")       # a past date: Overpass only
    assert eg2.calls == ["post"]


def test_a_busy_overpass_server_costs_one_try_and_the_next_server_answers():
    from ingestion_service.infrastructure.egress import EgressFailed
    snap._cache.clear()
    calls = []

    class Eg:
        def post_any(self, urls, attempts=None, **kw):                       # the real one is tested below; here only that the snapshot hands over every server
            calls.append((list(urls), attempts)); return WAY.encode()
    r = snap.snapshot(Eg(), ["https://a/i", "https://b/i"], "way", 9, "2026-01-02T03:04:05Z")
    assert calls == [(["https://a/i", "https://b/i"], snap.WAITING_TRIES)] and r["features"][0]["geometry"]["type"] == "Polygon"


def test_post_any_tries_each_server_once_and_gives_the_last_the_full_back_off():
    import httpx
    from ingestion_service.infrastructure.egress import Egress, EgressFailed
    seen = []

    def handler(req):
        seen.append(str(req.url.host))
        return httpx.Response(200, content=b"ok") if req.url.host == "good.example" else httpx.Response(502, text="at capacity")
    e = Egress({"busy.example", "good.example"}, "ua", 0, transport=httpx.MockTransport(handler), sleep=lambda s: None, backoff_base_s=0)
    assert e.post_any(["https://busy.example/i", "https://good.example/i"], attempts=3, data={"data": "x"}) == b"ok" and seen == ["busy.example", "good.example"]
    seen.clear()
    try:
        e.post_any(["https://busy.example/i", "https://busy.example/j"], attempts=3, data={"data": "x"})
    except EgressFailed:
        pass
    assert seen == ["busy.example"] * 4                                       # 1 try on the first, 3 on the last


OUTLINE_REL = ('<osm><node id="1" lat="28.0" lon="77.0"/><node id="2" lat="29.0" lon="78.0"/><node id="3" lat="28.5" lon="79.0"/>'
            '<way id="9"><nd ref="1"/><nd ref="2"/><nd ref="3"/></way>'
            '<relation id="5" version="2" timestamp="2026-01-02T03:04:05Z" user="a" changeset="1"><member type="way" ref="9" role="outer"/><tag k="boundary" v="administrative"/></relation></osm>')


class Api:
    def __init__(self, text): self.text, self.urls = text, []
    def get(self, url, **kw):
        self.urls.append(url); return self.text.encode()


def test_a_relation_outline_is_a_box_and_lines_from_one_api_read_and_is_kept():
    snap._ocache.clear()
    api = Api(OUTLINE_REL)
    r = snap.outline(api, "https://api/0.6", 5)
    assert r["found"] and r["bbox"] == [28.0, 77.0, 29.0, 79.0] and r["geometry"]["type"] == "MultiLineString"
    snap.outline(api, "https://api/0.6", 5)
    assert api.urls == ["https://api/0.6/relation/5/full"]                       # the second look is from memory


def test_a_dated_relation_with_many_members_is_read_as_its_box_without_trying_the_full_shape(monkeypatch):
    monkeypatch.setattr(snap, "version_xml", lambda *a, **k: {"members": 5000})
    eg = Eg(REL)
    r = snap.snapshot(eg, "https://o/api", "relation", 5, "2026-01-02T03:04:05Z", api="https://api", version=363)
    assert len(eg.calls) == 1 and "out meta bb" in eg.calls[0][1] or "bounds" in eg.calls[0][1]
    assert r["detail"] == "bounds"
