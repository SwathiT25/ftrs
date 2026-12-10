"""Exact-km border corridor: buffer on the ground, split at the India outline, measured in km² (no tiles)."""
from __future__ import annotations

import pytest
from shapely.geometry import box, mapping

from geoint.modules.nightlight.application import corridor

# a straight border along 77 E from 30 N to 31 N; India is the land west of it
INDIA = box(70.0, 20.0, 77.0, 40.0)
LINE = {"type": "LineString", "coordinates": [[77.0, 30.0], [77.0, 31.0]]}


def test_corridor_sides_are_the_asked_distance_on_the_ground():
    parts = corridor.parts_for(LINE, INDIA, 2.0, 0.5)
    assert set(parts) == {"india", "foreign"}
    # ~111 km of border (+ the round ends): a 2 km side is ~222 km2 inside India, a 0.5 km side ~55 km2 outside
    assert corridor.area_km2(parts["india"]) == pytest.approx(111.2 * 2.0, rel=0.04)
    assert corridor.area_km2(parts["foreign"]) == pytest.approx(111.2 * 0.5, rel=0.06)
    assert parts["india"].bounds[2] <= 77.0 + 1e-9 and parts["foreign"].bounds[0] >= 77.0 - 1e-9


def test_a_side_set_to_zero_is_left_out_and_bounds_are_checked():
    assert set(corridor.parts_for(LINE, INDIA, 1.0, 0)) == {"india"}
    assert corridor.parts_for(LINE, INDIA, 0, 0) == {}
    with pytest.raises(ValueError):
        corridor.parts_for(LINE, INDIA, 501, 1)


def test_preview_sums_areas_and_returns_outlines():
    p = corridor.preview({"X": corridor.parts_for(LINE, INDIA, 1.0, 1.0)})
    assert p["km2"]["total"] == pytest.approx(p["km2"]["india"] + p["km2"]["foreign"])
    assert p["geometry"]["india"]["type"] in ("Polygon", "MultiPolygon") and p["per_border"]["X"]["india"] > 0


def test_india_outline_repairs_a_bow_tie():
    bad = {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [2, 2], [2, 0], [0, 2], [0, 0]]]}}
    assert not corridor.india_outline([bad]).is_empty
    assert corridor.india_outline([{"geometry": mapping(INDIA)}]).bounds == INDIA.bounds


def test_night_light_has_its_own_database_and_copies_old_rows_once(tmp_path, monkeypatch):
    import duckdb

    from geoint.modules.nightlight.infrastructure import db

    ops = tmp_path / "ops.duckdb"
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(ops))
    monkeypatch.setenv("GEOINT_MASTER_DB_PATH", str(tmp_path / "master.duckdb"))
    monkeypatch.delenv("GEOINT_NIGHTLIGHT_DB_PATH", raising=False)
    from geoint.modules.medium_resolution.store import schema

    schema._SCHEMA_READY.clear()
    schema.ensure_schema(ops)
    db._READY.clear()
    # an operations database as an earlier build left it: the region table lived there
    c = duckdb.connect(str(ops))
    c.execute("CREATE TABLE monitoring_nightlight_regions (region_id INTEGER PRIMARY KEY, name VARCHAR NOT NULL, kind VARCHAR NOT NULL, geometry_json VARCHAR NOT NULL, center_lat DOUBLE NOT NULL, center_lon DOUBLE NOT NULL, watched BOOLEAN NOT NULL DEFAULT FALSE, created_by VARCHAR, created_at TIMESTAMP NOT NULL)")
    c.execute("INSERT INTO monitoring_nightlight_regions VALUES (1, 'Old region', 'preset', '{}', 1.0, 2.0, TRUE, NULL, now())")
    c.close()
    assert db.nightlight_db_path() == tmp_path / "nightlight.duckdb"
    assert db.nl_read(lambda x: x.execute("SELECT name FROM monitoring_nightlight_regions").fetchall()) == [("Old region",)]        # copied
    db.nl_write(lambda x: x.execute("DELETE FROM monitoring_nightlight_regions"))
    db._READY.clear()
    assert db.nl_read(lambda x: x.execute("SELECT COUNT(*) FROM monitoring_nightlight_regions").fetchone()[0]) == 1               # empty again: copied again (only into an empty table)
    tables = {r[0] for r in db.nl_read(lambda x: x.execute("SELECT table_name FROM information_schema.tables").fetchall())}
    assert {"nightlight_nights", "nightlight_place_stats", "monitoring_nightlight_runs", "monitoring_nightlight_events", "monitoring_nightlight_settings"} <= tables
    assert not any(t.startswith("monitoring_locations") for t in tables)                                                                 # none of medium resolution's tables are in it
    db._READY.clear()
