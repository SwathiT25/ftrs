"""A polygon place is judged inside its own shape: changed shapes are cut to it, the numbers are recomputed for it, and the files agree."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from shapely.geometry import box, shape

from geoint.modules.imagery.clipping import raster_clip as clip
from geoint.modules.imagery.domain.aoi_shapes import geodesic_area_m2

LON, LAT = 99.7894, 40.4014
H = 0.01                                           # the picture: 0.02 deg square (about 2.2 x 1.7 km)
PICTURE = box(LON - H, LAT - H, LON + H, LAT + H)


def _payload(features):
    area = geodesic_area_m2(PICTURE)
    return {"type": "FeatureCollection", "name": "x", "metadata": {"image": {"total_area_sqm": area, "total_pixels": 100000}, "model": {"name": "m"}},
            "statistics": {"feature_count": len(features), "changed_pixels": sum(f["properties"]["changed_pixels"] for f in features),
                           "changed_area_sqm": sum(f["properties"]["changed_area_sqm"] for f in features), "change_percentage": 1.0, "valid_pixels": 80000,
                           "valid_area_sqm": area * 0.8, "cloud_excluded_pixels": 20000, "cloud_excluded_area_sqm": area * 0.2},
            "features": features}


def _feature(i, geom, sqm, px):
    return {"type": "Feature", "id": f"change_{i:03d}", "properties": {"changed_pixels": px, "changed_area_sqm": sqm}, "geometry": json.loads(json.dumps(geom.__geo_interface__))}


AOI = box(LON - H / 2, LAT - H / 2, LON + H / 2, LAT + H / 2)       # a quarter of the picture, in the middle
INSIDE = box(LON - 0.002, LAT - 0.002, LON + 0.002, LAT + 0.002)
OUTSIDE = box(LON + 0.007, LAT + 0.007, LON + 0.009, LAT + 0.009)
HALF = box(LON + H / 2 - 0.002, LAT - 0.002, LON + H / 2 + 0.002, LAT + 0.002)      # straddles the polygon's east edge


def test_shapes_outside_go_shapes_inside_stay_and_a_straddling_one_keeps_its_inside_half():
    kept = clip.clip_features([_feature(1, INSIDE, 1000.0, 50), _feature(2, OUTSIDE, 500.0, 25), _feature(3, HALF, 800.0, 40)], AOI)
    assert [f["id"] for f in kept] == ["change_001", "change_002"]                      # renumbered after the one outside was dropped
    assert kept[0]["properties"] == {"changed_pixels": 50, "changed_area_sqm": 1000.0}
    ratio = geodesic_area_m2(shape(kept[1]["geometry"])) / geodesic_area_m2(HALF)
    assert ratio == pytest.approx(0.5, abs=0.02)
    assert kept[1]["properties"]["changed_area_sqm"] == pytest.approx(800.0 * ratio, rel=0.01)
    assert kept[1]["properties"]["changed_pixels"] == pytest.approx(40 * ratio, abs=1)


def test_statistics_are_recomputed_for_the_polygon():
    out = clip.clip_geojson(_payload([_feature(1, INSIDE, 1000.0, 50), _feature(2, OUTSIDE, 500.0, 25)]), AOI)
    s = out["statistics"]
    aoi_area, picture_area = geodesic_area_m2(AOI), geodesic_area_m2(PICTURE)
    assert s["feature_count"] == 1 and s["changed_area_sqm"] == 1000.0 and s["changed_pixels"] == 50
    assert s["aoi_area_sqm"] == pytest.approx(aoi_area, abs=1) and s["clipped_to_aoi"] and s["valid_area_estimated"]
    assert s["valid_area_sqm"] == pytest.approx(picture_area * 0.8 * aoi_area / picture_area, rel=1e-3)         # the picture's valid area scaled to the polygon
    assert s["change_percentage"] == pytest.approx(1000.0 / s["valid_area_sqm"] * 100, abs=0.005)           # stored to two decimals
    assert out["metadata"]["aoi"]["clipped"] and out["metadata"]["model"] == {"name": "m"}                  # nothing else in the file is lost


def test_no_change_inside_gives_zero_not_an_error_and_a_polygon_bigger_than_the_picture_does_not_inflate_the_area():
    out = clip.clip_geojson(_payload([_feature(1, OUTSIDE, 500.0, 25)]), AOI)
    assert out["features"] == [] and out["statistics"]["feature_count"] == 0 and out["statistics"]["change_percentage"] == 0.0
    big = box(LON - 1, LAT - 1, LON + 1, LAT + 1)
    full = clip.clip_geojson(_payload([_feature(1, INSIDE, 1000.0, 50)]), big)
    assert full["statistics"]["valid_area_sqm"] == pytest.approx(geodesic_area_m2(PICTURE) * 0.8, rel=1e-6)


def test_the_result_the_geojson_file_and_the_shapefile_all_agree(tmp_path):
    import geopandas as gpd

    out = tmp_path / "out"
    (out / "geojson").mkdir(parents=True)
    (out / "shapefile").mkdir()
    payload = _payload([_feature(1, INSIDE, 1000.0, 50), _feature(2, OUTSIDE, 500.0, 25)])
    (out / "geojson" / "p_before_after_m.geojson").write_text(json.dumps(payload))
    gpd.GeoDataFrame({"id": ["change_001", "change_002"]}, geometry=[INSIDE, OUTSIDE], crs="EPSG:4326").to_file(out / "shapefile" / "p_before_after_m.shp")
    gpd.GeoDataFrame({"id": ["c"]}, geometry=[INSIDE], crs="EPSG:4326").to_file(out / "shapefile" / "p_cloud.shp")           # a cloud layer: left alone
    result = {"geojson": payload, "file_id": "p_before_after_m", "output_dir": str(out), "request_id": "r"}
    assert clip.clip_result(result, AOI) is True
    on_disk = json.loads((out / "geojson" / "p_before_after_m.geojson").read_text())
    assert on_disk == result["geojson"] and len(on_disk["features"]) == 1
    assert len(gpd.read_file(out / "shapefile" / "p_before_after_m.shp")) == 1                                    # the exported shapefile has only the inside shape
    assert len(gpd.read_file(out / "shapefile" / "p_cloud.shp")) == 1
    assert result["area_change_sq_m"] == 1000.0 and result["total_area_sq_km"] == pytest.approx(geodesic_area_m2(AOI) / 1e6, rel=1e-6)
    assert result["change_percentage"] == pytest.approx(1000.0 / geodesic_area_m2(AOI) * 100, rel=1e-3)
    assert result["geojson_stats"]["feature_count"] == 1 and result["geojson_stats"]["valid_area_sqkm"] == pytest.approx(result["geojson"]["statistics"]["valid_area_sqm"] / 1e6, rel=1e-3)


def test_a_result_without_geojson_is_left_alone():
    assert clip.clip_result({"area_change_sq_m": 5}, AOI) is False
