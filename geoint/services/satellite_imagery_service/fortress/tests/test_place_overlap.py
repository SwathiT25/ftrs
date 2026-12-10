"""A new area that overlaps places already monitored is reported (how much, by whom, how much is new) and needs the person's confirmation."""
from __future__ import annotations

import json

import pytest
from fastapi import HTTPException
from shapely.geometry import Point

from fortress.api import routes as api
from fortress.modules.imagery.places.domain import overlap
from geoint.modules.medium_resolution.store import schema
from fortress.modules.medium_resolution.daily_scan.application.pipeline import _circle_geojson
from geoint.sdk import scope


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "ops.duckdb"
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(path))
    monkeypatch.setenv("FORTRESS_LOCK_DIR", str(tmp_path / "locks"))
    schema.ensure_schema(path)

    def seed(c):
        for lid, name, lat, lon, source, active in ((1, "Alpha", 34.0, 78.0, "ui", True), (2, "Beta", 34.0, 78.05, "ui", True), (3, "Retired", 20.0, 70.0, "ui", False),
                                                    (1000000001, "Border block", 34.0, 78.0, "border", True)):
            c.execute("INSERT INTO monitoring_locations (location_id, location_key, location_name, active, source, created_at, updated_at) VALUES (?,?,?,?,?,now(),now())",
                      [lid, name.lower().replace(" ", ""), name, active, source])
            c.execute("INSERT INTO monitoring_location_aois (aoi_id, location_id, version, center_lat, center_lon, radius_m, geometry_type, circle_geojson, square_geojson, aoi_geojson, "
                      "square_mode, source, effective_from_utc, active, created_at) VALUES (?,?,1,?,?,3000,'circle','{}','{}',?,'bounding','ui',now(),TRUE,now())",
                      [f"a{lid}", lid, lat, lon, json.dumps(_circle_geojson(lat, lon, 3000))])
    schema.with_ops_write(seed)
    return path


def _analyse(**kw):
    return schema.with_ops_read(lambda c: overlap.analyse(c, **kw))


def test_far_away_area_does_not_overlap(db):
    r = _analyse(lat=10.0, lon=10.0, radius_m=3000)
    assert r["overlaps"] is False and r["places"] == [] and r["already_monitored_pct"] == 0 and r["message"] == ""


def test_partial_overlap_says_how_much_is_already_monitored(db):
    r = _analyse(lat=34.0, lon=78.03, radius_m=3000)               # about 3 km east of Alpha: shares a lens of ground with Alpha and Beta
    assert r["overlaps"] and not r["fully_covered"]
    assert {p["name"] for p in r["places"]} == {"Alpha", "Beta"}
    assert 0 < r["already_monitored_pct"] < 100 and r["uncovered_km2"] > 0
    assert abs(r["already_monitored_km2"] + r["uncovered_km2"] - r["new_area_km2"]) < 0.01
    assert "already monitored" in r["message"] and "Add it anyway?" in r["message"]


def test_the_same_ground_is_fully_covered_and_inactive_or_border_places_do_not_count(db):
    r = _analyse(lat=34.0, lon=78.0, radius_m=1500)                # inside Alpha (a border block sits on the same spot but is not a place)
    assert r["fully_covered"] and [p["name"] for p in r["places"]] == ["Alpha"] and r["already_monitored_pct"] > 98
    assert _analyse(lat=20.0, lon=70.0, radius_m=2000)["overlaps"] is False       # the only place there is switched off


def test_a_drawn_polygon_is_compared_the_same_way(db):
    square = Point(78.0, 34.0).buffer(0.01, 4)                     # a small diamond inside Alpha
    assert _analyse(polygon=square)["fully_covered"]


def test_a_person_only_learns_the_names_of_places_they_may_see(db):
    token = scope.set_scope(scope.Scope(actor="user:x", locations=frozenset({1}), enforcing=True, user_id="x"))
    try:
        r = _analyse(lat=34.0, lon=78.03, radius_m=3000)
    finally:
        scope.reset_scope(token)
    by_visible = {p["visible"]: p for p in r["places"]}
    assert by_visible[True]["name"] == "Alpha" and by_visible[False]["name"] is None and by_visible[False]["location_id"] is None
    assert "Beta" not in r["message"] and "monitored by someone else" in r["message"]


def test_the_gate_asks_for_confirmation_once_and_lets_a_confirmed_add_through(db):
    with pytest.raises(HTTPException) as caught:
        api._overlap_gate(34.0, 78.03, 3000, None, confirmed=False)
    detail = caught.value.detail
    assert caught.value.status_code == 409 and detail["code"] == "overlap" and detail["places"] and detail["message"]
    api._overlap_gate(34.0, 78.03, 3000, None, confirmed=True)       # confirmed: no error
    api._overlap_gate(10.0, 10.0, 3000, None, confirmed=False)       # no overlap: no question
