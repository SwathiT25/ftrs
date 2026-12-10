"""Comparing two pictures without a position: same engine call, own list, limited time, never an alert or a marker."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from fortress.modules.medium_resolution.scans import place_trigger as analysis
from geoint.modules.medium_resolution.store import schema
from fortress.modules.imagery.uploads.application.imagery_upload import UploadError


def _img(path: Path, size=(64, 48), seed=0) -> Path:
    Image.fromarray(np.random.default_rng(seed).integers(0, 255, (size[1], size[0], 3), dtype=np.uint8), "RGB").save(path)
    return path


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(tmp_path / "ops.duckdb"))
    monkeypatch.setenv("FORTRESS_CHANGE_OUTPUT_ROOT", str(tmp_path / "changes"))
    schema.ensure_schema(tmp_path / "ops.duckdb")
    calls = []

    def fake_engine(cfg, pre, post, request_id, control_action=None):
        calls.append((cfg, pre, post, request_id))
        assert Path(pre["mosaic_path"]).is_file() and Path(post["mosaic_path"]).is_file()
        out = Path(cfg.output_dir) / request_id
        out.mkdir(parents=True, exist_ok=True)
        (out / "overlay.png").write_bytes(b"png")
        return {"change_percentage": 3.5, "geojson_stats": {"feature_count": 7}, "file_id": "x_before_after_m", "output_dir": str(out), "alignment": None, "georeferencing": None,
                "output_files": {"overlay": str(out / "overlay.png"), "mask": None, "outside": str(tmp_path / "elsewhere.png")}}

    monkeypatch.setattr(analysis, "run_change_detection", fake_engine)
    analysis._INFLIGHT.clear()
    return {"calls": calls, "tmp": tmp_path}


def _start(env, owner="user:ann", **kw):
    a, b = _img(env["tmp"] / f"a{len(env['calls'])}{owner[-1]}.jpg", seed=1), _img(env["tmp"] / f"b{len(env['calls'])}{owner[-1]}.png", seed=2)
    return analysis.start_unlocated(owner=owner, label=kw.pop("label", "Site visit"), before=(a.name, a), after=(b.name, b), background=False, **kw)


def test_two_plain_pictures_run_through_the_shared_engine_and_are_listed_for_their_owner(env):
    rec = _start(env)
    assert rec["status"] == "completed" and rec["kind"] == "unlocated"
    assert rec["stats"]["change_percentage"] == 3.5 and rec["stats"]["feature_count"] == 7 and rec["stats"]["located"] is False
    cfg, pre, post, request_id = env["calls"][0]
    assert cfg.generate_outputs and "/predict_paths/" in cfg.service_url and request_id == "out"      # the same service call the scans make
    assert pre["location_id"] is None and post["acquisition_date"] == "after"
    assert Path(pre["mosaic_path"]).suffix == ".png"                                                  # a jpg was normalised
    assert [r["analysis_id"] for r in analysis.list_for("user:ann")] == [rec["analysis_id"]]
    assert analysis.list_for("user:bob") == []                                                        # someone else's list is empty
    assert [r["analysis_id"] for r in analysis.list_for("user:bob", everyone=True)] == [rec["analysis_id"]]   # an administrator sees all
    assert schema.with_ops_read(lambda c: c.execute("SELECT count(*) FROM monitoring_alerts").fetchone()[0]) == 0         # never an alert


def test_the_engine_outputs_and_the_inputs_can_be_served_but_nothing_outside_the_folder(env):
    rec = _start(env)
    (env["tmp"] / "elsewhere.png").write_bytes(b"secret")
    files = analysis.get(rec["analysis_id"])["stats"]["files"]
    assert set(files) == {"overlay", "before", "after"}                                    # the file outside the folder and the missing mask are not offered
    assert analysis.file_for(rec["analysis_id"], "overlay").read_bytes() == b"png"
    assert analysis.file_for(rec["analysis_id"], "before").is_file()
    for bad in ("outside", "mask", "../../etc/passwd", "geojson"):
        assert analysis.file_for(rec["analysis_id"], bad) is None
    assert analysis.file_for("no-such-id", "overlay") is None


def test_pictures_of_different_sizes_are_accepted_with_a_warning(env):
    a, b = _img(env["tmp"] / "a.png", (64, 48)), _img(env["tmp"] / "b.png", (80, 60))
    rec = analysis.start_unlocated(owner="u", label="x", before=("a.png", a), after=("b.png", b), background=False)
    assert rec["status"] == "completed" and rec["stats"]["warnings"] and "different sizes" in rec["stats"]["warnings"][0]


def test_bad_inputs_are_refused_before_anything_is_stored(env):
    junk = env["tmp"] / "junk.png"
    junk.write_bytes(b"nope")
    ok = _img(env["tmp"] / "ok.png")
    for before, after, code in ((("junk.png", junk), ("ok.png", ok), "unreadable"), ((("x.gif", ok)), ("ok.png", ok), "bad_type")):
        with pytest.raises(UploadError) as err:
            analysis.start_unlocated(owner="u", label="x", before=before, after=after, background=False)
        assert err.value.code == code
    assert analysis.list_for("u") == [] and not any((env["tmp"] / "changes" / "_analyses").glob("*"))      # no record, no folder left behind
    assert env["calls"] == []


def test_an_engine_failure_is_recorded_for_the_person_and_nothing_else_is_touched(env, monkeypatch):
    def boom(*a, **k):
        raise analysis.ChangeDetectionError("model service is down")
    monkeypatch.setattr(analysis, "run_change_detection", boom)
    rec = _start(env)
    assert rec["status"] == "failed" and "model service is down" in rec["error"]


def test_a_person_can_have_only_a_few_running_and_a_cut_off_one_does_not_block_them_for_ever(env, monkeypatch):
    monkeypatch.setenv("FORTRESS_ANALYSIS_MAX_RUNNING", "1")
    stuck = analysis.create_record(owner="user:ann", kind="unlocated", label="stuck", stats={})["analysis_id"]       # genuinely running in this process
    with pytest.raises(UploadError) as err:
        _start(env)
    assert err.value.code == "busy"
    analysis._INFLIGHT.clear()                                                                        # a restart: nothing is running any more
    assert _start(env)["status"] == "completed"                                                       # the stuck record was closed, the limit is free
    assert analysis.get(stuck)["status"] == "failed"


def test_expired_comparisons_go_with_their_files_and_others_stay(env):
    rec, keep = _start(env, label="old"), _start(env, label="new")
    analysis._update(rec["analysis_id"], expires_at=(datetime.utcnow() - timedelta(minutes=1)).isoformat(sep=" "))
    assert analysis.purge_expired() == 1
    assert analysis.get(rec["analysis_id"]) is None and not analysis.folder_of(rec["analysis_id"]).exists()
    assert analysis.get(keep["analysis_id"]) and analysis.folder_of(keep["analysis_id"]).exists()
    assert analysis.delete(keep["analysis_id"]) is True and analysis.delete(keep["analysis_id"]) is False


def test_the_scan_output_retention_never_looks_inside_the_analysis_folder(env):
    rec = _start(env)
    from fortress.modules.imagery.retention.application import retention

    root = env["tmp"] / "changes"
    assert (root / "_analyses" / rec["analysis_id"] / "out").is_dir()                  # where the engine wrote its output
    assert retention._run_dirs(root) == []                                          # not a <place>/<date>/<run id> folder: never swept, never reported
    assert (root / "_analyses" / rec["analysis_id"] / "input" / "before.png").is_file()


# ---------------------------------------------------------------------------------------------------- pictures WITH a position
def _world(path: Path, px=0.0001, lon=77.0, lat=13.0) -> Path:
    path.write_text(f"{px}\n0.0\n0.0\n{-px}\n{lon}\n{lat}\n", encoding="utf-8")        # WGS84 degrees, north up
    return path


def test_two_pictures_with_world_files_are_compared_on_the_map_grid_and_the_changes_are_kept(env, monkeypatch):
    seen = {}
    plain = analysis.run_change_detection

    def engine(cfg, pre, post, request_id, control_action=None):
        seen["pgw"] = [Path(p["mosaic_path"]).with_suffix(".pgw").is_file() for p in (pre, post)]       # the model service finds the position beside the picture
        out = plain(cfg, pre, post, request_id)
        out["geojson"] = {"type": "FeatureCollection", "features": [{"type": "Feature", "geometry": None, "properties": {}}]}
        return out

    monkeypatch.setattr(analysis, "run_change_detection", engine)
    a, b = _img(env["tmp"] / "a.png"), _img(env["tmp"] / "b.png", seed=2)
    rec = analysis.start_unlocated(owner="u", label="Runway", before=("a.png", a), after=("b.png", b), background=False, before_world=_world(env["tmp"] / "a.pgw"),
                                   after_world=_world(env["tmp"] / "b.pgw"), before_date="2025-01-01", after_date="2025-06-01")
    assert rec["status"] == "completed" and rec["kind"] == "located" and rec["stats"]["located"] is True
    assert seen["pgw"] == [True, True]
    assert rec["stats"]["before_date"] == "2025-01-01" and rec["stats"]["after_date"] == "2025-06-01"
    assert json.loads(analysis.file_for(rec["analysis_id"], "geojson").read_text())["type"] == "FeatureCollection"


def test_only_one_picture_with_a_position_is_refused_in_plain_words(env):
    a, b = _img(env["tmp"] / "a.png"), _img(env["tmp"] / "b.png", seed=2)
    with pytest.raises(UploadError) as exc:
        analysis.start_unlocated(owner="u", label="x", before=("a.png", a), after=("b.png", b), background=False, before_world=_world(env["tmp"] / "a.pgw"))
    assert exc.value.code == "one_located" and "after picture has none" in exc.value.message
    assert not list((env["tmp"] / "changes" / "_analyses").glob("*"))             # nothing was left behind


def test_a_world_file_in_metres_without_a_coordinate_system_asks_for_it(env):
    a, b = _img(env["tmp"] / "a.png"), _img(env["tmp"] / "b.png", seed=2)
    metres = env["tmp"] / "m.pgw"
    metres.write_text("0.5\n0\n0\n-0.5\n500000\n1400000\n", encoding="utf-8")
    with pytest.raises(UploadError) as exc:
        analysis.start_unlocated(owner="u", label="x", before=("a.png", a), after=("b.png", b), background=False, before_world=metres, after_world=metres)
    assert exc.value.code == "needs_crs"
    rec = analysis.start_unlocated(owner="u", label="x", before=("a.png", a), after=("b.png", b), background=False, before_world=metres, after_world=metres, crs="EPSG:32643")
    assert rec["stats"]["located"] is True


# ---------------------------------------------------------------------------------------------------- nothing is saved in the database
def _db_counts():
    tables = ("monitoring_analyses", "monitoring_locations", "monitoring_location_aois", "monitoring_scan_runs", "monitoring_scan_items", "monitoring_imagery_runs", "monitoring_change_runs", "monitoring_alerts")
    return {t: schema.with_ops_read(lambda c, t=t: c.execute(f"SELECT count(*) FROM {t}").fetchone()[0]) for t in tables}


def test_a_comparison_writes_nothing_to_the_database_only_its_own_folder(env):
    before = _db_counts()
    rec = _start(env)
    assert rec["status"] == "completed"
    assert _db_counts() == before                                                                     # no row anywhere: the record is meta.json in the comparison's folder
    assert analysis._meta_path(rec["analysis_id"]).is_file()
    analysis.delete(rec["analysis_id"])
    assert not analysis.folder_of(rec["analysis_id"]).exists() and _db_counts() == before


# ---------------------------------------------------------------------------------------------------- an area between two dates (temporary)
SQUARE = {"type": "Polygon", "coordinates": [[[77.00, 13.00], [77.02, 13.00], [77.02, 13.02], [77.00, 13.02], [77.00, 13.00]]]}


@pytest.fixture
def area(env, monkeypatch):
    from fortress.modules.medium_resolution.scans import place_area as analysis_area
    from geoint.modules.imagery.infrastructure import planet_adapter

    monkeypatch.setenv("FORTRESS_PLANET_API_KEY", "test-key-never-used")
    downloads = []

    def fake_download(**kw):
        downloads.append(kw)
        out = Path(kw["output_root"]) / "zoom_15" / kw["location_key"] / "mosaics"
        out.mkdir(parents=True, exist_ok=True)
        png = _img(out / f"mosaic_{kw['requested_date']}_zoom15.png")
        pgw = _world(out / f"mosaic_{kw['requested_date']}_zoom15.pgw")
        tiles = Path(kw["output_root"]) / "zoom_15" / kw["location_key"] / str(kw["requested_date"])
        tiles.mkdir(parents=True, exist_ok=True)
        (tiles / "tile.png").write_bytes(b"png")
        return {"mosaic_path": str(png), "pgw_path": str(pgw), "acquisition_date": str(kw["requested_date"]), "cloud_percent": 4.0, "coverage_percent": 100.0,
                "selected_scene_ids": ["s1", "s2"], "tile_count": 4}

    monkeypatch.setattr(planet_adapter, "download_scene", fake_download)
    return {**env, "downloads": downloads, "area": analysis_area, "planet": planet_adapter}


def _area(env, **kw):
    args = dict(owner="user:ann", label="Apron", geometry=SQUARE, before_day="2026-01-10", after_day="2026-06-10", background=False)
    args.update(kw)
    return env["area"].start(**args)


def test_an_area_comparison_downloads_two_days_compares_them_and_keeps_only_the_result(area):
    before = _db_counts()
    rec = _area(area, requested_before="2026-01-10", requested_after="2026-06-10")
    assert rec["status"] == "completed" and rec["kind"] == "area" and rec["stats"]["located"] is True
    assert [d["requested_date"].isoformat() for d in area["downloads"]] == ["2026-01-10", "2026-06-10"] and all(d["lookback_days"] == 0 for d in area["downloads"])
    assert rec["stats"]["before"]["day"] == "2026-01-10" and rec["stats"]["after"]["cloud_percent"] == 4.0
    folder = analysis.folder_of(rec["analysis_id"])
    assert (folder / "input" / "before.png").is_file() and (folder / "input" / "after.pgw").is_file()
    assert not (folder / "imagery").exists()                                                          # the downloaded tiles are deleted at once
    assert rec["stats"]["area"]["geometry"]["geometry"]["type"] == "Polygon" and rec["stats"]["area"]["area_km2"] > 1
    assert _db_counts() == before                                                                     # no place, no scan item, no imagery run, no alert, no analysis row
    pre, post = area["calls"][0][1], area["calls"][0][2]
    assert Path(pre["mosaic_path"]).with_suffix(".pgw").is_file() and Path(post["mosaic_path"]).with_suffix(".pgw").is_file()      # the position travels with the pictures


def test_a_nearby_day_chosen_instead_of_the_requested_one_is_used_and_said(area):
    rec = _area(area, before_day="2026-01-12", requested_before="2026-01-10")
    assert area["downloads"][0]["requested_date"].isoformat() == "2026-01-12"
    assert any("2026-01-10" in w and "2026-01-12" in w for w in rec["stats"]["warnings"])
    assert rec["stats"]["requested_before"] == "2026-01-10" and rec["stats"]["before_date"] == "2026-01-12"


def test_no_picture_on_a_day_is_a_plain_failure_that_leaves_nothing_behind(area, monkeypatch):
    def none(**kw):
        raise RuntimeError("No PSScene candidates matched the AOI and date window")
    monkeypatch.setattr(area["planet"], "download_scene", none)
    rec = _area(area)
    assert rec["status"] == "failed" and "no satellite picture of this area on 2026-01-10" in rec["error"] and "nearby" in rec["error"]
    assert not (analysis.folder_of(rec["analysis_id"]) / "imagery").exists()


def test_area_inputs_are_checked_before_anything_is_fetched(area, monkeypatch):
    for kw, code in (({"before_day": "2026-06-10", "after_day": "2026-01-10"}, "bad_dates"), ({"before_day": "2026-06-10", "after_day": "2026-06-10"}, "bad_dates"),
                     ({"after_day": "2099-01-01"}, "bad_date"), ({"before_day": "2015-05-01"}, "bad_date"), ({"before_day": "nonsense"}, "bad_date"),
                     ({"geometry": {"type": "Point", "coordinates": [1, 2]}}, None)):
        with pytest.raises(UploadError) as err:
            _area(area, **kw)
        if code:
            assert err.value.code == code
    with pytest.raises(UploadError) as err:
        _area(area, geometry={"type": "Polygon", "coordinates": [[[77, 13], [77.00001, 13], [77.00001, 13.00001], [77, 13]]]})
    assert err.value.code == "too_small"
    monkeypatch.delenv("FORTRESS_PLANET_API_KEY")
    with pytest.raises(UploadError) as err:
        _area(area)
    assert err.value.code == "no_provider"
    assert area["downloads"] == [] and analysis.list_for("user:ann") == []


def test_the_check_reports_each_side_and_marks_a_day_without_a_picture_not_usable(area, monkeypatch):
    def fake_nearby(key, aoi, requested, window_days=10, max_days=12):
        if requested.isoformat() == "2026-01-10":
            return {"requested": "2026-01-10", "window_days": window_days, "exact": None,
                    "days": [{"date": "2026-01-12", "scenes": 3, "best_cloud_percent": 2.0, "coverage_percent": 100.0, "offset_days": 2}]}
        return {"requested": "2026-06-10", "window_days": window_days, "exact": {"date": "2026-06-10", "scenes": 2, "best_cloud_percent": 1.0, "coverage_percent": 99.0, "offset_days": 0}, "days": []}
    monkeypatch.setattr(area["planet"], "nearby_days", fake_nearby)
    out = area["area"].check(SQUARE, "2026-01-10", "2026-06-10")
    assert out["before"]["usable"] is False and out["before"]["days"][0]["date"] == "2026-01-12"
    assert out["after"]["usable"] is True and out["facts"]["tile_count"] >= 1
    with pytest.raises(UploadError):
        area["area"].check(SQUARE, "2026-06-10", "2026-01-10")


def test_summarize_days_groups_by_day_counts_coverage_and_orders_nearest_first():
    from datetime import date
    from shapely.geometry import Polygon, mapping
    from geoint.modules.imagery.infrastructure import planet_adapter as pa

    aoi = Polygon([(0, 0), (2, 0), (2, 2), (0, 2)])
    item = lambda i, box, day, cloud: {"id": i, "geometry": mapping(Polygon([(box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3])])),
                                       "properties": {"acquired": f"{day}T05:00:00Z", "cloud_cover": cloud}}
    items = [item("a", (0, 0, 2, 2), "2026-03-10", 0.40), item("b", (0, 0, 2, 2), "2026-03-10", 0.05),       # two scenes on the day: the clearest counts
             item("c", (0, 0, 1, 2), "2026-03-12", 0.10), item("d", (5, 5, 6, 6), "2026-03-11", 0.0),        # c covers half; d is elsewhere
             item("e", (0, 0, 2, 2), "2026-03-07", 0.20)]
    days = pa.summarize_days(items, aoi, date(2026, 3, 10))
    assert [d["date"] for d in days] == ["2026-03-10", "2026-03-11", "2026-03-12", "2026-03-07"]
    exact = days[0]
    assert exact["scenes"] == 2 and exact["best_cloud_percent"] == 5.0 and exact["coverage_percent"] == 100.0 and exact["offset_days"] == 0
    assert days[2]["coverage_percent"] == 50.0 and days[2]["offset_days"] == 2 and days[3]["offset_days"] == -3
    assert days[1]["coverage_percent"] == 0.0                                                         # a scene that merely matched the search window but not the area


def test_nearby_days_drops_the_requested_day_and_days_that_barely_touch_the_area(monkeypatch):
    from datetime import date
    from shapely.geometry import Polygon
    from geoint.modules.imagery.infrastructure import planet_adapter as pa

    aoi = Polygon([(0, 0), (2, 0), (2, 2), (0, 2)])
    seen = {}

    def fake_range(key, area, first, last, check_control=None):
        seen["window"] = (first, last)
        return [{"id": "x", "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [2, 0], [2, 2], [0, 2], [0, 0]]]}, "properties": {"acquired": "2026-03-12T01:00:00Z", "cloud_cover": 0.1}},
                {"id": "y", "geometry": {"type": "Polygon", "coordinates": [[[1.99, 1.99], [3, 1.99], [3, 3], [1.99, 3], [1.99, 1.99]]]}, "properties": {"acquired": "2026-03-13T01:00:00Z", "cloud_cover": 0.0}}]
    monkeypatch.setattr(pa, "_search_range", fake_range)
    out = pa.nearby_days("key", aoi, date(2026, 3, 10), window_days=5)
    assert seen["window"] == (date(2026, 3, 5), date(2026, 3, 15)) and out["exact"] is None
    assert [d["date"] for d in out["days"]] == ["2026-03-12"]
    with pytest.raises(ValueError):
        pa.nearby_days("", aoi, date(2026, 3, 10))


# ---------------------------------------------------------------------------------------------------- opening a temporary result in the review viewer
def _review_manifest(a):
    from fortress.modules.medium_resolution.change_detection.review import analysis_review

    return analysis_review.manifest(analysis.get(a["analysis_id"]), lambda kind: analysis.file_for(a["analysis_id"], kind))


def test_a_finished_area_comparison_opens_as_a_review_manifest_with_both_pictures_and_the_changes(area, monkeypatch):
    plain = analysis.run_change_detection
    inside = {"type": "Polygon", "coordinates": [[[77.005, 13.005], [77.01, 13.005], [77.01, 13.01], [77.005, 13.01], [77.005, 13.005]]]}

    def engine(cfg, pre, post, request_id, control_action=None):
        out = plain(cfg, pre, post, request_id)
        out["geojson"] = {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"feature_class": "change"}, "geometry": inside}]}
        return out
    monkeypatch.setattr(analysis, "run_change_detection", engine)
    rec = _area(area, label="Apron", requested_before="2026-01-10", requested_after="2026-06-10")
    m = _review_manifest(rec)
    aid = rec["analysis_id"]
    assert m["key"] == {"kind": "analysis", "analysis_id": aid, "file_id": f"analysis:{aid}", "change_run_id": None}
    assert m["dates"] == {"before": "2026-01-10", "after": "2026-06-10"} and m["location"]["name"] == "Apron"
    assert m["location"]["area"]["type"] == "Polygon" and 77.0 < m["location"]["center_lon"] < 77.02 and m["location"]["radius_m"] > 500
    before, after = m["imagery"]["before"], m["imagery"]["after"]
    assert before["kind"] == "artifact" and before["image_url"] == f"/fortress/analysis/{aid}/files/before" and before["world_file_url"] == f"/fortress/analysis/{aid}/files/before_pgw"
    assert after["world_file_url"].endswith("/files/after_pgw") and analysis.file_for(aid, "before_pgw").is_file() and analysis.file_for(aid, "after_pgw").is_file()   # the viewer can fetch both
    assert m["change"]["state"] == "found" and m["change"]["count"] == 1 and m["change"]["geojson"]["features"][0]["geometry"]["type"] == "Polygon"
    assert m["change"]["total_area_sq_m"] > 1e6 and m["cloud"]["state"] == "unknown" and m["cloud"]["before_percent"] is None      # no cloud outputs from the engine: nothing is claimed (Planet's scene cloud figure is not the model's)
    assert m["samples"]["count"] == 0 and m["correction"]["state"] == "none" and m["status"] == "completed"       # no corrections yet: the feedback loop starts here
    assert m["temporary"]["analysis_id"] == aid


def test_a_comparison_with_no_position_or_still_running_cannot_be_opened_on_the_map(env):
    from fortress.modules.medium_resolution.change_detection.review import analysis_review

    plain = _start(env)                                                                                # two plain pictures: pixels, not map coordinates
    with pytest.raises(UploadError) as err:
        _review_manifest(plain)
    assert err.value.code == "not_located"
    running = analysis.create_record(owner="user:ann", kind="area", label="x", stats={"located": True})
    with pytest.raises(UploadError) as err:
        analysis_review.manifest(running, lambda kind: None)
    assert err.value.code == "not_ready"


# ---------------------------------------------------------------------------------------------------- cloud: kept, clipped, shown
def _cloud_engine(plain, tmp_path, polygons):
    """An engine that also writes the cloud outputs the real post-processor writes (cloud geojson with both sides, and the two masks)."""
    def engine(cfg, pre, post, request_id, control_action=None):
        out = plain(cfg, pre, post, request_id)
        folder = Path(out["output_dir"])
        (folder / "geojson").mkdir(parents=True, exist_ok=True)
        (folder / "cloud").mkdir(parents=True, exist_ok=True)
        features = [{"type": "Feature", "id": f"cloud_{i}", "properties": {"feature": f"cloud_{side}", "cloud_side": side, "cloud_area_sqm": 1.0}, "geometry": g} for i, (side, g) in enumerate(polygons)]
        (folder / "geojson" / "x_cloud.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": features}), encoding="utf-8")
        for side in ("before", "after"):
            mask = np.zeros((20, 30), dtype=np.uint8)
            mask[5:10, 5:15] = 255 if side == "before" else 0
            Image.fromarray(mask).save(folder / "cloud" / f"x_cloud_{side}.png")
        out["file_id"] = "x"
        out["geojson_stats"] = {"cloud_before_percentage": 55.0, "cloud_after_percentage": 9.0, "cloud_scenario": "before_only", "cloud_data_quality": "good", "feature_count": 0}
        return out
    return engine


def test_the_cloud_outlines_are_kept_clipped_to_the_area_and_reach_the_review_manifest(area, monkeypatch):
    inside = {"type": "Polygon", "coordinates": [[[77.002, 13.002], [77.008, 13.002], [77.008, 13.008], [77.002, 13.008], [77.002, 13.002]]]}
    straddling = {"type": "Polygon", "coordinates": [[[77.015, 13.015], [77.03, 13.015], [77.03, 13.03], [77.015, 13.03], [77.015, 13.015]]]}     # half of it is outside the 0.02-degree square
    outside = {"type": "Polygon", "coordinates": [[[77.5, 13.5], [77.6, 13.5], [77.6, 13.6], [77.5, 13.6], [77.5, 13.5]]]}
    monkeypatch.setattr(analysis, "run_change_detection", _cloud_engine(analysis.run_change_detection, area["tmp"], [("before", inside), ("after", straddling), ("before", outside)]))
    rec = _area(area)
    aid = rec["analysis_id"]
    cloud = rec["stats"]["cloud"]
    assert cloud["feature_count"] == 2 and cloud["scenario"] == "before_only" and cloud["quality"] == "good"          # the outline wholly outside the area is dropped
    assert cloud["before_percent"] != 55.0 and 0 < cloud["before_percent"] < 100 and cloud["after_percent"] > 0      # re-measured INSIDE the area, not the whole downloaded frame
    saved = json.loads(analysis.file_for(aid, "cloud_geojson").read_text())
    sides = sorted((f["properties"]["cloud_side"], f["id"]) for f in saved["features"])
    assert sides == [("after", "cloud_002"), ("before", "cloud_001")]
    assert analysis.file_for(aid, "cloud_before").is_file() and analysis.file_for(aid, "cloud_after").is_file()      # tinted pictures of the masks, for the picture view
    with Image.open(analysis.file_for(aid, "cloud_before")) as tint:
        assert tint.mode == "RGBA" and tint.getpixel((6, 6))[3] > 0 and tint.getpixel((0, 0))[3] == 0                 # cloud is see-through blue, the rest is transparent
    m = _review_manifest(rec)
    assert m["cloud"]["state"] == "found" and len(m["cloud"]["before"]["features"]) == 1 and len(m["cloud"]["after"]["features"]) == 1
    assert m["cloud"]["scenario"] == "before_only" and m["cloud"]["before_percent"] == cloud["before_percent"]


def test_a_comparison_with_no_cloud_files_still_works_and_says_nothing_is_known(area):
    rec = _area(area)                                                                                  # the plain fake engine writes no cloud outputs
    assert rec["stats"]["cloud"]["feature_count"] == 0 and analysis.file_for(rec["analysis_id"], "cloud_geojson") is None
    m = _review_manifest(rec)
    assert m["cloud"]["state"] == "unknown" and m["cloud"]["before"]["features"] == []


def test_each_comparison_records_how_it_was_made_for_the_processing_history(area):
    assert _start(area)["stats"]["source"] == "pictures"
    assert _area(area)["stats"]["source"] == "drawn"                                                  # the default for an area
    assert _area(area, source="file")["stats"]["source"] == "file"
