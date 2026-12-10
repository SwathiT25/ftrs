"""Regressions for radiance classes and daily raster/map alignment."""

import numpy as np
import polars as pl
import pytest
import rasterio
from rasterio.transform import from_origin, xy
from rasterio.warp import transform

from jpss_live import api


@pytest.fixture
def map_config(monkeypatch, tmp_path):
    monkeypatch.setattr(api, "config", lambda: {"intensity_classes": {
        "noise_min_nW": 0.5, "low_max_nW": 5, "average_max_nW": 30,
    }})
    monkeypatch.setattr(api, "output_root", lambda cfg: tmp_path)
    monkeypatch.setattr(api, "_quality_root", lambda: tmp_path)
    monkeypatch.setattr(api, "output_path", lambda cfg, path: tmp_path / path)


def test_absolute_classes_and_boundaries_do_not_follow_scene_distribution(map_config):
    frame = pl.DataFrame({"rad_nW": [float("nan"), float("inf"), -1, 0, 0.49, 0.5, 4.99, 5, 29.99, 30, 100]})
    result = api._classify_map_radiance(frame, api._map_radiance_breaks())
    assert result["brightness"].to_list() == ["low", "low", "average", "average", "high", "high"]
    dark_scene = pl.DataFrame({"rad_nW": [0.6, 0.7, 0.8]})
    assert api._classify_map_radiance(dark_scene, api._map_radiance_breaks())["brightness"].to_list() == ["low"] * 3


@pytest.mark.parametrize("crs", ["EPSG:4326", "EPSG:3857"])
def test_daily_raster_pixels_keep_their_coordinates_when_region_exceeds_extent(map_config, monkeypatch, tmp_path, crs):
    if crs == "EPSG:4326":
        affine = from_origin(70, 30, 0.02, 0.02)
    else:
        x, y = transform("EPSG:4326", crs, [70], [30])
        affine = from_origin(x[0], y[0], 2226.4, 2226.4)
    radiance = np.array([[1, 7, 50], [0.1, 2, 80]], dtype=np.float32)
    path = tmp_path / "daily.tif"
    with rasterio.open(path, "w", driver="GTiff", width=3, height=2, count=1,
                       dtype="float32", crs=crs, transform=affine, nodata=-9999) as raster:
        raster.write(radiance * 1e-9, 1)
    monkeypatch.setattr(api, "_dnb_map_path", lambda night: path)
    result = api._analysis_map_dnb("2021-11-20", 100, "regional")
    assert result["class_counts"] == {"low": 2, "average": 1, "high": 2}
    assert result["radiance_breaks"] == {"noise_min": 0.5, "low_max": 5, "high_min": 30}
    for row in result["rows"]:
        source_row, source_col = divmod(row["cell_id"], 3)
        x, y = xy(affine, source_row, source_col)
        lon, lat = transform(crs, "EPSG:4326", [x], [y])
        assert row["lon"] == pytest.approx(lon[0], abs=1e-5)
        assert row["lat"] == pytest.approx(lat[0], abs=1e-5)
        assert row["rad_nW"] == pytest.approx(float(radiance[source_row, source_col]))
    for cluster in result["clusters"]:
        peak = next(row for row in result["rows"]
                    if row["lon"] == cluster["peak_lon"] and row["lat"] == cluster["peak_lat"])
        assert peak["rad_nW"] == cluster["max_rad_nW"]
        assert peak["brightness"] == cluster["brightness"]
    empty = api._analysis_map_dnb("2021-11-20", 100, "regional", (10, 10, 11, 11))
    assert empty["total"] == 0
    assert empty["rows"] == []


def test_quality_map_uses_the_same_fixed_classes(map_config, monkeypatch, tmp_path):
    path = tmp_path / "quality.parquet"
    pl.DataFrame({"cell_id": [1, 2, 3, 4], "lon": [70.] * 4, "lat": [30.] * 4,
                  "rad_nW": [0.1, 1., 10., 60.]}).write_parquet(path)
    monkeypatch.setattr(api, "_read_analysis_paths", lambda night: [path])
    result = api.analysis_map("range", 100, "regional", "quality", None, None, None, None)
    assert result["total"] == 3
    assert result["class_counts"] == {"low": 1, "average": 1, "high": 1}
    assert result["radiance_breaks"]["high_min"] == 30


@pytest.mark.parametrize("values,expected", [
    ([1, 10, 60], ["low", "average", "high"]),
    ([1, 1, 1], ["low", "low", "low"]),
    ([0.1, 5, 30], ["average", "high"]),
])
def test_border_light_shares_absolute_classes(map_config, monkeypatch, tmp_path, values, expected):
    from netCDF4 import Dataset

    path = tmp_path / "border.nc"
    with Dataset(path, "w") as dataset:
        dataset.createDimension("cell", 3)
        data = {"row": [0, 0, 0], "col": [0, 1, 2], "lon": [70, 70.02, 70.04],
                "lat": [30, 30, 30], "rad_nW": values, "cloud_clear_frac": [1, 1, 1],
                "below_noise_floor": [0, 0, 0], "edge_flag": [0, 0, 0], "quality_flag": [1, 1, 1]}
        for name, vector in data.items():
            dataset.createVariable(name, "f8", ("cell",))[:] = vector
        dataset.grid_origin_lon = 70
        dataset.grid_origin_lat = 30
        dataset.grid_resolution_deg = 0.02
    monkeypatch.setattr(api, "_border_night_path", lambda night: path)
    monkeypatch.setattr(api, "_outer_neighbor_border_mask", lambda *args: (0, 0, np.ones((1, 3), dtype=np.uint8)))   # country id 1 for every cell
    result = api.analysis_border_light("2021-11-20", 5)
    assert [row["brightness"] for row in result["rows"]] == expected
    assert result["radiance_breaks"]["average_max"] == 30
    with Dataset(path, "a") as dataset:
        dataset.variables["quality_flag"][1] = 0
    assert all(row["cell_id"] != 1 for row in api.analysis_border_light("2021-11-20", 5)["rows"])


@pytest.mark.parametrize("satellite,night", [("NOAA20", "2022-05-01"), ("NOAA20", "2026-08-20"), ("NOAA21", "2024-05-08")])
def test_border_light_finds_the_available_sensor_grid(monkeypatch, tmp_path, satellite, night):
    monkeypatch.setattr(api, "_border_processed_root", lambda: tmp_path)
    path = tmp_path / f"{satellite}_{night}.nc"
    path.touch()
    assert api._border_night_path(night) == path


def test_border_light_reports_missing_grid(monkeypatch, tmp_path):
    monkeypatch.setattr(api, "_border_processed_root", lambda: tmp_path)
    with pytest.raises(api.HTTPException) as error:
        api._border_night_path("2022-05-01")
    assert error.value.status_code == 404
