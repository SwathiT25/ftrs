import csv
import io
import json
import zipfile
from datetime import datetime, timezone

from adsb_backend import area_export as ae

POINTS = [[26.86, 82.57], [25.56, 88.11], [21.17, 86.62], [21.2, 81.96]]       # lat, lon
FLIGHTS = [
    {"hex": "7a3071", "callsign": "PLA1", "aircraft_category": "Military", "lat": 25.0, "lon": 85.0, "alt_baro": 18000, "ground_speed": 400.5,
     "timestamp": "2026-10-22T11:39:00+00:00", "squawk": "-", "nav_modes": ["autopilot"], "weird": {"a": 1}, "callsign_note": "=HYPERLINK(\"x\")"},
    {"hex": "7A3071", "callsign": "DUP", "lat": 1, "lon": 1},                     # same aircraft again: dropped
    {"hex": "760a05", "callsign": "@evil", "aircraft_category": "UAV", "lat": 24.0, "lon": 84.0, "alt_baro": "ground", "updated_at": "2026-10-22T11:40:00+00:00"},
]
REGISTRY = {"7A3071": {"owner": "PLAAF", "typecode": "Y20", "category": "Military", "category_source": "feed", "verified_at": datetime(2026, 10, 1, tzinfo=timezone.utc)}}


OBS = [
    {"id": 1, "hex": "7a3071", "callsign": "PLA1", "lat": 25.0, "lon": 85.0, "alt_baro": 17000, "timestamp": datetime(2026, 10, 22, 3, 0, tzinfo=timezone.utc), "nav": ["x"]},
    {"id": 2, "hex": "7a3071", "callsign": "PLA1", "lat": 40.0, "lon": 100.0, "alt_baro": 30000, "timestamp": datetime(2026, 10, 22, 5, 0, tzinfo=timezone.utc)},
    {"id": 3, "hex": "760a05", "callsign": "@evil", "lat": 24.0, "lon": 84.0, "timestamp": datetime(2026, 10, 22, 4, 0, tzinfo=timezone.utc)},
]


def build(obs=OBS, note=""):
    data, stem = ae.build_zip("My area #1", POINTS, 324303.1, 2337.0, FLIGHTS, REGISTRY, obs, "22/10/2026", note, now=datetime(2026, 10, 22, 12, 0, tzinfo=timezone.utc))
    return zipfile.ZipFile(io.BytesIO(data)), stem


def sheet_rows(z, stem, sheet):
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(z.read(f"{stem}_aircraft.xlsx")), read_only=True)
    return [list(r) for r in wb[sheet].iter_rows(values_only=True)]


def test_zip_has_polygon_excel_geojson_and_readme_only():
    z, stem = build()
    assert stem == "My_area_1"
    assert sorted(z.namelist()) == sorted(["README.txt", f"{stem}_polygon.geojson", f"{stem}_aircraft.xlsx", f"{stem}_aircraft.geojson"])    # no CSV any more
    poly = json.loads(z.read(f"{stem}_polygon.geojson"))
    ring = poly["geometry"]["coordinates"][0]
    assert ring[0] == ring[-1] and len(ring) == 5 and [82.57, 26.86] in ring                            # lon, lat order, closed
    assert sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:])) > 0                          # counter-clockwise
    assert poly["properties"]["area_km2"] == 324303.1 and poly["properties"]["aircraft_inside"]["total"] == 2


def test_current_position_sheet_has_all_fields_registry_and_defused_text():
    z, stem = build()
    rows = sheet_rows(z, stem, ae.SHEET_CURRENT)
    head = rows[0]
    recs = [dict(zip(head, r)) for r in rows[1:]]
    assert [r["hex"] for r in recs] == ["7a3071", "760a05"]                                            # duplicate hex dropped
    r = recs[0]
    assert r["registry_owner"] == "PLAAF" and r["registry_typecode"] == "Y20" and str(r["registry_verified_at"]).startswith("2026-10-01")
    assert r["lat"] == 25.0 and r["alt_baro"] == 18000 and r["export_polygon"] == "My area #1" and r["export_observed_at"] == "2026-10-22T11:39:00+00:00"
    assert json.loads(r["nav_modes"]) == ["autopilot"] and json.loads(r["weird"]) == {"a": 1}
    assert r["callsign_note"].startswith("'=") and recs[1]["callsign"] == "'@evil" and r["squawk"] == "-"
    assert head[:2] == ["hex", "callsign"] and head[-2:] == ["export_polygon", "export_observed_at"] and head.index("registry_owner") > head.index("weird")


def test_observations_sheet_lists_every_observation_marked_inside_or_outside():
    z, stem = build()
    rows = sheet_rows(z, stem, ae.SHEET_OBS)
    head = rows[0]
    recs = [dict(zip(head, r)) for r in rows[1:]]
    assert len(recs) == 3 and head[:2] == ["hex", "callsign"] and head[-1] == "inside_polygon"
    assert [r["inside_polygon"] for r in recs] == [True, False, True]                                  # (25,85) and (24,84) inside, (40,100) far outside
    assert recs[0]["timestamp"] == "2026-10-22T03:00:00+00:00" and json.loads(recs[0]["nav"]) == ["x"] and recs[2]["callsign"] == "'@evil"


def test_summary_vertices_and_note():
    z, stem = build(note="cut here")
    summ = dict((r[0], r[1]) for r in sheet_rows(z, stem, "Polygon") if r[0])
    assert summ["Aircraft listed"] == 2 and summ["Observations listed"] == 3 and summ["Observations inside polygon"] == 2
    assert summ["Observations day (UTC)"] == "22/10/2026" and summ["Observations note"] == "cut here"
    assert len(sheet_rows(z, stem, "Vertices")) == 5
    assert "cut here" in z.read("README.txt").decode()


def test_aircraft_geojson_is_current_only_and_an_empty_area_still_exports():
    z, stem = build()
    gj = json.loads(z.read(f"{stem}_aircraft.geojson"))
    assert len(gj["features"]) == 2 and gj["features"][0]["geometry"]["coordinates"] == [85.0, 25.0] and gj["features"][0]["properties"]["callsign"] == "PLA1"
    data, stem = ae.build_zip("", POINTS, 10, 5, [], None, [], "22/10/2026")
    z = zipfile.ZipFile(io.BytesIO(data))
    assert stem == "polygon" and json.loads(z.read("polygon_polygon.geojson"))["properties"]["aircraft_inside"]["total"] == 0
    assert len(sheet_rows(z, "polygon", ae.SHEET_CURRENT)) <= 1 and len(sheet_rows(z, "polygon", ae.SHEET_OBS)) <= 1


def test_point_in_polygon():
    assert ae.point_in_polygon(25, 85, POINTS) and not ae.point_in_polygon(40, 100, POINTS)
