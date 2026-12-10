"""A scan result's own picture (no catalogue mosaic) is served as map tiles, and a comparison's picture can be asked for as a smaller copy."""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import HTTPException
from PIL import Image

from fortress.modules.medium_resolution.api import runs as routes
from fortress.modules.imagery.uploads.api import uploads
from geoint.modules.imagery.mosaics import preview, tiles


def _world(x0=24347, y0=11978, z=15):
    a = 360.0 / 2 ** z / 256
    e = -(tiles.tile_lat(y0, z) - tiles.tile_lat(y0 + 1, z)) / 256
    return (a, 0.0, 0.0, e, tiles.tile_lon(x0, z) + a / 2, tiles.tile_lat(y0, z) + e / 2)


@pytest.fixture()
def result(tmp_path, monkeypatch):
    monkeypatch.setattr(tiles, "get_settings", lambda: SimpleNamespace(mosaic_cache=str(tmp_path / "cache")))
    monkeypatch.setattr(preview, "get_settings", lambda: SimpleNamespace(mosaic_cache=str(tmp_path / "cache")))
    for store in (tiles._picture_cache, tiles._info_cache, tiles._cut_cache, tiles._locate_cache):
        store.clear()
    root = tmp_path / "outputs" / "7" / "2026-11-02" / "run-1"
    (root / "images").mkdir(parents=True)
    for which in ("past", "present"):
        Image.fromarray(np.random.RandomState(4).randint(20, 255, (512, 512, 3), dtype=np.uint8)).save(root / "images" / f"Place_{which}.png")
        (root / "images" / f"Place_{which}.pgw").write_text("\n".join(repr(v) for v in _world()) + "\n")
    monkeypatch.setenv("FORTRESS_CHANGE_OUTPUT_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setattr(routes, "with_ops_read", lambda fn: fn(None))
    monkeypatch.setattr(routes, "_change_run", lambda conn, run_id: {"output_root": str(root)} if run_id == "run-1" else None)
    yield root
    tiles._warm_pool.submit(lambda: None).result(timeout=30)


def test_a_result_picture_has_tiles_and_a_versioned_url(result):
    info = routes.run_picture_tile_info("run-1", "past")
    assert info["source"] == "cut" and info["url"].startswith("/fortress/change-runs/run-1/tiles/past/{z}/{x}/{y}?v=")
    west, _south, _east, north = info["bounds"]
    tx, ty = int(tiles.lon_to_x(west + 1e-6, 15)), int(tiles.lat_to_y(north - 1e-6, 15))
    response = routes.run_picture_tile("run-1", "present", 15, tx, ty)
    assert response.status_code == 200 and "immutable" in response.headers["cache-control"]


def test_gone_files_an_unknown_run_or_a_wrong_picture_are_handled(result, tmp_path):
    assert routes.run_picture_tile("run-1", "past", 15, 1, 1).body == tiles.TRANSPARENT
    for png in (result / "images").glob("*.png"):
        png.unlink()                                                                  # the temporary files are removed after 48 hours
    assert routes.run_picture_tile_info("run-1", "past") == {"source": "none"}
    assert routes.run_picture_tile("run-1", "past", 15, 1, 1).body == tiles.TRANSPARENT
    with pytest.raises(HTTPException) as unknown:
        routes.run_picture_tile_info("nope", "past")
    assert unknown.value.status_code == 404
    with pytest.raises(HTTPException):
        routes.run_picture_tile_info("run-1", "sideways")


def test_the_review_manifest_points_a_result_picture_at_its_tiles():
    import inspect

    from fortress.modules.medium_resolution.change_detection.review import workflow

    assert "tiles_info_url" in inspect.getsource(workflow._run_manifest)


def test_a_comparison_picture_can_be_asked_for_as_a_smaller_copy(result, monkeypatch):
    big = result / "images" / "Place_past.png"
    monkeypatch.setattr(uploads._analysis, "file_for", lambda analysis_id, kind: big if kind == "before" else None)
    monkeypatch.setattr(uploads, "_visible_analysis", lambda analysis_id: {"analysis_id": analysis_id})
    full = uploads.analysis_file("a1", "before", None)
    small = uploads.analysis_file("a1", "before", 128)
    assert full.path == big and small.path != big
    with Image.open(small.path) as image:
        assert image.size == (128, 128)
