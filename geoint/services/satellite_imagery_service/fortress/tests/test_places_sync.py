"""A place missing from the catalog or the chatbot's table is noticed and added; border blocks and inactive places are left alone."""
from __future__ import annotations

from datetime import datetime

import duckdb
import pytest

from fortress.modules.imagery.places.application import places_sync
from geoint.modules.medium_resolution.store import schema


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "ops.duckdb"
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(path))
    schema.ensure_schema(path)
    now = datetime(2026, 11, 1)

    def seed(c):
        c.execute("CREATE TABLE IF NOT EXISTS catalog_locations (location_id INTEGER PRIMARY KEY, location_name VARCHAR)")
        c.execute("CREATE TABLE IF NOT EXISTS locations (location_id INTEGER PRIMARY KEY, location_name VARCHAR, center_lat DOUBLE, center_lon DOUBLE, radius_m DOUBLE)")
        rows = ((1, "alpha", "Alpha", True, "ui"), (2, "beta", "Beta", True, "ui"), (3, "gamma", "Gamma", False, "ui"), (1000000001, "blk", "Border block", True, "border"))
        for lid, key, name, active, source in rows:
            c.execute("INSERT INTO monitoring_locations (location_id, location_key, location_name, active, source, created_at, updated_at) VALUES (?,?,?,?,?,?,?)", [lid, key, name, active, source, now, now])
            c.execute("INSERT INTO monitoring_location_aois (aoi_id, location_id, version, center_lat, center_lon, radius_m, geometry_type, circle_geojson, square_geojson, aoi_geojson, "
                      "square_mode, source, effective_from_utc, active, created_at) VALUES (?,?,1,30,70,3000,'circle','{}','{}','{}','bounding','ui',?,TRUE,?)", [f"a{lid}", lid, now, now])
        c.execute("INSERT INTO catalog_locations VALUES (1, 'Alpha')")                                  # Beta is missing from the catalog ...
        c.execute("INSERT INTO locations VALUES (2, 'Beta', 30, 70, 3000)")                              # ... and Alpha from the chatbot's table
    schema.with_ops_write(seed, path)
    return path


def test_drift_lists_only_active_places_and_never_border_blocks(db):
    found = schema.with_ops_read(places_sync.drift, db)
    assert [r["location_id"] for r in found["missing_catalog"]] == [2]
    assert [r["location_id"] for r in found["missing_canonical"]] == [1]
    assert places_sync.health() == {"places_missing_catalog": 1, "places_missing_canonical": 1}


def test_reconcile_adds_what_is_missing_once(db, monkeypatch):
    from geoint.platform import master_db, mosaic_catalog

    added = []
    monkeypatch.setattr(mosaic_catalog, "register_location", lambda **kw: (added.append(kw["location_id"]),
                        schema.with_ops_write(lambda c: c.execute("INSERT INTO catalog_locations VALUES (?, ?)", [kw["location_id"], kw["name"]]), db)))
    monkeypatch.setattr(master_db, "ensure_canonical_locations", lambda conn: (conn.execute("INSERT INTO locations VALUES (1, 'Alpha', 30, 70, 3000)"), 1)[1])
    assert places_sync.reconcile() == {"catalog": 1, "canonical": 1}
    assert added == [2]
    assert places_sync.health() == {"places_missing_catalog": 0, "places_missing_canonical": 0}
    assert places_sync.reconcile() == {"catalog": 0, "canonical": 0}                                    # nothing left to do


def test_one_failing_place_does_not_stop_the_others_and_the_next_round_retries(db, monkeypatch):
    from geoint.platform import mosaic_catalog

    def boom(**kw):
        raise OSError("catalog locked")
    monkeypatch.setattr(mosaic_catalog, "register_location", boom)
    assert places_sync.reconcile()["catalog"] == 0
    assert places_sync.health()["places_missing_catalog"] == 1                                        # still reported, so it is retried


def test_it_runs_at_most_once_an_hour_unless_forced(db, monkeypatch):
    calls = []
    monkeypatch.setattr(places_sync, "reconcile", lambda: calls.append(1) or {"catalog": 0, "canonical": 0})
    places_sync._last_run = 0.0
    assert places_sync.reconcile_if_due() is not None and places_sync.reconcile_if_due() is None
    assert places_sync.reconcile_if_due(force=True) is not None
    assert len(calls) == 2
