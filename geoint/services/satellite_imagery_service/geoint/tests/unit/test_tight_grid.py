"""The tight grid: only the tile rows and columns the circle touches (often 8 x 7), the older centred square on request."""
from __future__ import annotations

import random

from PIL import Image
from shapely.geometry import box

from geoint.modules.imagery.infrastructure import planet_adapter as pa

DINGXIN = (40.401402, 99.789398, 3000.0, 15)
QIONGLAI = (30.4903, 103.4653, 3000.0, 15)


def _dims(tiles):
    return len({x for x, _ in tiles}), len({y for _, y in tiles})


def test_default_is_tight_and_square_is_available(monkeypatch):
    monkeypatch.delenv("FORTRESS_TILE_GRID", raising=False)
    assert pa.tile_grid_mode() == "tight"
    assert _dims(pa.aoi_tiles_around_circle(*DINGXIN)[2]) == (8, 7)
    assert _dims(pa.aoi_tiles_around_circle(*QIONGLAI)[2]) == (7, 7)                     # a centre in the middle of its tile needs no padding
    monkeypatch.setenv("FORTRESS_TILE_GRID", "square")
    assert pa.tile_grid_mode() == "square"
    assert _dims(pa.aoi_tiles_around_circle(*DINGXIN)[2]) == (9, 9)                      # the setting brings the older grid back
    assert pa.square_tiles_around_circle(*DINGXIN)[2] == pa.aoi_tiles_around_circle(*DINGXIN)[2]       # the older name follows the setting
    assert _dims(pa.aoi_tiles_around_circle(*DINGXIN, mode="tight")[2]) == (8, 7)         # an explicit mode wins over the setting


def test_tight_grid_covers_the_circle_has_no_spare_edge_and_sits_inside_the_square():
    random.seed(11)
    cases = [DINGXIN, QIONGLAI] + [(random.uniform(-60, 65), random.uniform(-179, 179), random.choice([500, 1000, 2000, 3000, 5000, 8000]), random.choice([13, 14, 15, 16])) for _ in range(300)]
    checked = 0
    for lat, lon, radius, zoom in cases:
        try:
            circle, rectangle, tiles = pa.tight_tiles_around_circle(lat, lon, radius, zoom)
            square = pa.centered_square_tiles_around_circle(lat, lon, radius, zoom)[2]
        except ValueError:
            continue
        checked += 1
        xs, ys = sorted({x for x, _ in tiles}), sorted({y for _, y in tiles})
        assert len(tiles) == len(xs) * len(ys)                                              # a full rectangle
        assert rectangle.buffer(1e-9).contains(circle)                                      # the whole circle is inside the grid
        assert set(tiles) <= set(square)                                                    # every tight tile is already in the old square
        for drop in (lambda t: t[0] != xs[0], lambda t: t[0] != xs[-1], lambda t: t[1] != ys[0], lambda t: t[1] != ys[-1]):
            rest = [t for t in tiles if drop(t)]
            if rest:
                west = min(pa.tile_bbox(x, y, zoom)[0] for x, y in rest); east = max(pa.tile_bbox(x, y, zoom)[2] for x, y in rest)
                south = min(pa.tile_bbox(x, y, zoom)[1] for x, y in rest); north = max(pa.tile_bbox(x, y, zoom)[3] for x, y in rest)
                assert not box(west, south, east, north).buffer(1e-9).contains(circle)      # no row or column can be dropped
    assert checked > 250


def test_a_mosaic_of_either_grid_is_left_alone_by_the_normaliser(tmp_path):
    for tiles in (pa.aoi_tiles_around_circle(*DINGXIN, mode="tight")[2], pa.aoi_tiles_around_circle(*DINGXIN, mode="square")[2]):
        folder = tmp_path / str(len(tiles)); folder.mkdir()
        files = {}
        for x, y in tiles:
            f = folder / f"t_{x}_{y}.png"; Image.new("RGBA", (256, 256), (10, 20, 30, 255)).save(f); files[(x, y)] = f
        png, pgw, _c, _b = pa._build_mosaic(files, tiles, folder, 15, "2026-11-12")
        before = (png.read_bytes(), pgw.read_text())
        assert pa.normalize_mosaic_to_aoi(png, pgw, latitude=DINGXIN[0], longitude=DINGXIN[1], radius_m=DINGXIN[2], zoom=15) is False
        assert (png.read_bytes(), pgw.read_text()) == before                                # a 9x9 mosaic is not shrunk, a tight one is not padded back
