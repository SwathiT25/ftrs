"""Polygon areas: cleaning, limits, tile planning, and reading GeoJSON / KML / Shapefile safely."""
from __future__ import annotations

import json
import math
import zipfile
from pathlib import Path

import geopandas as gpd
import pytest
from shapely.geometry import MultiPolygon, Point, Polygon, box

from geoint.modules.imagery.domain import aoi_shapes as sh

LAT, LON = 40.4014, 99.7894


def square(half_deg: float = 0.01, lat: float = LAT, lon: float = LON) -> Polygon:
    return box(lon - half_deg, lat - half_deg, lon + half_deg, lat + half_deg)          # about 2.2 km x 1.7 km


def refused(fn, *args) -> sh.ShapeError:
    with pytest.raises(sh.ShapeError) as err:
        fn(*args)
    return err.value


def test_a_good_polygon_has_facts_and_an_equal_area_radius():
    poly, info = sh.validate_polygon(square())
    assert info["area_km2"] == pytest.approx(3.75, abs=0.3)
    assert info["radius_m"] == pytest.approx(math.sqrt(info["area_m2"] / math.pi), rel=1e-3)           # pi * r^2 is the polygon's area
    assert poly.contains(Point(info["center_lon"], info["center_lat"]))                                 # the centre is inside, even for a bent shape
    assert 0 < info["tile_count"] <= sh.max_tiles()


def test_the_centre_of_a_bent_shape_is_inside_it():
    bent = Polygon([(0, 0), (0.02, 0), (0.02, 0.002), (0.002, 0.002), (0.002, 0.02), (0, 0.02)])
    _, info = sh.validate_polygon(Polygon([(100 + x, 40 + y) for x, y in bent.exterior.coords]))
    assert Point(info["center_lon"], info["center_lat"]).within(Polygon([(100 + x, 40 + y) for x, y in bent.exterior.coords]))


def test_holes_are_kept_and_height_is_dropped():
    holed = Polygon([(LON - .01, LAT - .01, 5), (LON + .01, LAT - .01, 5), (LON + .01, LAT + .01, 5), (LON - .01, LAT + .01, 5)], [[(LON - .003, LAT - .003), (LON + .003, LAT - .003), (LON + .003, LAT + .003), (LON - .003, LAT + .003)]])
    poly = sh.clean_polygon(holed)
    assert len(poly.interiors) == 1 and not poly.has_z
    assert sh.geodesic_area_m2(poly) < sh.geodesic_area_m2(square())


def test_a_self_crossing_shape_is_repaired_and_a_multipart_one_is_refused():
    bowtie = Polygon([(0, 0), (0.01, 0.01), (0.01, 0), (0, 0.01)])
    fixed = sh.clean_polygon(Polygon([(100 + x, 40 + y) for x, y in bowtie.exterior.coords]))
    assert fixed.is_valid and fixed.area > 0
    two = MultiPolygon([square(0.005, lon=LON), square(0.005, lon=LON + 0.05)])
    assert refused(sh.clean_polygon, two).code == "multipart"
    assert refused(sh.clean_polygon, Point(1, 1)).code == "not_polygon"
    assert refused(sh.clean_polygon, Polygon()).code == "empty_shape"


def test_limits_have_plain_messages(monkeypatch):
    assert refused(sh.validate_polygon, square(0.0003)).code == "too_small"
    assert refused(sh.validate_polygon, square(0.3)).code == "too_large"
    monkeypatch.setenv("FORTRESS_AOI_MAX_KM2", "100000")
    assert refused(sh.validate_polygon, square(0.3)).code == "too_many_tiles"
    assert refused(sh.validate_polygon, square(0.01, lat=88.0)).code == "bad_position"
    assert refused(sh.validate_polygon, box(179.0, 10, 181.0, 11)).code == "bad_position"
    for code in ("too_small", "too_large"):
        assert len(refused(sh.validate_polygon, square(0.0003 if code == "too_small" else 0.3)).message) > 30


def test_a_very_detailed_outline_is_simplified_not_refused():
    import numpy as np

    angles = np.linspace(0, 2 * np.pi, 5000, endpoint=False)
    ring = Polygon([(LON + 0.01 * np.cos(a), LAT + 0.01 * np.sin(a)) for a in angles])
    poly = sh.clean_polygon(ring)
    assert sh._vertices(poly) <= sh.MAX_VERTICES and poly.is_valid


def test_tiles_are_the_rectangle_around_the_bounding_box():
    from geoint.modules.imagery.infrastructure import planet_adapter as pa

    poly, _ = sh.validate_polygon(square())
    rect, tiles = sh.tiles_for_polygon(poly, 15)
    assert rect.buffer(1e-9).contains(poly) and len(tiles) == len({x for x, _ in tiles}) * len({y for _, y in tiles})
    xs, ys = sorted({x for x, _ in tiles}), sorted({y for _, y in tiles})
    west, south, east, north = poly.bounds
    assert xs[0] == pa._xtile(west, 15) and xs[-1] == pa._xtile(east, 15) and ys[0] == pa._ytile(north, 15) and ys[-1] == pa._ytile(south, 15)


def test_stored_geojson_round_trip():
    poly, _ = sh.validate_polygon(square())
    again = sh.polygon_from_geojson(json.dumps(sh.polygon_geojson(poly)))
    assert again is not None and again.symmetric_difference(poly).area < 1e-12
    assert sh.polygon_from_geojson("not json") is None and sh.polygon_from_geojson({"type": "Point", "coordinates": [1, 2]}) is None


# --- files -------------------------------------------------------------------------------------------------------------------------
def _write_geojson(path: Path, polygons, props=None, crs=None) -> Path:
    data = {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": (props or [{}] * len(polygons))[i], "geometry": json.loads(json.dumps(g.__geo_interface__))} for i, g in enumerate(polygons)]}
    if crs:
        data["crs"] = {"type": "name", "properties": {"name": crs}}
    path.write_text(json.dumps(data))
    return path


def test_geojson_names_and_multipolygons(tmp_path):
    multi = MultiPolygon([square(0.004), square(0.004, lon=LON + 0.05)])
    f = _write_geojson(tmp_path / "a.geojson", [square(), multi], [{"name": "North field"}, {"Name": "Two parts"}])
    shapes = sh.read_area_files([("a.geojson", f)])
    assert [s["name"] for s in shapes] == ["North field", "Two parts 1", "Two parts 2"] and all(s["error"] is None for s in shapes)
    assert sh.read_area_files([("p.json", _write_geojson(tmp_path / "p.json", [Point(1, 1)]))])[0]["error"]["code"] == "not_polygon"


def test_geojson_in_utm_is_moved_to_wgs84(tmp_path):
    from pyproj import Transformer

    tr = Transformer.from_crs("EPSG:4326", "EPSG:32647", always_xy=True)
    x, y = tr.transform(LON, LAT)
    f = _write_geojson(tmp_path / "u.geojson", [box(x - 1000, y - 1000, x + 1000, y + 1000)], crs="EPSG:32647")
    geom = sh.read_area_files([("u.geojson", f)])[0]["geometry"]
    cx, cy = geom.centroid.x, geom.centroid.y
    assert abs(cx - LON) < 0.001 and abs(cy - LAT) < 0.001
    assert sh.read_area_files([("u.geojson", _write_geojson(tmp_path / "u2.geojson", [box(x - 1000, y - 1000, x + 1000, y + 1000)]))], "EPSG:32647")[0]["geometry"].centroid.x == pytest.approx(LON, abs=0.001)


def test_zipped_shapefile_and_its_loose_parts(tmp_path):
    frame = gpd.GeoDataFrame({"name": ["Hangar zone"]}, geometry=[square()], crs="EPSG:4326")
    shp_dir = tmp_path / "shp"
    shp_dir.mkdir()
    frame.to_file(shp_dir / "zone.shp")
    archive = tmp_path / "zone.zip"
    with zipfile.ZipFile(archive, "w") as z:
        for part in shp_dir.iterdir():
            z.write(part, part.name)
    shapes = sh.read_area_files([("zone.zip", archive)])
    assert [s["name"] for s in shapes] == ["Hangar zone"] and shapes[0]["geometry"].symmetric_difference(square()).area < 1e-9
    loose = sh.read_area_files([(p.name, p) for p in shp_dir.iterdir()])
    assert [s["name"] for s in loose] == ["Hangar zone"]
    missing = [(p.name, p) for p in shp_dir.iterdir() if p.suffix != ".dbf"]
    assert refused(sh.read_area_files, missing).code == "incomplete_shapefile"
    no_prj = [(p.name, p) for p in shp_dir.iterdir() if p.suffix != ".prj"]
    assert refused(sh.read_area_files, no_prj).code == "needs_crs"
    assert sh.read_area_files(no_prj, "EPSG:4326")[0]["error"] is None


def test_kml(tmp_path):
    frame = gpd.GeoDataFrame({"Name": ["Camp"]}, geometry=[square()], crs="EPSG:4326")
    kml = tmp_path / "camp.kml"
    try:
        frame.to_file(kml, driver="KML")
    except Exception:  # noqa: BLE001
        pytest.skip("this GDAL has no KML writer")
    shapes = sh.read_area_files([("camp.kml", kml)])
    assert shapes[0]["name"] == "Camp" and shapes[0]["geometry"].centroid.x == pytest.approx(LON, abs=1e-4)


def test_hostile_files_are_refused(tmp_path, monkeypatch):
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as z:
        z.writestr("../../outside.shp", b"x")
        z.writestr("/abs/path.dbf", b"x")
        z.writestr("readme.txt", b"hello")
    assert refused(sh.read_area_files, [("evil.zip", evil)]).code == "no_shape"           # nothing was extracted outside, nothing usable was inside
    assert not (tmp_path.parent / "outside.shp").exists()
    many = tmp_path / "many.zip"
    with zipfile.ZipFile(many, "w") as z:
        for i in range(sh.MAX_ZIP_MEMBERS + 1):
            z.writestr(f"f{i}.dbf", b"x")
    assert refused(sh.read_area_files, [("many.zip", many)]).code == "zip_too_big"
    notzip = tmp_path / "x.zip"
    notzip.write_bytes(b"nope")
    assert refused(sh.read_area_files, [("x.zip", notzip)]).code == "unreadable"
    assert refused(sh.read_area_files, [("a.exe", tmp_path / "evil.zip")]).code == "bad_type"
    assert refused(sh.read_area_files, []).code == "no_file"
    broken = tmp_path / "b.geojson"
    broken.write_text("{not json")
    assert refused(sh.read_area_files, [("b.geojson", broken)]).code == "unreadable"
    monkeypatch.setattr(sh, "MAX_UPLOAD_BYTES", 10)
    assert refused(sh.read_area_files, [("evil.zip", evil)]).code == "too_large"
    monkeypatch.setattr(sh, "MAX_UPLOAD_BYTES", 30 * 1024 * 1024)
    monkeypatch.setattr(sh, "MAX_FEATURES", 2)
    assert refused(sh.read_area_files, [("many.geojson", _write_geojson(tmp_path / "many.geojson", [square(), square(), square()]))]).code == "too_many_shapes"
