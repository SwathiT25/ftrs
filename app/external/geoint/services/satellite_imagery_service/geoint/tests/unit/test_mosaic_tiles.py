"""Mosaic tiles: original tiles are served untouched, a mosaic with no tiles is cut once and saved, overviews are exact, and a picture that is not on the grid is never cut."""
from __future__ import annotations

import io
import json
import os
import time
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from geoint.modules.imagery.mosaics import tiles

Z, X0, Y0 = 15, 24347, 11978


def _world(x0=X0, y0=Y0, dx_px=0.0, dy_px=0.0):
    a = 360.0 / 2 ** Z / 256
    e = -(tiles.tile_lat(y0, Z) - tiles.tile_lat(y0 + 1, Z)) / 256
    left, top = tiles.tile_lon(x0, Z) + dx_px * a, tiles.tile_lat(y0, Z) + dy_px * e
    return (a, 0.0, 0.0, e, left + a / 2, top + e / 2)


def _picture(cols=3, rows=3, seed=1):
    rng = np.random.RandomState(seed)
    return rng.randint(20, 255, (rows * 256, cols * 256, 3), dtype=np.uint8)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    monkeypatch.setattr(tiles, "get_settings", lambda: SimpleNamespace(mosaic_cache=str(cache)))
    for store in (tiles._locate_cache, tiles._index_cache, tiles._info_cache, tiles._cut_cache):
        store.clear()
    place = tmp_path / "Place"
    (place / "mosaics").mkdir(parents=True)
    state = {"row": None}

    def catalog_mosaic(mosaic_id):
        return state["row"]

    monkeypatch.setattr("geoint.platform.mosaic_catalog.catalog_mosaic", catalog_mosaic)

    def make(array, *, world=None, with_tiles=False, name="mosaic_2026-11-02_zoom15", extra_pass=None):
        png = place / "mosaics" / f"{name}.png"
        Image.fromarray(array).save(png)
        (png.with_suffix(".pgw")).write_text("\n".join(repr(v) for v in (world or _world())) + "\n")
        if with_tiles:
            folder = place / "2026-11-02"
            folder.mkdir(exist_ok=True)
            for ty in range(array.shape[0] // 256):
                for tx in range(array.shape[1] // 256):
                    Image.fromarray(array[ty * 256:(ty + 1) * 256, tx * 256:(tx + 1) * 256]).save(folder / f"Place_2026-11-02_T100000IST_15_{X0 + tx}_{Y0 + ty}.png")
            if extra_pass:
                tx, ty = extra_pass
                Image.fromarray(np.zeros((256, 256, 3), np.uint8) + 7).save(folder / f"Place_2026-11-02_T090000IST_15_{X0 + tx}_{Y0 + ty}.png")
        state["row"] = {"preview_path": str(png), "mosaic_path": str(png), "worldfile_path": str(png.with_suffix(".pgw")), "zoom_level": Z}
        for store in (tiles._locate_cache, tiles._index_cache, tiles._info_cache, tiles._cut_cache):
            store.clear()
        return png, place

    make.cache = cache
    yield make
    tiles._warm_pool.submit(lambda: None).result(timeout=30)          # let a background warm-up finish before the next test points the cache elsewhere


def _pixels(data=None, path=None):
    return np.asarray(Image.open(path if path else io.BytesIO(data)).convert("RGBA"))


def test_a_mosaic_that_sits_on_the_tile_grid_is_recognised_and_a_shifted_one_is_not():
    assert tiles.grid_of(_world(), 768, 768, Z) == tiles.Grid(X0, Y0, 768, 768)
    assert tiles.grid_of(_world(dx_px=0.05), 768, 768, Z) is not None          # within a tenth of a pixel: still the grid
    assert tiles.grid_of(_world(dx_px=0.5), 768, 768, Z) is None                # half a pixel off: cutting would shift the picture
    assert tiles.grid_of(_world(dy_px=3.0), 768, 768, Z) is None
    a, d, b, e, c, f = _world()
    assert tiles.grid_of((a, 0.0, 1e-6, e, c, f), 768, 768, Z) is None          # rotated
    assert tiles.grid_of((a * 1.01, d, b, e, c, f), 768, 768, Z) is None        # another pixel size


def test_original_tiles_are_served_byte_for_byte_and_nothing_is_cut(env):
    array = _picture()
    _png, place = env(array, with_tiles=True)
    path, data, _key = tiles.get_tile(1, Z, X0 + 1, Y0 + 2)
    assert data is None and path.read_bytes() == next(place.glob(f"2026-11-02/*_{X0 + 1}_{Y0 + 2}.png")).read_bytes()
    empty_path, empty, _ = tiles.get_tile(1, Z, X0 + 40, Y0)                     # a cell the folder does not have
    assert empty_path is None and empty == tiles.TRANSPARENT
    assert not (env.cache / "tiles").exists() or not list((env.cache / "tiles").rglob("cut.json"))      # a folder of tiles never triggers a cut


def test_a_mosaic_with_no_tiles_is_cut_once_saved_and_exact(env):
    array = _picture()
    env(array)
    path, _data, key = tiles.get_tile(1, Z, X0 + 2, Y0 + 1)
    assert path is not None and path.is_relative_to(env.cache)
    assert np.array_equal(_pixels(path=path)[..., :3], array[256:512, 512:768])      # the very pixels of that part of the mosaic
    marker = next(env.cache.rglob("cut.json"))
    state = json.loads(marker.read_text())
    assert state["ok"] and state["tiles"] == 9 and state["x0"] == X0 and state["mode"] == "crop"
    stamp = marker.stat().st_mtime_ns
    tiles.get_tile(1, Z, X0, Y0)
    assert marker.stat().st_mtime_ns == stamp                                      # done once
    assert len(list(env.cache.rglob("*.png"))) == 9


def test_cut_tiles_survive_a_restart_and_a_changed_mosaic_gets_new_ones(env):
    png, _ = env(_picture())
    tiles.get_tile(1, Z, X0, Y0)
    for store in (tiles._locate_cache, tiles._cut_cache, tiles._info_cache):
        store.clear()
    t = time.time()
    path, _, key_a = tiles.get_tile(1, Z, X0, Y0)
    assert time.time() - t < 1.0 and path.is_file()
    Image.fromarray(_picture(seed=2)).save(png)                                    # repaired in place
    os.utime(png, (time.time() + 5, time.time() + 5))
    tiles._locate_cache.clear()
    new_path, _, key_b = tiles.get_tile(1, Z, X0, Y0)
    assert key_a != key_b and new_path != path and np.array_equal(_pixels(path=new_path)[..., :3], _picture(seed=2)[:256, :256])


def test_empty_black_cells_of_a_mosaic_are_not_made_into_tiles(env):
    array = _picture()
    array[0:256, 0:256] = 0
    env(array)
    assert tiles.get_tile(1, Z, X0, Y0)[:2] == (None, tiles.TRANSPARENT)
    assert tiles.get_tile(1, Z, X0 + 1, Y0)[0] is not None


def test_a_mosaic_that_is_off_the_grid_is_resampled_with_its_offset_never_shifted(env):
    ramp = (np.arange(768)[None, :] * 0.2 + np.arange(768)[:, None] * 0.15 + 30).clip(0, 255)           # smooth, so a tiny sub-pixel difference stays tiny
    array = np.stack([ramp, ramp * 0.8 + 20, ramp * 0.5 + 60], axis=-1).astype(np.uint8)
    env(array, world=_world(dx_px=0.5))                                              # half a pixel to the east of the grid
    info = tiles.info(1)
    assert info["source"] == "cut"
    path, _d, _k = tiles.get_tile(1, Z, X0 + 1, Y0 + 1)
    got = _pixels(path=path)[..., :3].astype(float)
    # tile column i sits between picture columns 255 + i and 256 + i: the average of the two
    expected = (array[256:512, 255:511].astype(float) + array[256:512, 256:512].astype(float)) / 2.0
    assert np.abs(got - expected).max() <= 1.5
    assert json.loads(next(env.cache.rglob("cut.json")).read_text())["mode"] == "resample"
    on_grid = tiles.tile_lon(X0, Z)
    assert info["bounds"][0] == pytest.approx(on_grid) and info["bounds"][2] == pytest.approx(tiles.tile_lon(X0 + 4, Z))      # one more column of tiles to hold the offset


def test_a_rotated_picture_or_one_without_a_position_has_no_tiles(env):
    a, d, b, e, c, f = _world()
    env(_picture(), world=(a, d, 1e-6, e, c, f))
    assert tiles.info(1)["source"] == "none" and tiles.get_tile(1, Z, X0, Y0)[:2] == (None, tiles.TRANSPARENT)
    assert not list(env.cache.rglob("*.png"))


def _picture_file(tmp_path, array, world, name="up"):
    png = tmp_path / f"{name}.png"
    Image.fromarray(array).save(png)
    (tmp_path / f"{name}.pgw").write_text("\n".join(repr(v) for v in world) + "\n")
    return png, tmp_path / f"{name}.pgw"


def test_an_uploaded_picture_is_tiled_at_the_zoom_of_its_own_pixels(env, tmp_path):
    env(_picture())                                                                  # sets the cache location
    fine = tuple(v / 2 if i in (0, 3) else v for i, v in enumerate(_world()))       # pixels half as wide: zoom 16
    png, pgw = _picture_file(tmp_path, _picture(), fine)
    source = tiles.picture_source(png, pgw)
    assert source.zoom == 16 and source.picture
    info = tiles.info_for(source)
    assert info["source"] == "cut" and (info["minzoom"], info["maxzoom"]) == (13, 16)
    path, data, _k = tiles.tile_for(source, 16, int(tiles.lon_to_x(fine[4], 16)), int(tiles.lat_to_y(fine[5], 16)))
    assert (path is not None or data != tiles.TRANSPARENT)
    state = json.loads(next(env.cache.rglob("cut.json")).read_text())
    assert state["ok"] and state["picture"] is True


def test_a_picture_without_a_world_file_or_with_a_missing_file_has_no_source(env, tmp_path):
    env(_picture())
    png, _pgw = _picture_file(tmp_path, _picture(), _world(), name="lone")
    assert tiles.picture_source(png, None) is None
    assert tiles.picture_source(tmp_path / "nothing.png", tmp_path / "nothing.pgw") is None


def test_a_large_picture_beyond_the_size_limit_is_refused_not_decoded(env, tmp_path, monkeypatch):
    env(_picture())
    monkeypatch.setattr(tiles, "_MAX_CUT_PIXELS", 1000)
    png, pgw = _picture_file(tmp_path, _picture(), _world(), name="big")
    source = tiles.picture_source(png, pgw)
    assert tiles.info_for(source)["source"] == "none"


def test_old_picture_tiles_are_pruned_but_mosaic_tiles_are_not(env, tmp_path, monkeypatch):
    env(_picture())
    png, pgw = _picture_file(tmp_path, _picture(), _world(), name="old")
    source = tiles.picture_source(png, pgw)
    assert tiles.ensure_cut(source)
    tiles.get_tile(1, Z, X0, Y0)                                                     # a mosaic cut too
    for marker in env.cache.rglob("cut.json"):
        os.utime(marker, (time.time() - 40 * 86400,) * 2)
    monkeypatch.setattr(tiles, "_last_prune", 0.0)
    tiles._prune_pictures()
    left = [json.loads(m.read_text()) for m in env.cache.rglob("cut.json")]
    assert len(left) == 1 and not left[0].get("picture")


def test_an_overview_tile_is_the_exact_average_of_the_tiles_below_and_is_saved(env):
    array = _picture(cols=4, rows=4)
    env(array, with_tiles=True)
    # z14 tile covers z15 cells (2k, 2k+1); X0 is odd, so pick the parent of the first full 2x2 block
    px, py = (X0 + 1) // 2, (Y0 + 1) // 2
    _p, data, _k = tiles.get_tile(1, Z - 1, px, py)
    got = _pixels(data)
    block = np.zeros((512, 512, 3), np.uint8)
    for dy in range(2):
        for dx in range(2):
            cx, cy = px * 2 + dx - X0, py * 2 + dy - Y0
            if 0 <= cx < 4 and 0 <= cy < 4:
                block[dy * 256:(dy + 1) * 256, dx * 256:(dx + 1) * 256] = array[cy * 256:(cy + 1) * 256, cx * 256:(cx + 1) * 256]
    covered = np.zeros((512, 512), bool)
    for dy in range(2):
        for dx in range(2):
            cx, cy = px * 2 + dx - X0, py * 2 + dy - Y0
            covered[dy * 256:(dy + 1) * 256, dx * 256:(dx + 1) * 256] = 0 <= cx < 4 and 0 <= cy < 4
    expected = block.reshape(256, 2, 256, 2, 3).mean(axis=(1, 3))
    inside = covered.reshape(256, 2, 256, 2).all(axis=(1, 3))
    assert np.abs(got[..., :3].astype(float) - expected)[inside].max() <= 1.0
    assert (got[..., 3][inside] == 255).all() and (got[..., 3][~covered.reshape(256, 2, 256, 2).any(axis=(1, 3))] == 0).all()
    assert len(list(env.cache.rglob(f"{Z - 1}/{px}/{py}.png"))) == 1                # saved for the next look


def test_an_overview_edge_is_not_darkened_by_the_empty_cells_beside_it(env):
    array = np.full((256, 512, 3), 255, np.uint8)                                    # white, two tiles wide, one tall
    env(array, with_tiles=True)
    _p, data, _k = tiles.get_tile(1, Z - 1, (X0 + 1) // 2, Y0 // 2)
    got = _pixels(data)
    solid = got[..., 3] == 255
    assert solid.any() and (got[..., :3][solid] >= 254).all()                         # white stays white where there is picture


def test_several_passes_on_one_day_show_the_one_the_mosaic_shows(env):
    array = _picture()
    env(array, with_tiles=True, extra_pass=(1, 1))
    path, _d, _k = tiles.get_tile(1, Z, X0 + 1, Y0 + 1)
    assert np.array_equal(_pixels(path=path)[..., :3], array[256:512, 256:512])       # the cut of the mosaic, not the stray extra file


def test_info_says_where_the_pictures_are_and_changes_its_version_with_the_source(env):
    png, place = env(_picture(), with_tiles=True)
    one = tiles.info(1)
    assert one["source"] == "tiles" and (one["minzoom"], one["maxzoom"]) == (12, 15) and one["tile_count"] == 9
    west, south, east, north = one["bounds"]
    assert west == pytest.approx(tiles.tile_lon(X0, Z)) and north == pytest.approx(tiles.tile_lat(Y0, Z))
    assert east == pytest.approx(tiles.tile_lon(X0 + 3, Z)) and south == pytest.approx(tiles.tile_lat(Y0 + 3, Z))
    import shutil

    shutil.rmtree(place / "2026-11-02")                                              # the same mosaic, but its tile folder is gone
    env(_picture(), with_tiles=False)
    two = tiles.info(1)
    assert two["source"] == "cut" and two["bounds"] == pytest.approx(one["bounds"])    # same ground either way


def test_an_unknown_mosaic_or_a_far_zoom_is_an_empty_tile_not_an_error(env):
    env(_picture(), with_tiles=True)
    assert tiles.get_tile(1, Z + 2, 0, 0)[1] == tiles.TRANSPARENT
    assert tiles.get_tile(1, 5, 0, 0)[1] == tiles.TRANSPARENT
    tiles._locate_cache.clear()
    assert tiles.info(999999) is not None
