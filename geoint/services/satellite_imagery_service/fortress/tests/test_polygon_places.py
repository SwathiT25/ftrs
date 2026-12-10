"""A polygon place: the tight rectangle around ITS shape is downloaded and kept, it is stored with its real shape, and nothing pads it back into a circle's grid."""
from __future__ import annotations

import io
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from shapely.geometry import Polygon, box

from geoint.modules.imagery.domain import aoi_shapes as sh
from geoint.modules.imagery.infrastructure import planet_adapter as pa
from fortress.modules.medium_resolution.daily_scan.application import pipeline
from geoint.modules.medium_resolution.store import schema

LON, LAT = 99.7894, 40.4014
# a long thin strip: its circle-equivalent grid would be much bigger than its own rectangle
STRIP = box(LON - 0.012, LAT - 0.002, LON + 0.012, LAT + 0.002)


def test_a_strip_downloads_its_own_rectangle_not_a_circles_square(monkeypatch, tmp_path):
    poly, info = sh.validate_polygon(STRIP)
    rect, tiles = sh.tiles_for_polygon(poly, 15)
    circle_tiles = pa.aoi_tiles_around_circle(info["center_lat"], info["center_lon"], info["radius_m"], 15)[2]
    assert len(tiles) < len(circle_tiles)                                       # the polygon plan is the smaller one: no rows and columns of nothing
    seen = {}
    monkeypatch.setattr(pa, "_search_day", lambda key, aoi, day, check=None: seen.setdefault("aoi", aoi) and [{"id": "S"}])
    scene = pa.Scene("S", box(LON - 0.1, LAT - 0.1, LON + 0.1, LAT + 0.1), 1.0, "2026-11-12T00:00:00Z")
    monkeypatch.setattr(pa, "_scenes", lambda items: [scene])
    monkeypatch.setattr(pa, "_build_tile_plan", lambda t, z, scenes, cov, log, cloud: ([{"x": x, "y": y, "z": z, "scene_id": "S", "cloud_percent": 1.0} for x, y in t], []))

    def fake_tile(key, entry, path, session, check=None):
        Image.new("RGB", (256, 256), (10, 20, 30)).save(path)
        return True, 200, "ok"
    monkeypatch.setattr(pa, "_request_scene_tile", fake_tile)
    out = pa.download_scene(api_key="k", requested_date=date(2026, 11, 12), latitude=info["center_lat"], longitude=info["center_lon"], radius_m=info["radius_m"], zoom=15,
                            output_root=tmp_path, location_key="s", imagery_run_id="r", location_name="Strip", aoi_polygon=poly)
    assert out["tile_count"] == len(tiles) and out["completed_tile_count"] == len(tiles)
    assert seen["aoi"].equals(poly)                                               # the scenes were searched over the polygon, not a circle
    xs, ys = len({x for x, _ in tiles}), len({y for _, y in tiles})
    assert Image.open(out["mosaic_path"]).size == (xs * 256, ys * 256)


def test_the_normaliser_does_not_pad_a_polygon_mosaic_out_to_a_circle_grid(tmp_path):
    poly, info = sh.validate_polygon(STRIP)
    _, tiles = sh.tiles_for_polygon(poly, 15)
    files = {}
    for x, y in tiles:
        f = tmp_path / f"t_{x}_{y}.png"
        Image.new("RGBA", (256, 256), (5, 5, 5, 255)).save(f)
        files[(x, y)] = f
    png, pgw, _c, _b = pa._build_mosaic(files, tiles, tmp_path, 15, "2026-11-12")
    before = png.read_bytes()
    assert pa.normalize_mosaic_to_aoi(png, pgw, latitude=info["center_lat"], longitude=info["center_lon"], radius_m=info["radius_m"], zoom=15, aoi_polygon=poly) is False
    assert png.read_bytes() == before
    # without the polygon, the equal-area circle's grid is bigger and the mosaic WOULD be padded: that is what the parameter prevents
    assert pa.normalize_mosaic_to_aoi(png, pgw, latitude=info["center_lat"], longitude=info["center_lon"], radius_m=info["radius_m"], zoom=15) is True


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "ops.duckdb"
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(path))
    schema.ensure_schema(path)
    return path


def test_a_polygon_is_stored_with_its_shape_and_an_equal_area_radius_and_is_idempotent(db):
    poly, info = sh.validate_polygon(STRIP)
    aoi_id = schema.with_ops_write(lambda c: pipeline._upsert_location_and_aoi(c, 7, "Strip", info["center_lat"], info["center_lon"], info["radius_m"], "ui", polygon=poly))
    row = schema.with_ops_read(lambda c: c.execute("SELECT geometry_type, radius_m, aoi_geojson, square_geojson, circle_geojson FROM monitoring_location_aois WHERE aoi_id = ?", [aoi_id]).fetchone())
    assert row[0] == "polygon" and row[1] == pytest.approx(info["radius_m"])
    stored = sh.polygon_from_geojson(row[2])
    assert stored is not None and stored.symmetric_difference(poly).area < 1e-12
    again = schema.with_ops_write(lambda c: pipeline._upsert_location_and_aoi(c, 7, "Strip", info["center_lat"], info["center_lon"], info["radius_m"], "ui", polygon=poly))
    assert again == aoi_id                                                          # the same shape again changes nothing
    other, oinfo = sh.validate_polygon(box(LON - 0.01, LAT - 0.01, LON + 0.01, LAT + 0.01))
    third = schema.with_ops_write(lambda c: pipeline._upsert_location_and_aoi(c, 7, "Strip", oinfo["center_lat"], oinfo["center_lon"], oinfo["radius_m"], "ui", polygon=other))
    assert third != aoi_id and schema.with_ops_read(lambda c: c.execute("SELECT count(*) FILTER (WHERE active), count(*) FROM monitoring_location_aois WHERE location_id = 7").fetchone()) == (1, 2)
    context = schema.with_ops_read(lambda c: pipeline._location_context(c, 7))
    assert context["geometry_type"] == "polygon" and pipeline.aoi_polygon(context).symmetric_difference(other).area < 1e-12
    # a catalog sync that only knows the circle must not turn it back into a circle
    schema.with_ops_write(lambda c: pipeline._upsert_location_and_aoi(c, 7, "Strip", oinfo["center_lat"], oinfo["center_lon"], oinfo["radius_m"], "live"))
    assert schema.with_ops_read(lambda c: pipeline._location_context(c, 7))["geometry_type"] == "polygon"


def test_a_circle_place_has_no_polygon(db):
    schema.with_ops_write(lambda c: pipeline._upsert_location_and_aoi(c, 8, "Round", LAT, LON, 3000.0, "ui"))
    context = schema.with_ops_read(lambda c: pipeline._location_context(c, 8))
    assert context["geometry_type"] == "circle" and pipeline.aoi_polygon(context) is None


def test_a_picture_is_judged_against_the_polygon_not_its_circle():
    from fortress.modules.imagery.uploads.application import imagery_upload as iu

    poly, info = sh.validate_polygon(STRIP)
    picture = (LON - 0.012, LAT - 0.002, LON + 0.012, LAT + 0.002)                    # exactly the strip
    assert iu.aoi_cover(picture, info["center_lat"], info["center_lon"], info["radius_m"], poly) == pytest.approx(1.0, abs=1e-6)
    assert iu.aoi_cover(picture, info["center_lat"], info["center_lon"], info["radius_m"]) < 0.9            # against the circle it would look like a partial cover
