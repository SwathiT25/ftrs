"""A fresh chatbot comparison is kept in change_runs / change_features, once, so the trend, the timeline and the next question all see it."""
from __future__ import annotations

import json

import duckdb
import pytest

from geoint.modules.assistant.infrastructure import change_store
from geoint.modules.medium_resolution.store import schema
from geoint.platform import master_db


@pytest.fixture
def master(tmp_path, monkeypatch):
    path = tmp_path / "master.duckdb"
    monkeypatch.setenv("GEOINT_MASTER_DB_PATH", str(path))
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(path))
    monkeypatch.setenv("FORTRESS_LOCK_DIR", str(tmp_path / "locks"))
    try:
        master_db.ensure_master_runtime(path)
    except Exception as exc:  # noqa: BLE001 - the spatial extension may not be installable offline
        pytest.skip(f"master schema unavailable here: {exc}")
    schema._SCHEMA_READY.discard(path.resolve())
    schema.with_ops_write(lambda c: c.execute("INSERT INTO locations (location_id, location_name, center_lat, center_lon, radius_m) VALUES (7, 'Asaphila', 28, 94, 3000)"))
    return path


def _result(areas=(100.0, 250.0), cached=False):
    feats = [{"type": "Feature", "properties": {"changed_area_sqm": a},
              "geometry": {"type": "Polygon", "coordinates": [[[94.0, 28.0], [94.001, 28.0], [94.001, 28.001], [94.0, 28.0]]]}} for a in areas]
    return {
        "flow": "live",
        "fact": {"location_id": 7, "pre_date": "2026-01-01", "post_date": "2026-02-01", "total_region_area_sqkm": 28.0,
                 "area_changed_sqm": sum(areas), "change_percentage": 0.5, "cached": cached, "before_mosaic_id": 999, "after_mosaic_id": 1000},
        "result": {"geojson": {"type": "FeatureCollection", "features": feats}, "geojson_stats": {"valid_area_sqkm": 27.0},
                   "model": "mccanet", "threshold": 0.5, "output_dir": ""},
    }


def _rows(sql, *params):
    return schema.with_ops_read(lambda c: c.execute(sql, list(params)).fetchall())


def test_fresh_result_is_stored_once_with_its_polygons(master):
    cid = change_store.store_chat_change_result(_result(), owner="alice", message_id="m1")
    assert cid == "chat:7:2026-01-01:2026-02-01:mccanet"
    run = _rows("SELECT location_id, before_date, after_date, status, model_name, changed_area_sq_m, feature_count, storage_pool, "
                "before_mosaic_id, total_area_sq_m FROM change_runs WHERE change_id = ?", cid)[0]
    assert run[0] == 7 and str(run[1]) == "2026-01-01" and str(run[2]) == "2026-02-01" and run[3:8] == ("completed", "mccanet", 350.0, 2) + ("live",)
    assert run[8] is None                                    # a mosaic that is not in the core table is stored as NULL, not refused by the foreign key
    assert run[9] == 28_000_000
    feats = _rows("SELECT feature_type, area_sq_m, geometry_wkt FROM change_features WHERE change_id = ? ORDER BY feature_index", cid)
    assert [f[:2] for f in feats] == [("change", 100.0), ("change", 250.0)] and feats[0][2].startswith("POLYGON")
    assert json.loads(_rows("SELECT change_geojson FROM change_runs WHERE change_id = ?", cid)[0][0])["features"]


def test_asking_again_updates_never_doubles(master):
    change_store.store_chat_change_result(_result((100.0, 250.0)), owner="alice", message_id="m1")
    change_store.store_chat_change_result(_result((40.0,)), owner="bob", message_id="m2")
    assert _rows("SELECT count(*) FROM change_runs")[0][0] == 1
    assert _rows("SELECT count(*), sum(area_sq_m) FROM change_features")[0] == (1, 40.0)
    assert _rows("SELECT changed_area_sq_m, feature_count FROM change_runs")[0] == (40.0, 1)


def test_a_reused_stored_result_or_unknown_place_is_not_written(master):
    assert change_store.store_chat_change_result(_result(cached=True), owner="a", message_id="m") is None
    bad = _result()
    bad["fact"]["location_id"] = None
    assert change_store.store_chat_change_result(bad, owner="a", message_id="m") is None
    assert _rows("SELECT count(*) FROM change_runs")[0][0] == 0
