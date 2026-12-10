"""The trend reads the canonical change store: import copies and re-runs of the same pair never count twice, and the polygons are the same rows."""
from __future__ import annotations

import pytest

from geoint.modules.medium_resolution.store import schema
from geoint.modules.medium_resolution.trend_analysis import series as service
from geoint.platform import master_db


@pytest.fixture
def conn(tmp_path, monkeypatch):
    path = tmp_path / "master.duckdb"
    monkeypatch.setenv("GEOINT_MASTER_DB_PATH", str(path))
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(path))
    monkeypatch.setenv("FORTRESS_LOCK_DIR", str(tmp_path / "locks"))
    try:
        master_db.ensure_master_runtime(path)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"master schema unavailable here: {exc}")

    def seed(c):
        c.execute("INSERT INTO locations (location_id, location_name, center_lat, center_lon, radius_m) VALUES (1, 'A', 28, 94, 1000)")
        run = ("INSERT INTO change_runs (change_id, location_id, before_date, after_date, status, model_name, changed_area_sq_m, total_area_sq_m, storage_pool, created_at) "
               "VALUES (?, 1, ?, ?, ?, ?, ?, ?, 'live', ?)")
        rows = [
            ("core:1", "2026-01-01", "2026-02-01", "completed", "historical", 100.0, 5000.0, "2026-03-01"),
            ("pre-change-1", "2026-01-01", "2026-02-01", "completed", "preingested", 0.0, 5000.0, "2026-03-02"),   # zero-area import copy of the same pair
            ("chat:1", "2026-02-01", "2026-03-01", "completed", "mccanet", 40.0, 5000.0, "2026-04-01"),
            ("scan:1", "2026-02-01", "2026-03-01", "completed", "mccanet", 60.0, 5000.0, "2026-04-02"),             # the same pair again, newer: replaces the older one
            ("scan:2", "2026-02-15", "2026-03-01", "completed", "mccanet", 10.0, 5000.0, "2026-04-03"),             # a different before date: a different comparison, adds up
            ("bad:1", "2026-03-01", "2026-04-01", "failed", "mccanet", 999.0, 5000.0, "2026-04-04"),                # not completed: ignored
        ]
        for r in rows:
            c.execute(run, list(r))
        wkt = "POLYGON ((94 28, 94.001 28, 94.001 28.001, 94 28))"
        for fid, cid in (("f1", "core:1"), ("f2", "scan:1"), ("f3", "chat:1"), ("f4", "pre-change-1")):
            c.execute("INSERT INTO change_features (feature_id, change_id, location_id, feature_index, feature_type, area_sq_m, geometry_wkt) VALUES (?, ?, 1, 1, 'change', 5, ?)", [fid, cid, wkt])
        c.execute("INSERT INTO change_features (feature_id, change_id, location_id, feature_index, feature_type, area_sq_m, geometry_wkt) VALUES ('cl1', 'core:1', 1, 2, 'cloud', 5, ?)", [wkt])
    schema.with_ops_write(seed)
    return schema.with_ops_read(lambda c: c)  # only to keep the fixture shape; queries below use their own read


def _read(fn):
    return schema.with_ops_read(fn)


def test_series_counts_each_comparison_once(conn):
    series, total = _read(lambda c: service._canonical_series(c, 1, "2026-01-01", "2026-12-31"))
    assert series == {"2026-02-01": [100.0, 1.0], "2026-03-01": [70.0, 2.0]}      # 60 (newest of the repeated pair) + 10 (other before date)
    assert total == 5000.0                                                          # no mosaics: the runs' own total area


def test_window_and_total_fallbacks(conn):
    series, _ = _read(lambda c: service._canonical_series(c, 1, "2026-02-15", "2026-12-31"))
    assert list(series) == ["2026-03-01"]
    series, total = _read(lambda c: service._canonical_series(c, 999, "2026-01-01", "2026-12-31"))
    assert series == {} and total == 0.0


def test_polygons_follow_the_same_runs_and_skip_clouds(conn):
    daily, cumulative, areas, _cum_areas, counts = _read(lambda c: service._timeline_geometry_series(c, 1, "2026-01-01", "2026-12-31"))
    assert counts == {"2026-02-01": 1, "2026-03-01": 1}       # one polygon from core:1 (its cloud polygon and the import copy are not counted); scan:1 only (not the older chat:1)
    assert set(daily) == {"2026-02-01", "2026-03-01"}


def test_live_polygons_are_stored_once_from_the_run_geojson(conn):
    """A scan keeps its polygons as GeoJSON in the run; the trend reads change_features, so they are copied there (idempotent, only runs with none)."""
    import json

    def seed(c):
        geo = {"type": "FeatureCollection", "features": [
            {"type": "Feature", "properties": {"changed_area_sqm": 12.5}, "geometry": {"type": "Polygon", "coordinates": [[[94, 28], [94.001, 28], [94.001, 28.001], [94, 28]]]}},
            {"type": "Feature", "properties": {}, "geometry": {"type": "Polygon", "coordinates": [[[94.01, 28], [94.011, 28], [94.011, 28.001], [94.01, 28]]]}}]}
        c.execute("INSERT INTO change_runs (change_id, location_id, before_date, after_date, status, model_name, changed_area_sq_m, change_geojson, storage_pool) "
                  "VALUES ('live-run', 1, '2026-05-01', '2026-05-02', 'completed', 'mccanet', 50, ?, 'live')", [json.dumps(geo)])
        return master_db.backfill_canonical_live_polygons(c), master_db.backfill_canonical_live_polygons(c)
    first, second = schema.with_ops_write(seed)
    assert (first, second) == (2, 0)
    rows = _read(lambda c: c.execute("SELECT feature_type, area_sq_m, geometry_wkt FROM change_features WHERE change_id = 'live-run' ORDER BY feature_index").fetchall())
    assert [r[:2] for r in rows] == [("change", 12.5), ("change", 0.0)] and rows[0][2].startswith("POLYGON")


def test_polygons_fall_back_to_the_fortress_tables_when_the_run_geojson_is_empty(conn):
    def seed(c):
        c.execute("INSERT INTO change_runs (change_id, location_id, before_date, after_date, status, model_name, changed_area_sq_m, change_geojson, storage_pool) "
                  "VALUES ('empty-geo', 1, '2026-06-01', '2026-06-02', 'completed', 'mccanet', 70, '{\"type\":\"FeatureCollection\",\"features\":[]}', 'live')")
        c.execute("INSERT INTO monitoring_change_features (feature_id, change_run_id, feature_index, feature_class, area_sq_m, geometry_wkt, properties_json) "
                  "VALUES ('empty-geo:feature:1', 'empty-geo', 1, 'Infrastructure', 70, 'POLYGON ((94 28, 94.001 28, 94.001 28.001, 94 28))', '{}')")
        return master_db.backfill_canonical_live_polygons(c), master_db.backfill_canonical_live_polygons(c)
    assert schema.with_ops_write(seed) == (1, 0)
    assert _read(lambda c: c.execute("SELECT feature_class, area_sq_m FROM change_features WHERE change_id = 'empty-geo'").fetchall()) == [("Infrastructure", 70.0)]
