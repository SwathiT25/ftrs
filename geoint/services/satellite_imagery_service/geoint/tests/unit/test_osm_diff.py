"""OSM diff parser and change extractor: osmChange XML in, reportable changes out (no network, no database)."""
from __future__ import annotations

import gzip
import io

import pytest

from geoint.modules.osm.change_detection.extractor import extract_changes, summarize
from geoint.modules.osm.diff_processing.osc_parser import BadDiff, iter_elements, parse_bytes
from geoint.modules.osm.domain.rules import categories_of

OSC = b"""<?xml version='1.0' encoding='UTF-8'?>
<osmChange version="0.6" generator="test">
 <create>
  <node id="1" version="1" timestamp="2026-11-24T10:00:00Z" uid="9" user="a" changeset="77" lat="34.10" lon="77.50"/>
  <node id="2" version="1" timestamp="2026-11-24T10:00:00Z" user="a" changeset="77" lat="34.11" lon="77.52"/>
  <node id="3" version="1" timestamp="2026-11-24T10:00:00Z" user="a" changeset="77" lat="34.12" lon="77.50"/>
  <node id="4" version="1" lat="10.0" lon="10.0"><tag k="military" v="bunker"/></node>
  <way id="100" version="1" timestamp="2026-11-24T10:00:01Z" user="a" changeset="77">
   <nd ref="1"/><nd ref="2"/><nd ref="3"/><nd ref="1"/>
   <tag k="building" v="yes"/>
  </way>
  <way id="101" version="2" changeset="77"><nd ref="1"/><nd ref="2"/><tag k="highway" v="track"/></way>
 </create>
 <modify>
  <way id="102" version="5"><nd ref="2"/><nd ref="3"/><tag k="barrier" v="fence"/><tag k="name" v="x"/></way>
  <relation id="500" version="3"><member type="way" ref="100" role="outer"/><tag k="boundary" v="administrative"/></relation>
 </modify>
 <delete>
  <way id="103" version="9"/>
  <node id="9" version="4" lat="0" lon="0"/>
  <way id="104" version="2"><tag k="highway" v="primary"/></way>
 </delete>
</osmChange>"""


def test_parser_reads_every_element_with_its_action_and_data():
    els = parse_bytes(OSC)
    assert [(e.action, e.type, e.id) for e in els] == [
        ("create", "node", 1), ("create", "node", 2), ("create", "node", 3), ("create", "node", 4), ("create", "way", 100), ("create", "way", 101),
        ("modify", "way", 102), ("modify", "relation", 500), ("delete", "way", 103), ("delete", "node", 9), ("delete", "way", 104)]
    n1 = els[0]
    assert (n1.lat, n1.lon, n1.version, n1.changeset, n1.user) == (34.10, 77.50, 1, 77, "a")
    way = els[4]
    assert way.nodes == (1, 2, 3, 1) and way.tags == {"building": "yes"}
    assert els[7].members[0].role == "outer" and els[7].members[0].ref == 100


def test_gzip_and_stream_forms_give_the_same_elements():
    assert parse_bytes(gzip.compress(OSC)) == parse_bytes(OSC)
    assert len(list(iter_elements(io.BytesIO(OSC)))) == 11


def test_parser_drops_nodes_that_are_not_on_earth_and_junk_ids():
    bad = b"""<osmChange><create><node id="1" lat="95" lon="10"/><node id="2" lat="x" lon="1"/><node id="-3" lat="1" lon="1"/><node id="4" lat="1" lon="1"/></create></osmChange>"""
    assert [e.id for e in parse_bytes(bad)] == [4]


@pytest.mark.parametrize("data", [b"", b"<osm></osm>", b"<osmChange><create>", b"not xml"])
def test_parser_refuses_documents_that_are_not_osm_changes(data):
    with pytest.raises(BadDiff):
        parse_bytes(data)


def test_rules_pick_the_most_specific_category():
    assert categories_of({"highway": "track"}) == ["road"]
    assert categories_of({"military": "bunker", "building": "yes"})[0] == "military"
    assert categories_of({"highway": "footway"}) == []                 # not a listed road class
    assert categories_of({"building": "no"}) == []
    assert categories_of({"aeroway": "runway", "building": "yes"})[0] == "aeroway"


def test_extractor_reports_tagged_features_with_geometry_and_skips_plain_vertices():
    els = parse_bytes(OSC)
    ch = {(c.type, c.id): c for c in extract_changes(els)}
    assert set(ch) == {("node", 4), ("way", 100), ("way", 101), ("way", 102), ("relation", 500), ("way", 104)}
    assert ch[("way", 100)].category == "structure" and ch[("way", 100)].geometry["type"] == "Polygon"
    assert ch[("way", 101)].category == "road" and ch[("way", 101)].geometry["type"] == "LineString"
    assert ch[("way", 101)].bbox == (77.5, 34.1, 77.52, 34.11)
    assert ch[("node", 4)].category == "military" and ch[("node", 4)].geometry == {"type": "Point", "coordinates": [10.0, 10.0]}
    assert ch[("way", 102)].category == "barrier" and ch[("way", 102)].action == "modify"
    assert ch[("relation", 500)].category == "border" and ch[("relation", 500)].geometry is None
    assert ch[("way", 104)].action == "delete" and ch[("way", 104)].geometry is None        # a delete has no nodes in the diff


def test_extractor_filters_by_category_and_area_and_uses_a_node_lookup():
    els = parse_bytes(OSC)
    assert {c.id for c in extract_changes(els, categories={"road"})} == {101, 104}
    near_ladakh = extract_changes(els, bbox=(77.0, 34.0, 78.0, 35.0))
    assert {c.id for c in near_ladakh} == {100, 101, 102, 500, 104}                            # node 4 (10, 10) is outside; no-position changes are kept
    only_known = extract_changes(parse_bytes(b"""<osmChange><modify><way id="7"><nd ref="50"/><nd ref="51"/><tag k="highway" v="primary"/></way></modify></osmChange>"""), node_lookup={50: (1.0, 2.0), 51: (1.5, 2.5)})
    assert only_known[0].bbox == (1.0, 2.0, 1.5, 2.5)


def test_summary_counts_by_action_type_and_category():
    els = parse_bytes(OSC)
    s = summarize(els, extract_changes(els))
    assert s.elements == 11 and s.by_action == {"create": 6, "modify": 2, "delete": 3} and s.by_type["way"] == 5
    assert s.changes == 6 and s.by_category["road"] == 2
