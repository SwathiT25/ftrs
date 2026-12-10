"""The marker follows the newest scan that finished completely; the history says what each scan used and found."""
from __future__ import annotations

from datetime import datetime

import pytest

from fortress.modules.medium_resolution.daily_scan.application import scan_history
from geoint.modules.medium_resolution.store import schema


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "ops.duckdb"
    schema.ensure_schema(path)
    from geoint.platform.master_db import ensure_master_schema      # the scan list reads the places' region group from the core `locations` table
    ensure_master_schema(path)
    now = datetime(2026, 11, 1)

    def seed(c):
        c.execute("INSERT INTO monitoring_locations (location_id, location_key, location_name, active, source, created_at, updated_at) VALUES (1,'a','Alpha',TRUE,'ui',?,?),(2,'b','Beta',TRUE,'ui',?,?),(3,'c','Gamma',TRUE,'ui',?,?)",
                  [now, now, now, now, now, now])
        c.execute("INSERT INTO monitoring_location_aois (aoi_id, location_id, version, center_lat, center_lon, radius_m, geometry_type, circle_geojson, square_geojson, aoi_geojson, square_mode, source, effective_from_utc, active, created_at) "
                  "VALUES ('a1',1,1,30,70,3000,'circle','{}','{}','{}','bounding','ui',?,TRUE,?)", [now, now])
        for run, day in (("r1", "2026-11-10"), ("r2", "2026-11-11"), ("r3", "2026-11-12")):
            c.execute("INSERT INTO monitoring_scan_runs (run_id, config_id, logical_local_date, status) VALUES (?, 'default', DATE '" + day + "', 'completed')", [run])
    schema.with_ops_write(seed, path)
    return path


def _item(path, item_id, run, loc, status, hour, *, error=None, change=None, imagery=None):
    t = datetime(2026, 11, 12, hour, 0, 0)
    schema.with_ops_write(lambda c: c.execute(
        "INSERT INTO monitoring_scan_items (item_id, run_id, location_id, aoi_id, status, error_code, imagery_run_id, change_run_id, started_at_utc, finished_at_utc) VALUES (?,?,?, 'a1', ?, ?, ?, ?, ?, ?)",
        [item_id, run, loc, status, error, imagery, change, t, None if status in ("queued", "running") else t]), path)


def _imagery(path, imagery_id, loc, day, provider="planet"):
    schema.with_ops_write(lambda c: c.execute(
        "INSERT INTO monitoring_imagery_runs (imagery_run_id, location_id, aoi_id, provider, requested_date, acquisition_date, status, zoom_level, artifact_root, manifest_path, created_at) "
        "VALUES (?, ?, 'a1', ?, DATE '" + day + "', DATE '" + day + "', 'completed', 15, '/x', '', ?)", [imagery_id, loc, provider, datetime(2026, 11, 12)]), path)


def _change(path, change_id, loc, before, after, before_img, after_img, pct=1.5):
    schema.with_ops_write(lambda c: c.execute(
        "INSERT INTO monitoring_change_runs (change_run_id, location_id, aoi_id, before_imagery_run_id, after_imagery_run_id, before_date, after_date, status, model, changed_area_sq_m, changed_area_percent, changed_feature_count) "
        "VALUES (?, ?, 'a1', ?, ?, DATE '" + before + "', DATE '" + after + "', 'completed', 'm', 12345, ?, 7)", [change_id, loc, before_img, after_img, pct]), path)


def test_the_marker_follows_the_last_good_scan_not_a_later_failure(db):
    _imagery(db, "i1", 1, "2026-11-10"); _imagery(db, "i2", 1, "2026-11-11")
    _change(db, "c1", 1, "2026-11-10", "2026-11-11", "i1", "i2")
    _item(db, "it1", "r2", 1, "completed", 9, change="c1", imagery="i2")
    _item(db, "it2", "r3", 1, "failed", 11, error="planet_auth")                      # newer, but failed: the picture may even exist, the scan did not finish
    m = schema.with_ops_read(lambda c: scan_history.marker_state(c), db)[1]
    assert m["state"] == "failing" and m["last_ok_date"] == "2026-11-11" and m["last_attempt_status"] == "failed" and m["last_attempt_error"] == "planet_auth"


def test_every_state(db):
    _imagery(db, "i1", 1, "2026-11-10"); _imagery(db, "i2", 1, "2026-11-11")
    _change(db, "c1", 1, "2026-11-10", "2026-11-11", "i1", "i2")
    _item(db, "ok", "r2", 1, "completed", 9, change="c1", imagery="i2")                # place 1: good, then a skipped scan -> still ok
    _item(db, "skip", "r3", 1, "skipped", 11, error="no_imagery")
    _item(db, "base", "r2", 2, "baseline_missing", 9, imagery="i1")                    # place 2: a picture but nothing to compare it with yet
    _item(db, "run", "r2", 3, "completed", 8, change=None, imagery="i1")               # place 3 was good, and is being scanned again now
    _item(db, "q", "r3", 3, "queued", 12)
    ms = schema.with_ops_read(lambda c: scan_history.marker_state(c), db)
    assert ms[1]["state"] == "ok" and ms[1]["last_ok_date"] == "2026-11-11"
    assert ms[2]["state"] == "baseline" and ms[2]["baseline_date"] == "2026-11-10" and ms[2]["last_ok_date"] is None
    assert ms[3]["state"] == "scanning"
    assert scan_history.state_for(ms, 99)["state"] == "never"                          # no scan at all
    _item(db, "cx", "r1", 1, "cancelled", 13)
    assert schema.with_ops_read(lambda c: scan_history.marker_state(c, [1]), db)[1]["state"] == "ok"      # a cancelled scan is not a failure
    assert schema.with_ops_read(lambda c: scan_history.marker_state(c, []), db) == {}


def test_a_place_whose_only_scan_failed_is_failing_not_ok(db):
    _item(db, "f", "r2", 2, "failed", 9, error="planet_quota")
    m = schema.with_ops_read(lambda c: scan_history.marker_state(c), db)[2]
    assert m["state"] == "failing" and m["last_ok_date"] is None


def test_history_says_which_area_pictures_and_what_was_found(db):
    _imagery(db, "i1", 1, "2026-11-10"); _imagery(db, "i2", 1, "2026-11-11", provider="upload")
    _change(db, "c1", 1, "2026-11-10", "2026-11-11", "i1", "i2", pct=2.25)
    _item(db, "it1", "r2", 1, "completed", 9, change="c1", imagery="i2")
    _item(db, "it2", "r3", 1, "failed", 11, error="planet_unavailable")
    rows = schema.with_ops_read(lambda c: scan_history.history(c, 1), db)
    assert [r["status"] for r in rows] == ["failed", "completed"]                      # newest first
    failed, good = rows
    assert failed["error_code"] == "planet_unavailable" and failed["change"] is None and failed["kind"] == "daily"
    assert good["aoi"] == {"aoi_id": "a1", "version": 1, "geometry_type": "circle", "center_lat": 30.0, "center_lon": 70.0, "radius_m": 3000.0}
    assert good["after_picture"]["provider"] == "upload" and good["before_picture"] == {"imagery_run_id": "i1", "provider": "planet", "date": "2026-11-10"}
    assert good["change"] == {"change_run_id": "c1", "before_date": "2026-11-10", "after_date": "2026-11-11", "status": "completed",
                              "changed_area_sq_m": 12345.0, "changed_area_percent": 2.25, "feature_count": 7}
    assert schema.with_ops_read(lambda c: scan_history.history(c, 2), db) == []


def _seed_many(db):
    _imagery(db, "i1", 1, "2026-11-10"); _imagery(db, "i2", 1, "2026-11-11")
    _change(db, "c1", 1, "2026-11-10", "2026-11-11", "i1", "i2", pct=2.25)
    _item(db, "it1", "r2", 1, "completed", 9, change="c1", imagery="i2")       # Alpha: found changes
    _item(db, "it2", "r3", 1, "failed", 11, error="planet_unavailable")        # Alpha: failed
    _item(db, "it3", "r3", 2, "completed", 10)                                  # Beta: finished, nothing compared
    _item(db, "it4", "r3", 3, "baseline_missing", 8)                           # Gamma: no earlier picture
    _item(db, "it5", "r1", 2, "running", 12)


def test_recent_lists_every_place_newest_first_with_the_place_name_and_the_chip_counts(db):
    _seed_many(db)
    out = schema.with_ops_read(lambda c: scan_history.recent(c, visible=None), db)
    assert out["total"] == 5 and [s["scan_item_id"] for s in out["scans"]][:2] == ["it5", "it2"]         # newest first (12:00 then 11:00)
    assert {s["location_name"] for s in out["scans"]} == {"Alpha", "Beta", "Gamma"}
    assert out["counts"] == {"all": 5, "finished": 2, "changes": 1, "attention": 2, "active": 1}
    change = next(s for s in out["scans"] if s["scan_item_id"] == "it1")
    assert change["change"]["changed_area_percent"] == 2.25 and change["before_picture"]["date"] == "2026-11-10" and change["after_picture"]["date"] == "2026-11-11"


def test_recent_filters_by_outcome_name_date_and_the_places_the_person_may_see(db):
    _seed_many(db)
    ids = lambda **kw: [s["scan_item_id"] for s in schema.with_ops_read(lambda c: scan_history.recent(c, **{"visible": None, **kw}), db)["scans"]]
    assert ids(outcome="changes") == ["it1"] and sorted(ids(outcome="attention")) == ["it2", "it4"] and ids(outcome="active") == ["it5"]
    assert sorted(ids(query="alp")) == ["it1", "it2"] and ids(query="  GAMMA ") == ["it4"] and ids(query="zzz") == []
    assert sorted(ids(since="2026-11-12")) == ["it2", "it3", "it4"] and sorted(ids(until="2026-11-10")) == ["it5"]
    assert sorted(ids(visible=frozenset({2}))) == ["it3", "it5"] and ids(visible=frozenset()) == []        # a person limited to Beta sees only Beta's scans
    page1 = schema.with_ops_read(lambda c: scan_history.recent(c, visible=None, limit=2, offset=0), db)
    page2 = schema.with_ops_read(lambda c: scan_history.recent(c, visible=None, limit=2, offset=2), db)
    assert len(page1["scans"]) == 2 and len(page2["scans"]) == 2 and page1["total"] == 5
    assert not {s["scan_item_id"] for s in page1["scans"]} & {s["scan_item_id"] for s in page2["scans"]}
    counted = schema.with_ops_read(lambda c: scan_history.recent(c, visible=None, outcome="changes", query="alpha"), db)
    assert counted["total"] == 1 and counted["counts"]["all"] == 2                                          # the chips keep counting the other outcomes while one is chosen


def test_border_blocks_are_not_places_and_only_appear_under_all_and_border(db):
    schema.with_ops_write(lambda c: c.execute("UPDATE monitoring_locations SET source = 'border' WHERE location_id = 3"), db)
    _seed_many(db)
    names = lambda **kw: {s["location_name"] for s in schema.with_ops_read(lambda c: scan_history.recent(c, visible=None, **kw), db)["scans"]}
    assert "Gamma" not in names(category="place")                       # a border block is not a place
    assert "Gamma" in names(category="border") and names(category="border") == {"Gamma"}
    assert "Gamma" in names()                                           # "All" shows every kind of scan
