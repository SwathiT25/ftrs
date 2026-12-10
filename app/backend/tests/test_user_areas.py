import base64
import io

import pytest

from adsb_backend import user_areas as ua
from adsb_backend import zone_alerts as za
from adsb_backend import alert_config as ac


def poly(*pts):                       # (lat, lon) pairs -> [[lon, lat], ...]
    return [[lo, la] for la, lo in pts]


SQUARE = poly((41.8, 86.1), (41.8, 86.35), (41.6, 86.35), (41.6, 86.1))


# ── geometry ────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_circle_and_polygon_normalise():
    c = ua.normalize_area({"shape": "circle", "lat": 41.7, "lon": 86.27, "radius_km": 10})
    assert c["shape"] == "circle" and c["radius_km"] == 10 and 300 < c["area_km2"] < 330
    assert c["geometry"]["coordinates"][0][0] == c["geometry"]["coordinates"][0][-1]
    p = ua.normalize_area({"shape": "polygon", "coordinates": SQUARE})
    assert p["shape"] == "polygon" and p["radius_km"] is None and len(p["geometry"]["coordinates"][0]) == 5
    assert 430 < p["area_km2"] < 490            # about 20.8 km x 22.2 km


@pytest.mark.parametrize("d,msg", [
    ({"shape": "circle", "lat": 95, "lon": 0, "radius_km": 5}, "latitude"),
    ({"shape": "circle", "lat": 10, "lon": 10, "radius_km": 0}, "radius"),
    ({"shape": "circle", "lat": 10, "lon": 10, "radius_km": 900}, "radius"),
    ({"shape": "polygon", "coordinates": [[0, 0], [1, 1]]}, "3 different"),
    ({"shape": "polygon", "coordinates": [[0, 0], [1, 1], [2, 2]]}, "no size"),
    ({"shape": "polygon", "coordinates": [[0, 0], [2, 2], [2, 0], [0, 2]]}, "crosses itself"),
    ({"shape": "polygon", "coordinates": [[170, 0], [-170, 0], [-170, 5], [170, 5]]}, "date line"),
    ({"shape": "polygon", "coordinates": [[0, 0], [200, 1], [1, 1]]}, "Longitude"),
    ({"shape": "polygon", "coordinates": [[0, "x"], [1, 1], [1, 0]]}, "not a number"),
    ({"shape": "blob"}, "circle"),
])
def test_bad_shapes_are_refused_with_a_message(d, msg):
    with pytest.raises(ua.AreaError, match=msg):
        ua.normalize_area(d)


def _circle_pts(n, r=1.0, cx=0.0, cy=0.0):
    import math
    return [[cx + r * math.cos(i / n * 2 * math.pi), cy + r * math.sin(i / n * 2 * math.pi)] for i in range(n)]


def test_vertex_limit_drawn_shapes_are_refused_imports_are_simplified():
    pts = _circle_pts(6000, r=0.5)
    with pytest.raises(ua.AreaError, match="at most 5,000"):
        ua.normalize_area({"shape": "polygon", "coordinates": pts})
    a = ua.normalize_area({"shape": "polygon", "coordinates": pts}, simplify=True)
    assert len(a["geometry"]["coordinates"][0]) - 1 <= ua.MAX_VERTICES and a["warnings"] and "Simplified from 6,000" in a["warnings"][0]
    assert 9000 < a["area_km2"] < 9800                                                       # the circle of radius 0.5 deg is ~9,500 km2: shape kept


# ── import ──────────────────────────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("fmt", ["csv", "xlsx", "geojson", "kml"])
def test_every_template_imports_cleanly(fmt):
    make, _, fname = ua.TEMPLATES[fmt]
    r = ua.parse_import(fname, make())
    assert not r["errors"], r["errors"]
    assert sorted(a["shape"] for a in r["areas"]) == ["circle", "polygon"]
    assert all(a["name"] for a in r["areas"])


def test_csv_reports_each_bad_row_and_keeps_the_good_ones():
    data = b"name,type,center_lat,center_lon,radius_km,polygon\nGood,circle,10,20,5,\nBad radius,circle,10,20,9999,\nTwist,polygon,,,,0 0; 2 2; 2 0; 0 2\nNo type,,,,,1 1; 1 2; 2 2\n"
    r = ua.parse_import("x.csv", data)
    assert [a["name"] for a in r["areas"]] == ["Good", "No type"]
    assert len(r["errors"]) == 2 and "row 3" in r["errors"][0]["item"]


def test_geojson_multipolygon_point_and_collection():
    gj = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"name": "Two parts"}, "geometry": {"type": "MultiPolygon", "coordinates": [[SQUARE + [SQUARE[0]]], [[[1, 1], [1, 2], [2, 2], [1, 1]]]]}},
        {"type": "Feature", "properties": {"name": "Ring", "radius_km": 12}, "geometry": {"type": "Point", "coordinates": [86, 41]}},
        {"type": "Feature", "properties": {"name": "No radius"}, "geometry": {"type": "Point", "coordinates": [86, 41]}}]}
    import json
    r = ua.parse_import("a.geojson", json.dumps(gj).encode())
    assert [a["name"] for a in r["areas"]] == ["Two parts", "Ring"]
    assert r["areas"][0]["geometry"]["type"] == "MultiPolygon" and r["areas"][0]["parts"] == 2         # one geofence, two parts
    assert len(r["errors"]) == 1 and "radius_km" in r["errors"][0]["message"]


def test_kml_with_doctype_is_refused():
    evil = b'<?xml version="1.0"?><!DOCTYPE kml [<!ENTITY x "boom">]><kml><Placemark><name>&x;</name></Placemark></kml>'
    with pytest.raises(ua.AreaError, match="DOCTYPE"):
        ua.parse_import("e.kml", evil)


def test_file_limits_and_types():
    with pytest.raises(ua.AreaError):
        ua.parse_import("a.csv", b"")
    with pytest.raises(ua.AreaError, match="larger"):
        ua.parse_import("a.csv", b"x" * (ua.MAX_IMPORT_BYTES + 1))
    with pytest.raises(ua.AreaError, match="Use a"):
        ua.parse_import("a.shp", b"abc")
    with pytest.raises(ua.AreaError, match="header"):
        ua.parse_import("a.csv", b"foo,bar\n1,2\n")
    with pytest.raises(ua.AreaError):
        ua.parse_import("a.xlsx", b"not a workbook")


def test_import_keeps_at_most_the_limit():
    rows = "name,type,center_lat,center_lon,radius_km,polygon\n" + "".join(f"c{i},circle,10,20,5,\n" for i in range(60))
    r = ua.parse_import("a.csv", rows.encode())
    assert len(r["areas"]) == ua.MAX_IMPORT_AREAS and any("first" in e["message"] for e in r["errors"])


# ── runtime: containment, approaching, and the zone engine ──────────────────────────────────────────────────────────
def area_set():
    c = ua.normalize_area({"shape": "circle", "lat": 41.7, "lon": 86.27, "radius_km": 10})
    p = ua.normalize_area({"shape": "polygon", "coordinates": SQUARE})
    rows = [{"id": 1, "name": "Ring", "owner_email": "a@x", **c}, {"id": 2, "name": "Box", "owner_email": "a@x", **p}]
    return ua.AreaSet(rows)


def test_containing():
    s = area_set()
    ids = ["area:1", "area:2"]
    assert s.containing(41.7, 86.27, ids) == ["area:1", "area:2"]
    assert s.containing(41.7, 86.12, ids) == ["area:2"]              # inside the box, 12 km from the centre: outside the circle
    assert s.containing(41.7, 87.5, ids) == []
    assert s.containing(41.7, 86.27, ["area:99"]) == []


def test_approaching_needs_closing_in_and_the_band():
    s = area_set()
    ids = ["area:1"]
    assert s.approaching(41.7, 86.27 + 0.2, 270, 0, ids) == ["area:1"]    # ~16 km from the centre, ~6 km off the edge, heading west
    assert s.approaching(41.7, 86.27 + 0.2, 90, 0, ids) == []             # heading away
    assert s.approaching(41.7, 86.27 + 0.2, 90, -800, ids) == ["area:1"]  # descending steeply counts like GEO-001
    assert s.approaching(41.7, 86.27 + 1.0, 270, 0, ids) == []            # ~83 km: outside the 25 km band
    assert s.approaching(41.7, 86.27, 270, 0, ids) == []                  # inside is not "approaching"


def _rule(**kw):
    return {"events": list(za.EVENTS), "categories": ["any"], "cooldown_minutes": 1, **kw}


def test_zone_engine_approach_fires_once_per_approach():
    from datetime import datetime, timedelta, timezone
    t0 = datetime(2026, 10, 22, 6, 0, tzinfo=timezone.utc)
    rule, rec = _rule(), {"hex": "abc", "aircraft_category": "Military"}
    ev, st = za.step(rule, rec, None, [], t0, near_ids=["area:1"])
    assert [e["event"] for e in ev] == ["approach"]
    ev, st = za.step(rule, rec, st, [], t0 + timedelta(minutes=5), near_ids=["area:1"])
    assert ev == []                                                       # still approaching: no repeat
    ev, st = za.step(rule, rec, st, [], t0 + timedelta(minutes=10), near_ids=[])   # moved away: re-armed
    assert ev == [] and not st["near"]
    ev, st = za.step(rule, rec, st, [], t0 + timedelta(minutes=15), near_ids=["area:1"])
    assert [e["event"] for e in ev] == ["approach"]


def test_zone_engine_approach_not_fired_unless_wanted_and_not_when_inside():
    rec = {"hex": "abc", "aircraft_category": "Military"}
    assert za.step(_rule(events=["enter"]), rec, None, [], near_ids=["area:1"])[0] == []
    ev, st = za.step(_rule(), rec, None, ["area:1"], near_ids=["area:1"])
    assert [e["event"] for e in ev] == ["enter"]


# ── KMZ, KML detail, holes, parts, schedules in files ──────────────────────────────────────────────────────────────
KML_RICH = """<kml xmlns="http://www.opengis.net/kml/2.2"><Document><Folder><name>F</name>
<Placemark><name>Donut</name><TimeSpan><begin>2026-10-20T04:30:00Z</begin><end>2026-10-20T07:30:00Z</end></TimeSpan>
<Polygon><outerBoundaryIs><LinearRing><coordinates>80,20,0 82,20,0 82,22,0 80,22,0 80,20,0</coordinates></LinearRing></outerBoundaryIs>
<innerBoundaryIs><LinearRing><coordinates>80.5,20.5,0 81.5,20.5,0 81.5,21.5,0 80.5,21.5,0 80.5,20.5,0</coordinates></LinearRing></innerBoundaryIs></Polygon></Placemark>
<Placemark><name>Line</name><LineString><coordinates>80,20 81,21</coordinates></LineString></Placemark>
<Placemark><name>Multi</name><MultiGeometry><Polygon><outerBoundaryIs><LinearRing><coordinates>70,10 71,10 71,11 70,11 70,10</coordinates></LinearRing></outerBoundaryIs></Polygon>
<Polygon><outerBoundaryIs><LinearRing><coordinates>72,10 73,10 73,11 72,11 72,10</coordinates></LinearRing></outerBoundaryIs></Polygon></MultiGeometry></Placemark>
<Placemark><name>Own dates</name><ExtendedData><Data name="effective_dates"><value>22/10/2026 to 23/10/2026</value></Data><Data name="timezone"><value>UTC</value></Data></ExtendedData>
<Polygon><outerBoundaryIs><LinearRing><coordinates>60,10 61,10 61,11 60,11 60,10</coordinates></LinearRing></outerBoundaryIs></Polygon></Placemark>
</Folder></Document></kml>""".encode()


def kmz_of(*files):
    import io, zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files:
            z.writestr(name, data)
    return buf.getvalue()


def test_kml_holes_parts_timespan_lines_and_own_schedule():
    r = ua.parse_import("a.kml", KML_RICH)
    by = {a["name"]: a for a in r["areas"]}
    assert sorted(by) == ["Donut", "Multi", "Own dates"]
    d = by["Donut"]
    assert d["holes"] == 1 and d["geometry"]["type"] == "Polygon" and len(d["geometry"]["coordinates"]) == 2
    assert 34000 < d["area_km2"] < 35500                                  # 2x2 deg minus a 1x1 hole = 3 sq deg, ~34,700 km2 at 21N
    assert d["schedule"] == {"dates": ["2026-10-20"], "start": "10:00", "end": "13:00", "tz": "IST"}     # TimeSpan read in the default zone
    assert by["Multi"]["parts"] == 2 and by["Multi"]["schedule"] is None
    assert by["Own dates"]["schedule"] == {"dates": ["2026-10-22", "2026-10-23"], "start": None, "end": None, "tz": "UTC"}
    assert len(r["errors"]) == 1 and "line cannot be a geofence" in r["errors"][0]["message"]


def test_kmz_is_read_like_a_kml_and_its_other_files_are_ignored():
    r = ua.parse_import("areas.kmz", kmz_of(("images/pin.png", b"\x89PNG" * 50), ("doc.kml", KML_RICH)))
    assert sorted(a["name"] for a in r["areas"]) == ["Donut", "Multi", "Own dates"] and r["format"] == "kmz"
    ua.parse_import("areas.kmz", kmz_of(("other/place.kml", KML_RICH)))                        # no doc.kml: the first .kml is used
    for bad, msg in ((b"not a zip", "valid KMZ"), (kmz_of(("a.txt", b"x")), "no .kml"),
                     (kmz_of(*[(f"f{i}.png", b"x") for i in range(25)]), "at most 20"),
                     (kmz_of(("doc.kml", b"x" * 1000)).replace(b"x" * 10, b"x" * 10), None)):
        if msg:
            with pytest.raises(ua.AreaError, match=msg):
                ua.parse_import("a.kmz", bad)


def test_kmz_unpacked_size_is_limited(monkeypatch):
    monkeypatch.setattr(ua, "MAX_KMZ_UNPACKED", 5000)
    with pytest.raises(ua.AreaError, match="unpacks to more than"):
        ua.parse_import("a.kmz", kmz_of(("doc.kml", b"<kml>" + b" " * 6000 + b"</kml>")))


def test_kml_doctype_inside_a_kmz_is_still_refused():
    with pytest.raises(ua.AreaError, match="DOCTYPE"):
        ua.parse_import("a.kmz", kmz_of(("doc.kml", b'<!DOCTYPE kml [<!ENTITY a "b">]><kml/>')))


def test_csv_and_geojson_carry_effective_dates_and_times():
    csv_data = (b"name,type,center_lat,center_lon,radius_km,polygon,effective_dates,start_time,end_time,timezone\n"
                b"A,circle,10,20,5,,\"20/10/2026, 21/10/2026\",1000,1300,IST\n"
                b"B,circle,10,20,5,,,,,\n"
                b"C,circle,10,20,5,,20/10/2026,10:00,,\n"
                b"D,circle,10,20,5,,,10:00,13:00,\n")
    r = ua.parse_import("a.csv", csv_data)
    by = {a["name"]: a for a in r["areas"]}
    assert by["A"]["schedule"] == {"dates": ["2026-10-20", "2026-10-21"], "start": "10:00", "end": "13:00", "tz": "IST"}
    assert by["B"]["schedule"] is None
    assert sorted(e["item"] for e in r["errors"]) == ["row 4 (C)", "row 5 (D)"]                  # one time without the other / times without dates
    gj = {"type": "Feature", "properties": {"name": "G", "effective_dates": "2026-10-20", "start_time": "09:00", "end_time": "10:30"},
          "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]], [[0.2, 0.2], [0.4, 0.2], [0.4, 0.4], [0.2, 0.4], [0.2, 0.2]]]}}
    import json
    g = ua.parse_import("g.geojson", json.dumps(gj).encode(), tz="UTC")["areas"][0]
    assert g["schedule"] == {"dates": ["2026-10-20"], "start": "09:00", "end": "10:30", "tz": "UTC"} and g["holes"] == 1


def test_bad_zone_for_the_import_is_a_message():
    with pytest.raises(ua.AreaError, match="IST or UTC"):
        ua.parse_import("a.csv", b"name\nx\n", tz="PST")


def test_holes_outside_the_outline_are_dropped_with_a_warning():
    a = ua.normalize_area({"shape": "polygon", "parts": [{"outer": SQUARE, "holes": [poly((10, 10), (10, 11), (11, 11), (11, 10))]}]})
    assert a["holes"] == 0 and any("not inside" in w for w in a["warnings"])


def test_areaset_respects_holes_and_parts():
    donut = ua.normalize_area({"shape": "polygon", "parts": [{"outer": poly((20, 80), (20, 82), (22, 82), (22, 80)),
                                                              "holes": [poly((20.5, 80.5), (20.5, 81.5), (21.5, 81.5), (21.5, 80.5))]}]})
    multi = ua.normalize_area({"shape": "polygon", "parts": [{"outer": poly((10, 70), (10, 71), (11, 71), (11, 70))}, {"outer": poly((10, 72), (10, 73), (11, 73), (11, 72))}]})
    s = ua.AreaSet([{"id": 1, "name": "D", "owner_email": "a", **donut}, {"id": 2, "name": "M", "owner_email": "a", **multi}])
    ids = ["area:1", "area:2"]
    assert s.containing(20.2, 80.2, ids) == ["area:1"]                    # in the ring of the donut
    assert s.containing(21.0, 81.0, ids) == []                            # in the hole: outside
    assert s.containing(10.5, 70.5, ids) == ["area:2"] and s.containing(10.5, 72.5, ids) == ["area:2"] and s.containing(10.5, 71.5, ids) == []
    assert s.approaching(21.0, 81.4, 270, 0, ["area:1"]) == ["area:1"]     # in the hole, ~10 km from its rim, heading for the middle: approaching
    assert 0 < s.boundary_km(s.by_id["area:1"], 21.0, 81.0) < 80


def test_self_crossing_check_is_fast_and_right_for_big_rings():
    import time
    ring = _circle_pts(4000, r=1.0)
    ring = ring + [ring[0]]
    t0 = time.time()
    assert not ua.self_intersects(ring) and time.time() - t0 < 2
    bow = [[0, 0], [2, 2], [2, 0], [0, 2], [0, 0]]
    assert ua.self_intersects(bow)


def test_templates_include_the_schedule_columns_and_a_kmz_template():
    r = ua.parse_import("t.csv", ua.template_csv())
    assert not r["errors"] and [a["schedule"] for a in r["areas"]][0] is None and r["areas"][1]["schedule"]["start"] == "10:00"
    for fmt, name in (("kmz", "areas_template.kmz"), ("xlsx", "x.xlsx"), ("geojson", "x.geojson"), ("kml", "x.kml")):
        make, _, fname = ua.TEMPLATES[fmt]
        res = ua.parse_import(fname if fmt == "kmz" else name, make())
        sched = sorted((a["schedule"] is not None) for a in res["areas"])
        assert not res["errors"] and sched == [False, True], fmt                                  # one example with the 20-21 Oct window, one always active
        assert [a["schedule"] for a in res["areas"] if a["schedule"]][0] == {"dates": ["2026-10-20", "2026-10-21"], "start": "10:00", "end": "13:00", "tz": "IST"}, fmt
