"""A comparison's before / after picture is served as map tiles (resampled once), so a large uploaded picture needs no size limit in the browser."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from fortress.modules.imagery.uploads.api import uploads
from geoint.modules.imagery.mosaics import tiles


def _world(x0=24347, y0=11978, z=15):
    a = 360.0 / 2 ** z / 256
    e = -(tiles.tile_lat(y0, z) - tiles.tile_lat(y0 + 1, z)) / 256
    return (a, 0.0, 0.0, e, tiles.tile_lon(x0, z) + 0.3 * a + a / 2, tiles.tile_lat(y0, z) + 0.2 * e + e / 2)      # deliberately NOT on the tile grid


@pytest.fixture()
def comparison(tmp_path, monkeypatch):
    monkeypatch.setattr(tiles, "get_settings", lambda: SimpleNamespace(mosaic_cache=str(tmp_path / "cache")))
    for store in (tiles._picture_cache, tiles._info_cache, tiles._cut_cache, tiles._locate_cache):
        store.clear()
    folder = tmp_path / "analysis" / "input"
    folder.mkdir(parents=True)
    Image.fromarray(np.random.RandomState(3).randint(20, 255, (512, 512, 3), dtype=np.uint8)).save(folder / "before.png")
    (folder / "before.pgw").write_text("\n".join(repr(v) for v in _world()) + "\n")
    files = {"before": folder / "before.png", "before_pgw": folder / "before.pgw"}
    monkeypatch.setattr(uploads._analysis, "file_for", lambda analysis_id, kind: files.get(kind))
    monkeypatch.setattr(uploads, "_visible_analysis", lambda analysis_id: {"analysis_id": analysis_id})
    yield files
    tiles._warm_pool.submit(lambda: None).result(timeout=30)


def test_a_located_picture_gets_a_versioned_tile_url_and_tiles(comparison):
    info = asyncio.run(uploads.analysis_tile_info("a1", "before"))
    assert info["source"] == "cut" and info["url"].startswith("/fortress/analysis/a1/tiles/before/{z}/{x}/{y}?v=") and info["maxzoom"] == 15
    west, south, east, north = info["bounds"]
    tx, ty = int(tiles.lon_to_x(west + 1e-6, 15)), int(tiles.lat_to_y(north - 1e-6, 15))
    response = asyncio.run(uploads.analysis_tile("a1", "before", 15, tx, ty))
    assert response.status_code == 200 and response.media_type == "image/png"
    assert "immutable" in response.headers["cache-control"]
    far = asyncio.run(uploads.analysis_tile("a1", "before", 15, tx + 500, ty))        # nothing there: an empty tile, never an error
    assert far.status_code == 200 and far.body == tiles.TRANSPARENT


def test_a_picture_with_no_position_or_a_wrong_side_has_no_tiles(comparison):
    del comparison["before_pgw"]
    assert asyncio.run(uploads.analysis_tile_info("a1", "before")) == {"source": "none"}
    assert asyncio.run(uploads.analysis_tile("a1", "before", 15, 1, 1)).body == tiles.TRANSPARENT
    from fastapi import HTTPException

    with pytest.raises(HTTPException):
        asyncio.run(uploads.analysis_tile_info("a1", "sideways"))
