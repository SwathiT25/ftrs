"""Night-light engine: unit validation, registration against a real temporary operations database and real (tiny) GeoTIFFs, zonal statistics, picture + footprint, history and judgement.
No download, no scan, no NAS: the 'night-light volume' is a temporary folder."""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from geoint.modules.nightlight.domain import AVERAGE_MAX, LOW_MAX, VALID_MIN, BadNight, class_of, parse_night
from geoint.modules.nightlight.infrastructure import nas_paths
from geoint.modules.medium_resolution.store import schema
from geoint.sdk.core import nightlight as nl

CELL = 0.1


def write_tif(path, fill=None, origin=(70.0, 30.0), size=20):
    """20 x 20 cells of 0.1 degree, top-left at lon 70 / lat 30. `fill` maps (row, col) -> radiance; everything else is NaN (no data)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = np.full((size, size), np.nan, dtype="float32")
    for (r, c), v in (fill or {}).items():
        data[r, c] = v
    with rasterio.open(path, "w", driver="GTiff", height=size, width=size, count=1, dtype="float32", crs="EPSG:4326", transform=from_origin(origin[0], origin[1], CELL, CELL), nodata=float("nan")) as dst:
        dst.write(data, 1)


def box_geojson(lat, lon, half_km):
    d = half_km / 111.32
    return {"type": "Polygon", "coordinates": [[[lon - d, lat - d], [lon + d, lat - d], [lon + d, lat + d], [lon - d, lat + d], [lon - d, lat - d]]]}


def box(west, south, east, north):
    return {"type": "Polygon", "coordinates": [[[west, south], [east, south], [east, north], [west, north], [west, south]]]}


def unit(day, version="v1", sats=(("noaa21", 10),), png=True):
    d = day.isoformat()
    p = {"date": d, "version": version, "satellites": [{"satellite": s, "tif": f"nightly/{day:%Y/%m}/vnl_{s}_{day:%Y%m%d}_radiance.tif", "granules": 3, "valid_cells": v, "mean_radiance_nw": 2.5} for s, v in sats]}
    if png:
        p["display_png"] = f"pngs_bright/{d}.png"
    return {"key": f"nl:{d}:{version}", "payload": p}


@pytest.fixture()
def vol(tmp_path, monkeypatch):
    db = tmp_path / "ops.duckdb"
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(db))
    monkeypatch.setenv("GEOINT_MASTER_DB_PATH", str(tmp_path / "master.duckdb"))
    root = tmp_path / "nl"
    root.mkdir()
    monkeypatch.setenv("GEOINT_NIGHTLIGHT_ROOT", str(root))
    schema._SCHEMA_READY.clear()
    schema.ensure_schema(db)
    return root


def put_night(root, day, fill, sat="noaa21", version="v1", valid=10, png=True):
    write_tif(root / f"nightly/{day:%Y/%m}/vnl_{sat}_{day:%Y%m%d}_radiance.tif", fill)
    if png:
        (root / "pngs_bright").mkdir(exist_ok=True)
        (root / f"pngs_bright/{day.isoformat()}.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    return nl.register([unit(day, version, ((sat, valid),), png)])


DAY = date(2026, 11, 20)


# ----------------------------------------------------------------------------------------------- classes and the unit
def test_classes_follow_the_published_thresholds():
    assert (VALID_MIN, LOW_MAX, AVERAGE_MAX) == (0.5, 5.0, 30.0)
    assert [class_of(v) for v in (float("nan"), -1, 0.49, 0.5, 4.99, 5, 29.9, 30, 900)] == [None, None, None, "low", "low", "average", "average", "high", "high"]


def test_a_unit_is_checked_field_by_field_and_paths_cannot_leave_the_volume():
    ok = unit(DAY)
    assert parse_night(ok).products[0].satellite == "noaa21"
    p = ok["payload"]
    bads = [{}, {**ok, "key": "nl:x"}, {**ok, "payload": {**p, "satellites": []}}, {**ok, "payload": {**p, "satellites": [{"satellite": "goes", "tif": "a.tif"}]}},
            {**ok, "payload": {**p, "satellites": [{"satellite": "noaa21", "tif": "/etc/x.tif"}]}}, {**ok, "payload": {**p, "satellites": [{"satellite": "noaa21", "tif": "a/../../b.tif"}]}},
            {**ok, "payload": {**p, "satellites": [{"satellite": "noaa21", "tif": "a.txt"}]}}, {**ok, "payload": {**p, "satellites": [{"satellite": "noaa21", "tif": "a.tif", "valid_cells": -1}]}},
            {**ok, "payload": {**p, "satellites": [{"satellite": "noaa21", "tif": "a.tif"}, {"satellite": "noaa21", "tif": "b.tif"}]}}, {**ok, "payload": {**p, "display_png": "x.jpg"}}]
    for bad in bads:
        with pytest.raises(BadNight):
            parse_night(bad)


def test_resolve_refuses_a_symlink_that_leaves_the_root(vol, tmp_path):
    outside = tmp_path / "secret.tif"; outside.write_bytes(b"x")
    (vol / "link.tif").symlink_to(outside)
    with pytest.raises(BadNight):
        nas_paths.resolve("link.tif")
    assert nas_paths.exists("link.tif") is False


def test_a_symlink_to_the_nas_is_followed_only_into_a_folder_the_operator_named(vol, tmp_path, monkeypatch):
    nas = tmp_path / "nas" / "raw" / "nightly" / "2026" / "11"
    nas.mkdir(parents=True)
    write_tif(nas / "vnl_noaa21_20261120_radiance.tif", {(0, 0): 5.0})
    (vol / "nightly").symlink_to(tmp_path / "nas" / "raw" / "nightly")                # like outputs/nightly -> the NAS
    with pytest.raises(BadNight):
        nas_paths.resolve("nightly/2026/11/vnl_noaa21_20261120_radiance.tif")         # not named: refused
    monkeypatch.setenv("GEOINT_NIGHTLIGHT_LINK_ROOTS", str(tmp_path / "nas" / "raw"))
    assert nas_paths.resolve("nightly/2026/11/vnl_noaa21_20261120_radiance.tif").name == "vnl_noaa21_20261120_radiance.tif"
    outside = tmp_path / "secret.tif"; outside.write_bytes(b"x")
    (vol / "x.tif").symlink_to(outside)
    with pytest.raises(BadNight):
        nas_paths.resolve("x.tif")                                                      # a named root does not open every other place


# ----------------------------------------------------------------------------------------------- registration
def test_register_stores_a_night_once_and_replaces_it_when_the_version_changes(vol):
    out = put_night(vol, DAY, {(0, 0): 10.0})
    assert out == {"stored": [DAY.isoformat()], "skipped": 0, "rejected": []}
    again = nl.register([unit(DAY)])
    assert again["stored"] == [] and again["skipped"] == 1                       # same version: nothing to do
    assert nl.known()["nights"] == {DAY.isoformat(): {"noaa21": "v1"}}
    put_night(vol, DAY, {(0, 0): 99.0}, version="v2")
    assert nl.known()["nights"] == {DAY.isoformat(): {"noaa21": "v2"}}
    assert len(nl.get_night(DAY)) == 1


def test_a_bad_unit_is_reported_and_the_good_one_still_goes_in(vol):
    write_tif(vol / f"nightly/{DAY:%Y/%m}/vnl_noaa21_{DAY:%Y%m%d}_radiance.tif", {(0, 0): 9.0})
    (vol / "pngs_bright").mkdir()
    (vol / f"pngs_bright/{DAY.isoformat()}.png").write_bytes(b"\x89PNG")
    missing = unit(DAY - timedelta(days=1))                                       # its files are not on the volume
    evil = unit(DAY - timedelta(days=2)); evil["payload"]["satellites"][0]["tif"] = "../x.tif"
    out = nl.register([missing, evil, unit(DAY)])
    assert out["stored"] == [DAY.isoformat()] and len(out["rejected"]) == 2
    assert "not on the night-light volume" in out["rejected"][0]["error"]


def test_register_without_a_mounted_volume_says_so(tmp_path, monkeypatch):
    monkeypatch.delenv("GEOINT_NIGHTLIGHT_ROOT", raising=False)
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(tmp_path / "o.duckdb")); monkeypatch.setenv("GEOINT_MASTER_DB_PATH", str(tmp_path / "m.duckdb"))
    schema._SCHEMA_READY.clear(); schema.ensure_schema(tmp_path / "o.duckdb")
    out = nl.register([unit(DAY)])
    assert out["stored"] == [] and "GEOINT_NIGHTLIGHT_ROOT" in out["rejected"][0]["error"]


# ----------------------------------------------------------------------------------------------- the catalog, picture, footprint
def test_dates_say_accepted_or_no_light_and_the_better_satellite_is_used(vol):
    put_night(vol, DAY, {(0, 0): 10.0}, sat="noaa20", valid=3)
    put_night(vol, DAY, {(0, 0): 12.0}, sat="noaa21", valid=8)
    put_night(vol, DAY - timedelta(days=1), {}, sat="noaa21", valid=0)
    d = nl.dates()
    assert [x["date"] for x in d] == [DAY.isoformat(), (DAY - timedelta(days=1)).isoformat()]
    assert (d[0]["state"], d[0]["used_satellite"], d[0]["satellites"]) == ("accepted", "noaa21", ["noaa20", "noaa21"])
    assert d[1]["state"] == "no_light" and d[1]["has_display"]
    assert d[0]["registered_at"] and d[0]["registered_at"][:4] == str(date.today().year)                 # when the night was delivered (shown as "downloaded")


def test_the_picture_and_its_corners(vol):
    put_night(vol, DAY, {(0, 0): 10.0})
    assert nl.image_file(DAY).name == f"{DAY.isoformat()}.png"
    with pytest.raises(LookupError):
        nl.image_file(DAY, "cloud")                                               # no cloud mask was delivered
    with pytest.raises(LookupError):
        nl.image_file(DAY + timedelta(days=5))
    b = nl.bbox(DAY)
    assert b["bounds"] == {"west": 70.0, "south": 28.0, "east": 72.0, "north": 30.0}
    assert b["coordinates"] == [[70.0, 30.0], [72.0, 30.0], [72.0, 28.0], [70.0, 28.0]]   # NW, NE, SE, SW: what a map image source wants


# ----------------------------------------------------------------------------------------------- zonal statistics
def test_zonal_statistics_count_only_usable_light_and_split_the_classes(vol):
    # cells (row, col): the top-left 2 x 2 block of the raster is lon 70.0-70.2, lat 29.8-30.0
    put_night(vol, DAY, {(0, 0): 1.0, (0, 1): 10.0, (1, 0): 40.0, (1, 1): 0.2})   # 0.2 is under the noise floor
    r = nl.aoi_stats(DAY, box(70.0, 29.8, 70.2, 30.0))["stat"]
    assert (r["total_cells"], r["observed_cells"]) == (4, 3)
    assert (r["low"], r["average"], r["high"]) == (1, 1, 1)
    assert r["mean"] == pytest.approx(17.0) and r["max"] == 40.0 and r["sum"] == pytest.approx(51.0) and r["observed_percent"] == 75.0


def test_a_place_with_no_light_is_zero_observed_not_an_error_and_outside_the_raster_is_none(vol):
    put_night(vol, DAY, {(5, 5): 9.0})
    quiet = nl.aoi_stats(DAY, box(70.0, 29.8, 70.2, 30.0))["stat"]
    assert quiet["observed_cells"] == 0 and quiet["mean"] is None and quiet["total_cells"] == 4
    assert nl.aoi_stats(DAY, box(10.0, 10.0, 10.2, 10.2))["stat"] is None


def test_a_place_smaller_than_one_cell_is_judged_by_the_cell_under_it(vol):
    put_night(vol, DAY, {(0, 0): 12.0})
    r = nl.aoi_stats(DAY, box(70.02, 29.92, 70.04, 29.94))["stat"]
    assert r["total_cells"] == 1 and r["mean"] == 12.0


def test_place_history_is_measured_once_kept_and_shows_the_change_between_nights(vol):
    shape = box(70.0, 29.8, 70.2, 30.0)
    put_night(vol, DAY - timedelta(days=1), {(0, 0): 10.0})
    put_night(vol, DAY, {(0, 0): 15.0})
    s = nl.place_series(7, shape)
    assert [p["mean"] for p in s] == [10.0, 15.0] and [p["change_percent"] for p in s] == [None, 50.0]
    assert len(nl.stats_of(7)) == 2                                               # kept: the second ask reads the table, not the raster
    # a new version of the night makes the old number stale and it is measured again
    put_night(vol, DAY, {(0, 0): 30.0}, version="v2")
    assert [p["mean"] for p in nl.place_series(7, shape)] == [10.0, 30.0]


def test_aoi_timeline_measures_a_drawn_shape_without_storing_anything(vol):
    put_night(vol, DAY - timedelta(days=1), {(0, 0): 4.0})
    put_night(vol, DAY, {(0, 0): 8.0})
    t = nl.aoi_timeline(box(70.0, 29.8, 70.2, 30.0))
    assert [p["mean"] for p in t] == [4.0, 8.0] and t[1]["change_percent"] == 100.0
    assert nl.stats_of(1) == []


def test_judge_compares_a_night_with_the_places_own_recent_normal(vol):
    shape = box(70.0, 29.8, 70.2, 30.0)
    for i, v in enumerate((10.0, 10.0, 10.0, 10.0)):
        put_night(vol, DAY - timedelta(days=5 - i), {(0, 0): v})
        nl.stat_for_place(1, shape, DAY - timedelta(days=5 - i))
    put_night(vol, DAY, {(0, 0): 2.0})                                            # a blackout: the lights nearly went out
    nl.stat_for_place(1, shape, DAY)
    j = nl.judge(1, DAY, history_days=14, minimum_nights=3)
    assert j["baseline"] == 10.0 and j["change_percent"] == -80.0 and j["baseline_nights"] == 4
    assert nl.judge(1, DAY - timedelta(days=5), minimum_nights=3) is None         # first night ever: nothing to compare to, so no verdict
    assert nl.judge(2, DAY) is None                                               # a place that was never measured


def test_alert_lists_can_be_split_by_workspace():
    from geoint.modules.medium_resolution.alerts import evaluator as svc
    night, _ = svc._build_filters(None, None, None, None, False, "nightlight")
    rest, _ = svc._build_filters(None, None, None, None, False, "not_nightlight")
    assert "source = 'nightlight'" in night and "source <> 'nightlight'" in rest
    assert "nightlight" in svc.NOTICE_SOURCES


def test_a_whole_night_in_class_shares_and_a_transparent_picture_per_class(vol, tmp_path, monkeypatch):
    monkeypatch.setenv("GEOINT_NIGHTLIGHT_CACHE", str(tmp_path / "cache"))
    from geoint.modules.nightlight.application import intensity
    monkeypatch.setattr(intensity, "DECIMATION", 1)
    put_night(vol, DAY, {(0, 0): 1.0, (0, 1): 2.0, (1, 0): 10.0, (1, 1): 40.0, (2, 2): 0.2})
    s = nl.night_stats(DAY)
    assert s["sampled_cells"] == 4 and s["classes"]["low"]["cells"] == 2 and s["classes"]["average"]["cells"] == 1 and s["classes"]["high"]["cells"] == 1
    assert s["classes"]["low"]["share"] == 50.0 and s["max"] == 40.0 and s["median"] == pytest.approx(6.0)
    assert (tmp_path / "cache").exists() and nl.night_stats(DAY) == s                       # the second ask reads the kept answer
    from PIL import Image
    f = nl.tier_png(DAY, "high", width=40)
    im = Image.open(f)
    assert im.mode == "RGBA" and im.size[0] == 40 and f.parent == tmp_path / "cache"
    alpha = np.array(im)[:, :, 3]
    assert 0 < (alpha > 0).sum() < alpha.size // 4                                             # only the one bright cell is drawn
    assert nl.tier_png(DAY, "high", width=40) == f                                             # kept
    with pytest.raises(LookupError):
        nl.tier_png(DAY, "loud")
    with pytest.raises(LookupError):
        nl.night_stats(DAY + timedelta(days=9))


def test_light_inside_a_polygon_only_is_measured_and_drawn(vol, tmp_path, monkeypatch):
    monkeypatch.setenv("GEOINT_NIGHTLIGHT_CACHE", str(tmp_path / "cache"))
    from PIL import Image
    fill = {(r, c): 1.0 for r in range(20) for c in range(20)}
    fill[(5, 5)] = 50.0                                                                         # lon 70.5-70.6, lat 29.4-29.5
    fill[(15, 15)] = 80.0                                                                       # far from the area below
    put_night(vol, DAY, fill)
    area = box(70.3, 29.3, 70.8, 29.7)
    r = nl.clip_polygon(DAY, area, "Test area", width=80)
    assert r["stat"]["peak"] == 50.0 and r["stat"]["cells"] > 0 and r["stat"]["high"] == 1 and r["label"] == "Test area"
    assert r["coordinates"][0][0] >= 70.2 and r["coordinates"][1][0] <= 70.9 and r["token"].startswith(DAY.isoformat())
    im = np.array(Image.open(nl.clip_file(r["token"])))
    assert im.shape[3 - 1] == 4 and (im[:, :, 3] > 0).any()
    assert nl.clip_polygon(DAY, area, "Test area", width=80)["token"] == r["token"]              # kept, same answer
    with pytest.raises(LookupError):
        nl.clip_polygon(DAY, box(10.0, 10.0, 10.5, 10.5))
    with pytest.raises(LookupError):
        nl.clip_file("../../etc/passwd")
    with pytest.raises(LookupError):
        nl.clip_file(f"{DAY.isoformat()}_0123456789abcdef")


def test_light_inside_map_tiles_follows_the_border_engines_runs(vol, tmp_path, monkeypatch):
    monkeypatch.setenv("GEOINT_NIGHTLIGHT_CACHE", str(tmp_path / "cache"))
    from geoint.modules.nightlight.application import clip
    fill = {(r, c): 1.0 for r in range(20) for c in range(20)}
    fill[(5, 5)] = 50.0
    put_night(vol, DAY, fill)
    n = 2 ** 15
    # the zoom-15 tile that holds lon 70.55 / lat 29.45, and the tile to its east
    x = int((70.55 + 180) / 360 * n)
    import math
    y = int((1 - math.asinh(math.tan(math.radians(29.45))) / math.pi) / 2 * n)
    w, s, e, nn = clip.tile_box(x, y)
    assert w < 70.55 < e and s < 29.45 < nn
    r = nl.clip_tiles(DAY, {"PAK:india": [[y, x, x]], "PAK:foreign": [[y, x + 1, x + 1]]}, width=64)
    assert r["parts"]["PAK:india"]["cells"] > 0 and r["parts"]["PAK:india"]["peak"] == 50.0       # the neighbouring 1.2 km tile may hold no 0.46 km cell centre at all
    assert r["total"]["cells"] == r["parts"]["PAK:india"]["cells"] + r["parts"]["PAK:foreign"]["cells"] and r["token"].startswith(DAY.isoformat())
    with pytest.raises(LookupError):
        nl.clip_tiles(DAY, {})
    with pytest.raises(LookupError):
        nl.clip_tiles(DAY, {"X": [[1, 2, 3]]})                                                  # a tile far from the raster
    with pytest.raises(nl.TooManyTiles):
        nl.clip_tiles(DAY, {"X": [[1, 1, 1]] * (clip.MAX_RUNS + 1)})


def test_light_in_an_exact_km_corridor_is_measured_per_side(vol, tmp_path, monkeypatch):
    monkeypatch.setenv("GEOINT_NIGHTLIGHT_CACHE", str(tmp_path / "cache"))
    fill = {(r, c): 1.0 for r in range(20) for c in range(20)}
    fill[(5, 5)] = 50.0
    put_night(vol, DAY, fill)
    india_side = box(70.3, 29.3, 70.6, 29.7)
    foreign_side = box(70.6, 29.3, 70.9, 29.7)
    r = nl.clip_areas(DAY, {"PAK:india": india_side, "PAK:foreign": foreign_side}, ["PAK", 5.0, 5.0], width=64)
    assert r["parts"]["PAK:india"]["cells"] > 0 and r["parts"]["PAK:foreign"]["cells"] > 0
    assert r["total"]["cells"] == r["parts"]["PAK:india"]["cells"] + r["parts"]["PAK:foreign"]["cells"]
    assert nl.clip_areas(DAY, {"PAK:india": india_side, "PAK:foreign": foreign_side}, ["PAK", 5.0, 5.0], width=64)["token"] == r["token"]
    with pytest.raises(LookupError):
        nl.clip_areas(DAY, {}, "x")
    with pytest.raises(LookupError):
        nl.clip_areas(DAY, {"X": box(10.0, 10.0, 10.5, 10.5)}, "far")


def test_spikes_find_persistent_new_lost_and_brighter_lights_between_two_nights(vol):
    box = {"name": "Test region", "geometry": box_geojson(29.0, 71.0, 100.0)}                    # about 1.8 degrees: nearly the whole 20 x 20 cell test raster
    d1, d2 = DAY - timedelta(days=5), DAY
    base = {(r, c): 0.9 for r in range(20) for c in range(20)}                                  # every cell seen, dimmer than the lit threshold
    first = dict(base); first.update({(3, 3): 60.0, (3, 15): 40.0, (14, 8): 20.0})
    second = dict(base); second.update({(3, 3): 120.0, (3, 15): 5.0, (16, 16): 90.0})
    put_night(vol, d1, first, valid=100); put_night(vol, d2, second, valid=100)
    r = nl.spikes(box, d1, d2)
    assert r["status"] == "ok" and r["threshold_nw"] == 3.0 and r["before"] == d1.isoformat()
    by = {(f["properties"]["rad_bef"], f["properties"]["rad_aft"]): f["properties"] for f in r["features"]["features"]}
    assert by[(60.0, 120.0)]["status"] == "NEW_HIGH" and by[(60.0, 120.0)]["change"] == "NEW_HIGH"      # doubled, +60 nW: the strongest rule
    assert by[(40.0, 5.0)]["status"] in ("SPIKE", "MAIN_SPIKE") and by[(40.0, 5.0)]["change"] == "DIMMER"  # a before peak that is still there, much dimmer
    assert any(p["status"] == "LOST_SPIKE" for p in by.values())                                        # (14, 8): 20 nW gone
    assert any(p["status"] == "NEW_HIGH" and p["rad_aft"] == 90.0 for p in by.values())                  # (16, 16): new on the second night
    ca = r["change_area_km2"]
    assert ca["new_lights"] > 0 and ca["lost_lights"] > 0 and ca["compared_km2"] > 0 and r["overlap_share"] == 1.0
    auto = nl.spikes(box)                                                                                 # no dates: the best pair is chosen
    assert (auto["before"], auto["after"]) == (d1.isoformat(), d2.isoformat())
    with pytest.raises(nl.TooBig):
        nl.spikes({"name": "x", "geometry": box_geojson(29.0, 71.0, 400.0)})
    far = nl.spikes({"name": "far", "geometry": box_geojson(5.0, 5.0, 10.0)}, d1, d2)
    assert far["status"] == "no_data"
    only_one = nl.spikes(box, nights=[d1])
    assert only_one["status"] == "no_pair"


def test_rgb_composite_puts_three_nights_in_red_green_blue_and_the_change_view_shows_the_spread(vol, tmp_path, monkeypatch):
    monkeypatch.setenv("GEOINT_NIGHTLIGHT_CACHE", str(tmp_path / "cache"))
    from PIL import Image
    region = box_geojson(29.0, 71.0, 100.0)
    d1, d2, d3 = DAY - timedelta(days=6), DAY - timedelta(days=3), DAY
    base = {(r, c): 5.0 for r in range(20) for c in range(20)}
    early = {**base, (4, 4): 90.0}                                                      # bright only on the earliest night
    middle = dict(base)
    late = {**base, (12, 12): 90.0}                                                     # bright only on the latest night
    put_night(vol, d1, early); put_night(vol, d2, middle); put_night(vol, d3, late)
    put_night(vol, DAY - timedelta(days=1), {}, valid=0)                                # a night with no accepted light is never offered
    plan = nl.rgb_plan(region)
    assert plan["usable"] == [d1.isoformat(), d2.isoformat(), d3.isoformat()] and plan["triplets"] == [plan["usable"]]
    assert all(n["coverage"] > 0.9 for n in plan["nights"] if n["usable"])
    r = nl.rgb_composite(region, [d3, d1, d2], "rgb", width=200)                        # given in any order: sorted, earliest = red
    assert r["dates"] == [d1.isoformat(), d2.isoformat(), d3.isoformat()] and len(r["legend"]) == 6
    img = np.array(Image.open(nl.clip_file(r["token"])))
    red = (img[:, :, 0] > 200) & (img[:, :, 2] < 120)
    blue = (img[:, :, 2] > 200) & (img[:, :, 0] < 120)
    assert red.any() and blue.any() and (img[:, :, 3] > 0).any()                         # the earliest-only light is red, the latest-only light is blue
    ch = nl.rgb_composite(region, [d1, d2, d3], "change", width=200)
    assert ch["token"] != r["token"] and nl.rgb_composite(region, [d1, d2, d3], "change", width=200)["token"] == ch["token"]
    with pytest.raises(ValueError):
        nl.rgb_composite(region, [d1, d1, d2])
    with pytest.raises(ValueError):
        nl.rgb_composite(region, [d1, d2, d3], "sepia")
    with pytest.raises(nl.TooBig):
        nl.rgb_plan(box_geojson(29.0, 71.0, 500.0))


def test_maritime_lights_are_classed_by_what_explains_them(vol, tmp_path, monkeypatch):
    import json
    monkeypatch.setenv("GEOINT_NIGHTLIGHT_CACHE", str(tmp_path / "cache"))
    sq = lambda w, s, e, n: {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}
    sea = tmp_path / "sea.geojson"; sea.write_text(json.dumps({"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {}, "geometry": sq(70.0, 28.0, 72.0, 29.5)}]}))   # the lower part of the raster is "sea"
    rigs = tmp_path / "rigs.geojson"; rigs.write_text(json.dumps({"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"LAT_DD": 28.55, "LON_DD": 70.55}, "geometry": None}]}))
    ais_dir = tmp_path / "ais"; ais_dir.mkdir()
    (ais_dir / f"{DAY.isoformat()}.jsonl").write_text("\n".join(json.dumps(r) for r in ({"mmsi": 1, "lat": 28.95, "lon": 71.05, "sog": 4}, {"mmsi": 2, "lat": 28.95, "lon": 71.05, "sog": 5})) + "\nnot json\n")
    # cells are 0.1 degree: row r covers lat 30 - 0.1 (r + 1) .. 30 - 0.1 r; column c covers lon 70 + 0.1 c .. + 0.1
    fill = {(14, 5): 50.0,       # lat ~28.45, lon ~70.55: on the platform
            (10, 10): 40.0,      # lat ~28.95, lon ~71.05: a ship reports there
            (12, 16): 30.0,      # lat ~28.75, lon ~71.65: bright at sea and nobody reporting
            (2, 2): 90.0}        # lat ~29.75: on land (outside the sea zone)
    put_night(vol, DAY, fill)
    r = nl.lit_vs_ais(DAY, sea, rigs, ais_dir, threshold=5.0, block=1)
    by = {(c["lat"], c["lon"]): c["class"] for c in r["candidates"]}
    assert r["counts"] == {"platform": 1, "ais": 1, "no_ais": 1, "unknown": 0} and r["total"] == 3 and r["ais_vessels"] == 2 and r["ais_reports"] == 2 and r["ais_recorded"] is True
    assert sorted(by.values()) == ["ais", "no_ais", "platform"] and r["candidates"][0]["radiance"] == 50.0
    none = nl.lit_vs_ais(DAY, sea, rigs, None, threshold=5.0, block=1)                  # no AIS recorded that day: unknown, never "no ship"
    assert none["counts"]["unknown"] == 2 and none["counts"]["no_ais"] == 0 and none["ais_recorded"] is False
    with pytest.raises(ValueError):
        nl.lit_vs_ais(DAY, sea, rigs, None, threshold=0.2)


def test_sea_zones_and_the_seasonal_fishing_bans_follow_the_calendar():
    assert nl.eez_summary()["count"] == 7 and nl.eez_summary()["india_eez_total_km2"] == 1659500 + 664448
    b = nl.fishing_bans(date(2026, 5, 1))
    assert (b["east_coast"]["status"], b["west_coast"]["status"]) == ("ACTIVE", "INACTIVE")
    b = nl.fishing_bans(date(2026, 6, 20))
    assert (b["east_coast"]["status"], b["west_coast"]["status"]) == ("INACTIVE", "ACTIVE")
    assert nl.fishing_bans(date(2026, 4, 14))["east_coast"]["status"] == "INACTIVE" and nl.fishing_bans(date(2026, 4, 15))["east_coast"]["status"] == "ACTIVE"
    assert nl.fishing_bans(date(2026, 8, 1))["west_coast"]["status"] == "INACTIVE"


def test_the_night_as_a_cloud_optimized_geotiff_has_values_overviews_and_no_data_under_the_floor(vol, tmp_path, monkeypatch):
    monkeypatch.setenv("GEOINT_NIGHTLIGHT_CACHE", str(tmp_path / "cache"))
    import rasterio
    from geoint.modules.nightlight.application import raster
    fill = {(r, c): 0.1 for r in range(20) for c in range(20)}
    fill[(5, 5)] = 50.0
    put_night(vol, DAY, fill)
    f = raster.cog_path(DAY)
    assert f.is_file() and raster.cog_path(DAY) == f                                           # built once, then kept
    with rasterio.open(f) as src:
        a = src.read(1)
        assert src.crs.to_string() == "EPSG:4326" and src.profile["tiled"] and src.dtypes[0] == "float32"
        assert np.nanmax(a) == 50.0 and (np.isnan(a).sum() > 0)                               # the dim cells (0.1 < 0.5) are no-data
        assert np.isnan(src.nodata)


def test_threshold_calibration_and_accuracy_review_from_analyst_labels():
    settings = {"drop_percent": 40.0, "surge_percent": 100.0, "min_observed_percent": 50.0}
    labeled = [
        {"event_id": "1", "rule": "outage", "level": "BLACKOUT", "label": "confirmed", "change_percent": -80.0, "observed_percent": 92.0},
        {"event_id": "2", "rule": "outage", "level": "AVERAGE", "label": "confirmed", "change_percent": -65.0, "observed_percent": 88.0},
        {"event_id": "3", "rule": "outage", "level": "INFO", "label": "rejected", "reason": "cloud_artifact", "change_percent": -44.0, "observed_percent": 52.0},
        {"event_id": "4", "rule": "outage", "level": "INFO", "label": "rejected", "reason": "cloud_artifact", "change_percent": -42.0, "observed_percent": 54.0},
        {"event_id": "5", "rule": "surge", "level": "FLOOD", "label": "confirmed", "change_percent": 240.0, "observed_percent": 95.0},
        {"event_id": "6", "rule": "surge", "level": "AVERAGE", "label": "rejected", "reason": "festival_lights", "change_percent": 115.0, "observed_percent": 90.0},
    ]
    rev = nl.accuracy_review(labeled + [{"event_id": "7"}], labeled, settings)
    assert rev["total_events"] == 7 and rev["total_labeled"] == 6 and rev["unlabeled"] == 1
    assert rev["confirmed"] == 3 and rev["rejected"] == 3 and rev["precision_percent"] == 50.0
    assert rev["by_rule"]["outage"]["precision"] == 50.0
    assert rev["rejection_reasons"][0] == {"reason": "cloud_artifact", "count": 2}
    cal = rev["calibration"]
    assert cal["ready"] is True and cal["changed"] is True
    assert cal["recommended"]["drop_percent"] > 44.0
    assert cal["after"]["precision"] > cal["before"]["precision"]
    assert cal["after"]["suppressed_false_alarms"] >= 2


def test_suomi_npp_is_registered_and_readable(vol):
    from geoint.modules.nightlight.domain import SATELLITES
    assert SATELLITES == ("noaa20", "noaa21", "snpp")
    day = date(2026, 11, 22)
    reg = put_night(vol, day, {(5, 5): 18.0}, sat="snpp")
    assert reg["stored"] == [day.isoformat()] and not reg["rejected"]
    days = nl.dates()
    assert days[0]["state"] == "accepted" and days[0]["satellites"] == ["snpp"]
