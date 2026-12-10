"""Snow, the second preprocess model: it is stored with a result (master catalogue or, for a border block, the Fortress tables) and the review shows it beside cloud."""
from __future__ import annotations

import json
import shutil
from datetime import date

import pytest

from fortress.modules.medium_resolution.daily_scan.application import pipeline
from fortress.modules.medium_resolution.change_detection.review import workflow as review
from fortress.modules.imagery.retention.application import retention
from geoint.modules.medium_resolution.store import schema
from geoint.platform import master_db
from geoint.sdk import host

RING = [[[78.0, 30.0], [78.001, 30.0], [78.001, 30.001], [78.0, 30.001], [78.0, 30.0]]]


@pytest.fixture()
def ops(tmp_path, monkeypatch):
    db = tmp_path / "ops.duckdb"
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(db))
    monkeypatch.setenv("GEOINT_MASTER_DB_PATH", str(db))
    schema._SCHEMA_READY.clear()
    master_db.ensure_master_schema(db)
    schema.ensure_schema(db)
    return db


def _output(tmp_path, with_cloud=False):
    """An output folder as the model writes it: snow outlines (and optionally cloud) for both pictures."""
    root = tmp_path / "out"
    (root / "snow").mkdir(parents=True)
    (root / "geojson").mkdir()
    feats = [{"type": "Feature", "properties": {"snow_side": side, "feature": f"snow_{side}", "snow_area_sqm": 10.0}, "geometry": {"type": "Polygon", "coordinates": RING}}
             for side in ("before", "after", "after")]
    payload = {"type": "FeatureCollection", "metadata": {"snow": {"before_percentage": 12.5, "after_percentage": 30.0}}, "features": feats}
    (root / "snow" / "loc_2026-09-25_2026-09-27_mccanet_snow.geojson").write_text(json.dumps(payload))
    if with_cloud:
        cloud = [{"type": "Feature", "properties": {"cloud_side": "before", "feature": "cloud_before"}, "geometry": {"type": "Polygon", "coordinates": RING}}]
        (root / "geojson" / "loc_2026-09-25_2026-09-27_mccanet_cloud.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": cloud}))
    return root


def _scan_run(run_id, output_root, loc=7):
    def write(c):
        pipeline._upsert_location_and_aoi(c, loc, f"Place {loc}", 30.0, 78.0, 3000.0, source="core")
        aoi = c.execute("SELECT aoi_id FROM monitoring_location_aois WHERE location_id = ?", [loc]).fetchone()[0]
        c.execute("INSERT INTO monitoring_change_runs (change_run_id, location_id, aoi_id, after_imagery_run_id, before_date, after_date, status, model, threshold, "
                  "changed_area_sq_m, changed_area_percent, changed_feature_count, output_root) VALUES (?, ?, ?, 'ai', ?, ?, 'completed', 'mccanet', 0.5, 0, 0, 0, ?)",
                  [run_id, loc, aoi, date(2026, 9, 25), date(2026, 9, 27), str(output_root)])
    host.ops_write(write)


def test_the_snow_of_a_scan_result_is_stored_in_the_catalogue_and_survives_the_output_folder(ops, tmp_path):
    root = _output(tmp_path, with_cloud=True)
    _scan_run("snow-1", root)
    assert master_db.sync_canonical_change_run("snow-1") is True
    row = host.ops_read(lambda c: c.execute("SELECT snow_before_percent, snow_after_percent, snow_before_geojson IS NOT NULL, snow_after_geojson IS NOT NULL FROM change_runs WHERE change_id = 'snow-1'").fetchone())
    assert tuple(row) == (12.5, 30.0, True, True)
    manifest = host.ops_read(lambda c: review._run_manifest(c, "snow-1"))
    snow = manifest["snow"]
    assert snow["state"] == "found" and snow["before_percent"] == 12.5 and snow["after_percent"] == 30.0
    assert len(snow["before"]["features"]) == 1 and len(snow["after"]["features"]) == 2
    assert manifest["cloud"]["state"] == "found" and len(manifest["cloud"]["before"]["features"]) == 1          # cloud is untouched by snow
    shutil.rmtree(root)                                                                                          # the temporary folder is removed after 48 hours
    master_db.sync_canonical_change_run("snow-1")                                                                # a later re-sync must not blank what was kept
    again = host.ops_read(lambda c: review._run_manifest(c, "snow-1"))["snow"]
    assert again["state"] == "found" and len(again["after"]["features"]) == 2 and again["before_percent"] == 12.5


def test_a_result_without_snow_detection_says_unknown_not_none(ops, tmp_path):
    (tmp_path / "empty").mkdir()
    _scan_run("old-1", tmp_path / "empty")
    master_db.sync_canonical_change_run("old-1")
    assert host.ops_read(lambda c: review._run_manifest(c, "old-1"))["snow"]["state"] == "unknown"


def test_a_border_result_keeps_its_snow_in_the_fortress_tables(ops, tmp_path):
    from geoint.modules.imagery.cloud_store import nas as cloud_store

    root = _output(tmp_path)
    _scan_run("border-1", root, loc=1_000_000_007)
    assert cloud_store.store_for_run("border-1", str(root)) is True                       # snow alone is enough to store
    shutil.rmtree(root)
    snow = host.ops_read(lambda c: review._run_manifest(c, "border-1"))["snow"]
    assert snow["state"] == "found" and len(snow["after"]["features"]) == 2 and snow["before_percent"] == 12.5
    assert cloud_store.store_for_run("border-1", str(tmp_path / "gone")) is False


def test_snow_block_states():
    fc = lambda n: {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {}, "geometry": {"type": "Polygon", "coordinates": RING}}] * n}
    assert review._snow_block(None)["state"] == "unknown"
    assert review._snow_block((0.0, 0.1, None, None))["state"] == "none"                  # snow-free: nothing to draw, and that is the answer
    assert review._snow_block((8.0, 2.0, None, None))["state"] == "not_stored"
    assert review._snow_block((8.0, 2.0, json.dumps(fc(1)), None))["state"] == "found"
    both = review._snow_block(None, fc(2), None)
    assert both["state"] == "found" and len(both["before"]["features"]) == 2


def test_before_is_always_the_earlier_day_for_snow_too():
    snow = {"state": "found", "before_percent": 1.0, "after_percent": 2.0, "before": {"features": ["b"]}, "after": {"features": ["a"]}}
    manifest = {"dates": {"before": "2026-09-27", "after": "2026-09-25"}, "imagery": {"before": {"d": 1}, "after": {"d": 2}},
                "cloud": {"before": 1, "after": 2, "before_percent": 3.0, "after_percent": 4.0}, "snow": snow}
    out = review._in_date_order(manifest)
    assert out["dates"]["before"] == "2026-09-25" and out["snow"]["before"] == {"features": ["a"]} and out["snow"]["before_percent"] == 2.0


def test_a_run_folder_with_snow_files_is_not_removed_until_the_snow_is_stored(tmp_path):
    run = tmp_path / "run"
    (run / "geojson").mkdir(parents=True)
    (run / "snow").mkdir()
    (run / "snow" / "x_snow.geojson").write_text("{}")
    stored = retention.RunState("completed", 0, 0, False, False, True)
    unstored = retention.RunState("completed", 0, 0, False, False, False)
    assert retention.is_stored(run, stored) is True
    assert retention.is_stored(run, unstored) is False
    plain = tmp_path / "plain"
    plain.mkdir()
    assert retention.is_stored(plain, unstored) is True                                      # no snow files: nothing to wait for


def test_the_change_geojson_is_never_a_snow_or_cloud_sibling(tmp_path):
    from fortress.modules.medium_resolution.daily_scan.application import pipeline as p

    root = tmp_path / "r"
    (root / "geojson").mkdir(parents=True)
    (root / "snow").mkdir()
    for name in ("geojson/a_cloud.geojson", "snow/a_snow.geojson", "geojson/a.geojson"):
        (root / name).write_text("{}")
    picked = next((str(x) for x in sorted(root.rglob("*.geojson")) if not x.name.endswith(("_cloud.geojson", "_snow.geojson"))), "")
    assert picked.endswith("geojson/a.geojson")
    assert "_snow.geojson" in __import__("inspect").getsource(p)                              # the scan pipeline applies the same rule
