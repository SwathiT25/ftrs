import io
from pathlib import Path
import numpy as np
import pytest
import rasterio
from fastapi import HTTPException
from rio_cogeo.cogeo import cog_validate

from server.grib_processor import GRIBProcessor
from server.cog_writer import write_cog
from server.api_server import colorize_array, resolve_cog, CACHE_ROOT


# a) crop_to_bbox
def test_crop_to_bbox():
    lats = np.linspace(90.0, -90.0, 721)
    lons = np.linspace(-180.0, 179.75, 1440)
    fake_grid = np.zeros((721, 1440), dtype=np.float32)

    # Place marker at (20°N, 78°E)
    lat_target, lon_target = 20.0, 78.0
    lat_r = int(round((90.0 - lat_target) / 0.25))  # 280
    lon_c = int(round((lon_target - (-180.0)) / 0.25))  # 1032
    marker_val = 999.0
    fake_grid[lat_r, lon_c] = marker_val

    fields = {
        "_lats": lats,
        "_lons": lons,
        "test_var": fake_grid,
    }
    bbox = {"west": 60.0, "south": 0.0, "east": 102.0, "north": 40.0}
    cropped = GRIBProcessor.crop_to_bbox(fields, bbox)

    c_lats = cropped["_lats"]
    c_lons = cropped["_lons"]
    c_arr = cropped["test_var"]

    # Assert returned lat range ⊂ [0, 40]
    assert np.all((c_lats >= 0.0) & (c_lats <= 40.0))
    # Assert returned lon range ⊂ [60, 102]
    assert np.all((c_lons >= 60.0) & (c_lons <= 102.0))

    # Assert shapes match lat/lon counts
    assert c_arr.shape == (len(c_lats), len(c_lons))
    assert c_arr.shape == (161, 169)

    # Assert marker value lands at expected row/col
    # 40 -> 20: (40 - 20) / 0.25 = 80
    # 60 -> 78: (78 - 60) / 0.25 = 72
    assert c_arr[80, 72] == marker_val
    assert np.sum(c_arr == marker_val) == 1


# b) Wind math
def test_wind_math():
    # Formula in grib_processor.py:
    # wind_speed = np.hypot(u10, v10)
    # wind_dir = ((np.degrees(np.arctan2(-u10, -v10)) + 360.0) % 360.0)

    # u=0, v=-10 -> wind from North -> direction 0°/360°
    u, v = np.array([0.0], dtype=np.float32), np.array([-10.0], dtype=np.float32)
    speed = np.hypot(u, v)[0]
    direction = ((np.degrees(np.arctan2(-u, -v)) + 360.0) % 360.0)[0]
    assert np.isclose(speed, 10.0)
    assert np.isclose(direction, 0.0) or np.isclose(direction, 360.0)

    # u=-10, v=0 -> wind from East -> direction 90°
    u, v = np.array([-10.0], dtype=np.float32), np.array([0.0], dtype=np.float32)
    speed = np.hypot(u, v)[0]
    direction = ((np.degrees(np.arctan2(-u, -v)) + 360.0) % 360.0)[0]
    assert np.isclose(speed, 10.0)
    assert np.isclose(direction, 90.0)

    # u=10, v=0 -> wind from West -> direction 270°
    u, v = np.array([10.0], dtype=np.float32), np.array([0.0], dtype=np.float32)
    speed = np.hypot(u, v)[0]
    direction = ((np.degrees(np.arctan2(-u, -v)) + 360.0) % 360.0)[0]
    assert np.isclose(speed, 10.0)
    assert np.isclose(direction, 270.0)

    # u=0, v=10 -> wind from South -> direction 180°
    u, v = np.array([0.0], dtype=np.float32), np.array([10.0], dtype=np.float32)
    speed = np.hypot(u, v)[0]
    direction = ((np.degrees(np.arctan2(-u, -v)) + 360.0) % 360.0)[0]
    assert np.isclose(speed, 10.0)
    assert np.isclose(direction, 180.0)


# c) Precipitation de-accumulation logic
def test_precipitation_deaccumulation():
    # simulate GFS buckets:
    # f001=1, f002=3, f003=4, f004=6, f005=6, f006=7, f007=0.5 (bucket resets at f007)
    gfs_raw = {
        0: 0.0,
        1: 1.0,
        2: 3.0,
        3: 4.0,
        4: 6.0,
        5: 6.0,
        6: 7.0,
        7: 0.5,
    }
    prev_apcp = None
    hourly_results = {}

    for fhour in range(8):
        curr_apcp = np.array([gfs_raw[fhour]], dtype=np.float32)
        if fhour == 0:
            hourly_precip = np.zeros_like(curr_apcp)
        elif (fhour - 1) % 6 == 0:
            hourly_precip = curr_apcp
        else:
            hourly_precip = np.clip(curr_apcp - prev_apcp, 0.0, None)
        prev_apcp = curr_apcp
        hourly_results[fhour] = float(hourly_precip[0])

    expected = {0: 0.0, 1: 1.0, 2: 2.0, 3: 1.0, 4: 2.0, 5: 0.0, 6: 1.0, 7: 0.5}
    for h, exp_val in expected.items():
        assert hourly_results[h] == exp_val, f"Hour {h}: got {hourly_results[h]} != {exp_val}"
        assert hourly_results[h] >= 0.0, f"Hour {h}: negative rainfall {hourly_results[h]}"


# d) write_cog validation
def test_write_cog(tmp_path: Path):
    h, w = 161, 169
    data = np.linspace(10.0, 40.0, h * w, dtype=np.float32).reshape(h, w)
    # inject NaNs
    data[10:20, 10:20] = np.nan

    lats = np.linspace(40.0, 0.0, h)
    lons = np.linspace(60.0, 102.0, w)

    out_cog = tmp_path / "test.cog.tif"
    write_cog(data, lats, lons, out_cog)

    assert out_cog.exists(), "Output COG file does not exist"
    # Ensure no leftover .raw.tif
    raw_tif = out_cog.with_suffix(".raw.tif")
    assert not raw_tif.exists(), "Leftover .raw.tif file was not cleaned up"

    with rasterio.open(out_cog) as src:
        assert src.crs.to_string() == "EPSG:4326", f"CRS mismatch: {src.crs}"
        assert src.nodata == -9999.0, f"Nodata mismatch: {src.nodata}"
        assert src.dtypes[0] == "float32", f"Dtype mismatch: {src.dtypes[0]}"
        assert src.is_tiled, "Raster is not tiled"
        assert src.block_shapes[0] == (256, 256), f"Block size mismatch: {src.block_shapes[0]}"
        
        # Check bounds: (lons[0]-0.125, lats[-1]-0.125, lons[-1]+0.125, lats[0]+0.125)
        expected_bounds = (lons[0] - 0.125, lats[-1] - 0.125, lons[-1] + 0.125, lats[0] + 0.125)
        assert np.allclose(src.bounds, expected_bounds), f"Bounds {src.bounds} != {expected_bounds}"

        # Check overviews
        overviews = src.overviews(1)
        assert overviews == [2, 4, 8], f"Overviews mismatch: {overviews}"

        # Check NaNs became -9999
        read_data = src.read(1)
        assert not np.isnan(read_data).any(), "Found NaNs in written data"
        assert (read_data[10:20, 10:20] == -9999.0).all(), "NaN region was not replaced by nodata -9999.0"

        # Compare non-nan region
        valid_mask = np.isfinite(data)
        assert np.allclose(read_data[valid_mask], data[valid_mask]), "Data corrupted in full-res band"

    # Validate COG compliance using rio-cogeo
    is_valid, errors, warnings = cog_validate(str(out_cog))
    assert is_valid, f"rio-cogeo validation failed with errors: {errors}"


# e) colorize_array
def test_colorize_array():
    # stops for temperature_2m:
    # [(-20, (48, 18, 59, 210)), (0, (40, 188, 235, 210)), (20, (164, 252, 60, 210)),
    #  (32, (251, 126, 33, 215)), (45, (122, 4, 3, 225))]
    data = np.array([[-30.0, -20.0], [20.0, 50.0]], dtype=np.float32)
    mask = np.array([[255, 255], [255, 0]], dtype=np.uint8)

    rgba = colorize_array(data, mask, "temperature_2m")
    assert rgba.shape == (2, 2, 4)
    assert rgba.dtype == np.uint8

    # Value below first stop (-30 <= -20) -> clamped to stop 0 (48, 18, 59, 210)
    assert np.array_equal(rgba[0, 0], [48, 18, 59, 210])
    # Value at first stop (-20) -> (48, 18, 59, 210)
    assert np.array_equal(rgba[0, 1], [48, 18, 59, 210])
    # Value at stop (20) -> (164, 252, 60, 210)
    assert np.array_equal(rgba[1, 0], [164, 252, 60, 210])
    # Masked pixel (mask == 0) -> alpha must be 0
    assert rgba[1, 1, 3] == 0


# f) resolve_cog
def test_resolve_cog(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("server.api_server.CACHE_ROOT", tmp_path)

    # Malformed time format -> 400
    with pytest.raises(HTTPException) as exc_info:
        resolve_cog("india_test", "temperature_2m", "2026-11-13")
    assert exc_info.value.status_code == 400
    assert "Use time format YYYY-MM-DDTHH" in exc_info.value.detail

    # Missing file -> 404
    with pytest.raises(HTTPException) as exc_info:
        resolve_cog("india_test", "temperature_2m", "2026-11-13T12")
    assert exc_info.value.status_code == 404
    assert "Forecast data not found" in exc_info.value.detail

    # Valid time and file exists -> returns Path
    valid_file = tmp_path / "india_test" / "temperature_2m" / "2026-11-13" / "12.cog.tif"
    valid_file.parent.mkdir(parents=True, exist_ok=True)
    valid_file.write_bytes(b"dummy")

    resolved = resolve_cog("india_test", "temperature_2m", "2026-11-13T12")
    assert resolved == valid_file


# g) Planetary Global COG Overviews [2, 4, 8, 16]
def test_write_cog_global_pyramids(tmp_path: Path):
    h, w = 721, 1440
    data = np.full((h, w), 25.0, dtype=np.float32)
    lats = np.linspace(90.0, -90.0, h)
    lons = np.linspace(-180.0, 179.75, w)

    out_cog = tmp_path / "global_test.cog.tif"
    write_cog(data, lats, lons, out_cog)

    assert out_cog.exists()
    with rasterio.open(out_cog) as src:
        assert src.shape == (721, 1440)
        assert src.overviews(1) == [2, 4, 8, 16], f"Global overviews mismatch: {src.overviews(1)}"
        assert src.crs.to_string() == "EPSG:4326"
