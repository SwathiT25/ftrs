import json
from datetime import datetime, timezone

import httpx
import pytest

from ingestion_service.infrastructure.egress import Egress, EgressDenied, EgressFailed
from ingestion_service.workers import osm_overpass as op

UTC = timezone.utc
SQUARE = {"type": "Polygon", "coordinates": [[[0, 0], [0, 10], [10, 10], [10, 0], [0, 0]]]}
HOLE = {"type": "Polygon", "coordinates": [SQUARE["coordinates"][0], [[4, 4], [4, 6], [6, 6], [6, 4], [4, 4]]]}


def eg(handler, **kw):
    kw.setdefault("sleep", lambda s: None)
    return Egress({"overpass-api.de", "api.openstreetmap.org"}, "t", min_interval_s=0, transport=httpx.MockTransport(handler), **kw)


# ---- egress
def test_egress_refuses_hosts_off_the_list_plain_http_for_public_hosts_and_redirects():
    e = eg(lambda r: httpx.Response(302, headers={"location": "http://evil.example/"}))
    with pytest.raises(EgressDenied): e.get("https://evil.example/x")
    with pytest.raises(EgressDenied): e.get("http://overpass-api.de/api/interpreter")
    with pytest.raises(EgressFailed, match="redirect"): e.get("https://overpass-api.de/x")


def test_egress_retries_429_and_5xx_with_retry_after_then_gives_up_and_caps_the_size():
    seen, slept = [], []
    def h(r):
        seen.append(1)
        return httpx.Response(429, headers={"retry-after": "7"}) if len(seen) < 3 else httpx.Response(200, content=b"ok")
    e = eg(h, sleep=slept.append)
    assert e.get("https://overpass-api.de/x") == b"ok" and len(seen) == 3 and slept[:2] == [7.0, 7.0]
    with pytest.raises(EgressFailed, match="kept failing"): eg(lambda r: httpx.Response(503), attempts=2).get("https://overpass-api.de/x")
    with pytest.raises(EgressFailed, match="refused"): eg(lambda r: httpx.Response(200, content=b"x" * 50), max_response_bytes=10).get("https://overpass-api.de/x")
    with pytest.raises(EgressFailed, match="HTTP 404"): eg(lambda r: httpx.Response(404)).get("https://overpass-api.de/x")


# ---- pure helpers
def test_geometry_contains_respects_holes_and_multipolygons_and_bbox_of():
    assert op.geometry_contains(SQUARE, 5, 5) and not op.geometry_contains(SQUARE, 11, 5)
    assert not op.geometry_contains(HOLE, 5, 5) and op.geometry_contains(HOLE, 2, 2)
    assert op.geometry_contains({"type": "MultiPolygon", "coordinates": [SQUARE["coordinates"], [[[20, 20], [20, 21], [21, 21], [21, 20], [20, 20]]]]}, 20.5, 20.5)
    assert op.geometry_contains(None, 99, 99) and op.bbox_of(SQUARE) == (0.0, 0.0, 10.0, 10.0)


def test_diff_and_text_match_the_original_monitor_format():
    ch = op.diff_tags({"name": "A", "x": "1"}, {"name": "B", "y": "2"})
    assert [c["op"] for c in ch] == ["CHANGED", "REMOVED", "ADDED"]
    assert op.changes_text(ch) == "CHANGED name: 'A' -> 'B' | REMOVED x=1 | ADDED y=2" and op.changes_text([]) == "NO TAG CHANGES"


def test_query_for_a_relation_and_for_a_drawn_box():
    assert "relation(2027346);map_to_area" in op.overpass_query({"relation_id": 2027346}, "2026-11-21T00:00:00Z")
    q = op.overpass_query({"bbox": [1, 2, 3, 4]}, "2026-11-21T00:00:00Z")
    assert "node(1.000000,2.000000,3.000000,4.000000)" in q and "map_to_area" not in q


# ---- the source, against a fake internet
HIST = {
    ("node", 5): """<osm><node id="5" version="1" timestamp="2026-11-10T00:00:00Z" user="a" uid="1" changeset="11" lat="3.0" lon="3.0"><tag k="name" v="Old"/></node>
                       <node id="5" version="2" timestamp="2026-11-21T10:00:00Z" user="b" uid="2" changeset="22" lat="3.003" lon="3.0"><tag k="name" v="New"/><tag k="military" v="yes"/></node></osm>""",
    ("way", 8): """<osm><way id="8" version="1" timestamp="2026-11-01T00:00:00Z" user="a" uid="1" changeset="33"><tag k="highway" v="track"/></way>
                      <way id="8" version="2" timestamp="2026-11-21T11:00:00Z" user="c" uid="3" changeset="44"><tag k="highway" v="road"/></way></osm>""",
}
ELEMENTS = [
    {"type": "node", "id": 5, "version": 2, "lat": 3.003, "lon": 3.0, "timestamp": "2026-11-21T10:00:00Z", "tags": {"name": "New"}},
    {"type": "way", "id": 8, "version": 2, "center": {"lat": 2.0, "lon": 2.0}, "timestamp": "2026-11-21T11:00:00Z", "tags": {}},
    {"type": "node", "id": 9, "version": 1, "lat": 50.0, "lon": 50.0, "timestamp": "2026-11-21T12:00:00Z", "user": "z", "uid": 9, "changeset": 55, "tags": {"name": "Outside"}},
    {"type": "node", "id": 10, "version": 1, "lat": 5.0, "lon": 5.0, "timestamp": "2026-11-21T12:30:00Z", "user": "y", "uid": 8, "changeset": 66, "tags": {"name": "InHole"}},
]


def fake_net(log=None):
    def h(r):
        u = str(r.url)
        if log is not None: log.append(u)
        if r.method == "POST":
            return httpx.Response(200, json={"elements": ELEMENTS})
        if "/history" in u:
            kind, oid = u.split("/")[-3], int(u.split("/")[-2])
            return httpx.Response(200, content=HIST[(kind, oid)].encode())
        if "/changesets" in u:
            ids = r.url.params["changesets"].split(",")
            return httpx.Response(200, content=("<osm>" + "".join(f'<changeset id="{i}"><tag k="comment" v="c{i}"/></changeset>' for i in ids) + "</osm>").encode())
        return httpx.Response(404)
    return h


def test_source_collects_per_version_edits_filters_by_shape_and_measures_node_displacement_per_version():
    log = []
    src = op.OverpassSource(eg(fake_net(log)), "https://overpass-api.de/api/interpreter", "https://api.openstreetmap.org/api/0.6")
    area = {"area_id": "a1", "geometry": HOLE, "bbox": [0, 0, 10, 10]}
    edits, results = src.fetch_changes([area], datetime(2026, 11, 20, tzinfo=UTC))
    got = {(e["type"], e["osm_id"], e["version"]): e for e in edits}
    assert set(got) == {("node", 5, 2), ("way", 8, 2)}                    # node 9 is outside, node 10 is inside the hole, v1 rows are older than the cutoff
    n = got[("node", 5, 2)]
    assert 330 < n["displacement_m"] < 340 and n["comment"] == "c22" and n["area_ids"] == ["a1"]
    assert "CHANGED name: 'Old' -> 'New'" in n["tag_changes"] and "ADDED military=yes" in n["tag_changes"]
    assert got[("way", 8, 2)]["displacement_m"] is None and got[("way", 8, 2)]["lat"] == 2.0     # a way has no per-version position
    assert results == [{"area_id": "a1", "ok": True, "found": 2, "error": ""}]
    assert sum("/changesets" in u for u in log) == 1                        # all comments in one batch, not one request each


def test_one_area_failing_does_not_stop_the_other_and_an_object_in_two_areas_is_fetched_once():
    log = []
    def h(r):
        if r.method == "POST" and b"relation%2899%29" in r.content.replace(b"(", b"%28").replace(b")", b"%29"):
            return httpx.Response(200, content=b"not json")
        return fake_net(log)(r)
    src = op.OverpassSource(eg(h, attempts=1), "https://overpass-api.de/api/interpreter", "https://api.openstreetmap.org/api/0.6")
    good = {"area_id": "g", "geometry": SQUARE, "bbox": [0, 0, 10, 10]}
    also = {"area_id": "h", "geometry": SQUARE, "bbox": [0, 0, 10, 10]}
    bad = {"area_id": "b", "relation_id": 99}
    edits, results = src.fetch_changes([good, also, bad], datetime(2026, 11, 20, tzinfo=UTC))
    assert {r["area_id"]: r["ok"] for r in results} == {"g": True, "h": True, "b": False}
    assert all(e["area_ids"] == ["g", "h"] for e in edits) and sum("/history" in u for u in log) == 2


def test_history_budget_marks_the_area_failed_instead_of_hammering_osm():
    src = op.OverpassSource(eg(fake_net()), "https://overpass-api.de/api/interpreter", "https://api.openstreetmap.org/api/0.6", max_history_calls=1)
    edits, results = src.fetch_changes([{"area_id": "a", "geometry": SQUARE, "bbox": [0, 0, 10, 10]}], datetime(2026, 11, 20, tzinfo=UTC))
    assert not results[0]["ok"] and "budget" in results[0]["error"]
    assert any(e["osm_id"] == 8 and e["tag_changes"] == "HISTORY BUDGET EXCEEDED" for e in edits)


def test_per_area_since_filters_shared_objects_to_the_areas_own_window():
    log = []
    src = op.OverpassSource(eg(fake_net(log)), "https://overpass-api.de/api/interpreter", "https://api.openstreetmap.org/api/0.6")
    a1 = {"area_id": "a1", "geometry": SQUARE, "bbox": [0, 0, 10, 10], "since": datetime(2026, 11, 21, 10, 30, tzinfo=UTC)}
    a2 = {"area_id": "a2", "geometry": SQUARE, "bbox": [0, 0, 10, 10], "since": datetime(2026, 11, 20, 0, 0, tzinfo=UTC)}
    edits, results = src.fetch_changes([a1, a2], datetime(2026, 11, 20, 0, 0, tzinfo=UTC))
    got = {(e["type"], e["osm_id"], e["version"]): e for e in edits}
    assert got[("node", 5, 2)]["area_ids"] == ["a2"]               # 10:00Z is before a1's 10:30Z window, so only a2 receives it
    assert got[("way", 8, 2)]["area_ids"] == ["a1", "a2"]          # 11:00Z is in both windows
    assert all(r["ok"] for r in results)


def test_queries_ask_overpass_for_the_full_metadata():
    """`out meta tags` silently drops the metadata (the later verbosity wins): no version, time or editor came back and every edit was lost.
    Found only against the real Overpass; a fake network cannot show it."""
    for area in ({"relation_id": 5}, {"bbox": [1, 2, 3, 4]}):
        q = op.overpass_query(area, "2026-01-01T00:00:00Z")
        assert q.rstrip().endswith("out meta center;")
        assert "tags;" not in q


# ----------------------------------------------------------------------------------------------------------------------------- huge histories
def _history_xml(kind: str, versions: int, members: int) -> bytes:
    """What the OSM API sends for one object: every version, each with its member list (a border relation has a thousand of each)."""
    body = []
    for v in range(1, versions + 1):
        inner = "".join(f'<member type="way" ref="{i}" role="outer"/>' for i in range(members)) if kind == "relation" else "".join(f'<nd ref="{i}"/>' for i in range(members))
        body.append(f'<{kind} id="9" visible="true" version="{v}" changeset="{v}" timestamp="2026-11-{(v % 28) + 1:02d}T10:00:00Z" user="u{v % 3}" uid="{v % 3}">{inner}'
                    f'<tag k="name" v="Border {v}"/><tag k="boundary" v="administrative"/></{kind}>')
    return ('<?xml version="1.0"?><osm version="0.6">' + "".join(body) + "</osm>").encode()


def test_a_history_is_read_as_a_stream_the_same_result_with_memory_that_does_not_grow_with_the_member_lists():
    import tracemalloc
    small = op.parse_history(_history_xml("relation", 3, 4), "relation")
    assert [(v["v"], v["u"], v["cs"], v["tags"]["name"]) for v in small] == [(1, "u1", "1", "Border 1"), (2, "u2", "2", "Border 2"), (3, "u0", "3", "Border 3")]
    assert all(v["tags"]["boundary"] == "administrative" and v["lat"] is None for v in small)
    node = op.parse_history(b'<osm><node id="1" version="2" lat="28.5" lon="77.25" user="a" uid="1" changeset="5" timestamp="2026-01-01T00:00:00Z"><tag k="amenity" v="x"/></node></osm>', "node")
    assert node[0]["lat"] == 28.5 and node[0]["lon"] == 77.25 and node[0]["tags"] == {"amenity": "x"}
    xml = _history_xml("relation", 200, 1500)                                       # ~14 MB: a tree of it would need 10 times that
    tracemalloc.start()
    out = op.parse_history(xml, "relation")
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert len(out) == 200 and peak < len(xml) * 0.5, f"peak {peak / 1e6:.1f} MB for {len(xml) / 1e6:.1f} MB of XML"


def test_an_answer_over_the_per_call_limit_is_refused_as_too_large_not_as_a_site_failure():
    from ingestion_service.infrastructure.egress import ResponseTooLarge
    eg = Egress({"api.openstreetmap.org"}, "t", min_interval_s=0, attempts=1, transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"x" * 1000)))
    assert len(eg.get("https://api.openstreetmap.org/a")) == 1000
    with pytest.raises(ResponseTooLarge) as e:
        eg.get("https://api.openstreetmap.org/a", max_bytes=100)
    assert isinstance(e.value, EgressFailed)
    eg2 = Egress({"api.openstreetmap.org"}, "t", min_interval_s=0, attempts=1, max_response_bytes=50, transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"x" * 1000)))
    with pytest.raises(ResponseTooLarge):
        eg2.get("https://api.openstreetmap.org/a", max_bytes=10**9)                  # a call can lower the limit, never raise it above the client's own


class _Eg:
    def __init__(self, exc=None, xml=b""): self.exc, self.xml, self.calls = exc, xml, []
    def get(self, url, **kw):
        self.calls.append(kw)
        if self.exc:
            raise self.exc
        return self.xml


def test_a_monster_history_is_reported_without_a_comparison_instead_of_failing_the_area():
    from ingestion_service.infrastructure.egress import ResponseTooLarge
    src = op.OverpassSource(_Eg(ResponseTooLarge("too big")), "https://o", "https://api.openstreetmap.org/api/0.6", history_max_bytes=1000)
    el = {"type": "relation", "id": 270056, "version": 1614, "timestamp": "2026-11-23T04:00:00Z", "user": "mapper", "uid": 7, "changeset": 99, "tags": {"name": "LAC"}}
    out = src._edits_of(el, ["a1"], "2026-11-22T00:00:00Z")
    assert len(out) == 1 and out[0]["tag_changes"] == "HISTORY TOO LARGE TO COMPARE" and out[0]["changes"] == [] and out[0]["version"] == 1614
    assert out[0]["editor"] == "mapper" and out[0]["name"] == "LAC" and out[0]["area_ids"] == ["a1"] and out[0]["displacement_m"] is None
    assert src.too_large == ["relation/270056"]
    assert src._edits_of(dict(el, timestamp="2026-11-01T00:00:00Z"), ["a1"], "2026-11-22T00:00:00Z") == []          # older than the window: nothing to report
    assert src.egress.calls[0]["max_bytes"] == 1000                                                                   # the history request carries its own, lower limit


def test_other_failures_still_fail_the_area_as_before():
    src = op.OverpassSource(_Eg(EgressFailed("HTTP 500")), "https://o", "https://api.openstreetmap.org/api/0.6")
    el = {"type": "node", "id": 5, "version": 3, "timestamp": "2026-11-23T04:00:00Z", "lat": 1, "lon": 2}
    with pytest.raises(EgressFailed):
        src._edits_of(el, ["a1"], "2026-11-22T00:00:00Z")


def test_comments_never_hold_up_a_run_after_repeated_failures_or_too_long():
    from ingestion_service.infrastructure.egress import EgressFailed
    from ingestion_service.workers import osm_overpass as ov
    calls = []
    class Eg:
        def get(self, url, **kw):
            calls.append(kw.get("attempts")); raise EgressFailed("429")
    src = ov.OverpassSource(Eg(), "https://o", "https://api")
    src._load_comments([str(i) for i in range(1000)])
    assert len(calls) == 3 and set(calls) == {2}                  # gave up after 3 failed batches, two tries each
    assert src._comments.get("0") == ""                            # the edit is still stored, with an empty comment


def test_outline_stitches_closed_relation_ways_into_polygon():
    from ingestion_service.workers import osm_snapshot
    xml = b"""<?xml version="1.0"?><osm>
      <node id="1" lat="34.0" lon="78.0"/><node id="2" lat="34.0" lon="79.0"/>
      <node id="3" lat="35.0" lon="79.0"/><node id="4" lat="35.0" lon="78.0"/>
      <way id="10"><nd ref="1"/><nd ref="2"/></way>
      <way id="11"><nd ref="3"/><nd ref="2"/></way>
      <way id="12"><nd ref="3"/><nd ref="4"/><nd ref="1"/></way>
      <relation id="99" version="1"><member type="way" ref="10" role="outer"/><member type="way" ref="11" role="outer"/><member type="way" ref="12" role="outer"/></relation>
    </osm>"""
    class Eg:
        def get(self, url, **kw): return xml
    out = osm_snapshot.outline(Eg(), "https://api", 99)
    assert out["found"] is True
    assert out["geometry"]["type"] == "Polygon"
    assert out["geometry"]["coordinates"][0][0] == out["geometry"]["coordinates"][0][-1]


def test_point_in_area_double_verifies_coordinates_inside_relation_polygon():
    poly = {"type": "Polygon", "coordinates": [[[78.0, 34.0], [79.0, 34.0], [79.0, 35.0], [78.0, 35.0], [78.0, 34.0]]]}
    area = {"area_id": "r2713465", "relation_id": 2713465, "geometry": poly, "bbox": [34.0, 78.0, 35.0, 79.0]}
    assert op.point_in_area(area, 34.5, 78.5) is True
    assert op.point_in_area(area, 36.5, 81.0) is False
    assert op.point_in_area(area, 0.0, 0.0) is False
