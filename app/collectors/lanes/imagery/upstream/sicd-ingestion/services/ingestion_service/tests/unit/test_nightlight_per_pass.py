"""Per-pass products and the night composite (Phase 2), on a small synthetic grid with a fake swath reader."""
from __future__ import annotations

import numpy as np
import pytest

from ingestion_service.infrastructure.nightlight import process


@pytest.fixture()
def small_grid():
    return process.Grid(lat_min=0.0, lat_max=1.0, lon_min=0.0, lon_max=1.0, res=0.1)   # 10 x 10


def _touch(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")


def _make_pass(root, night, pid, sat, cloud_present=True):
    d = root / "nights" / night[:4] / night / "passes" / pid
    hhmm = pid.split("_")[3].replace("IST", "")
    for kind in ("dnb", "geo"):
        _touch(d / f"{sat}_{night}_{hhmm}IST_{kind}.nc")
    if cloud_present:
        _touch(d / f"{sat}_{night}_{hhmm}IST_cloud.nc")
    return d


def _swath(rad_value: float, cloud_value: int, rows: int = 10, cols: int = 10) -> dict:
    coords_r = np.arange(0.05, 0.05 + 0.1 * rows, 0.1)
    coords_c = np.arange(0.05, 0.05 + 0.1 * cols, 0.1)
    lat = np.repeat(coords_r[:, None], cols, axis=1)
    lon = np.tile(coords_c[None, :], (rows, 1))
    return {
        "radiance_nW": np.full((rows, cols), rad_value), "latitude": lat, "longitude": lon,
        "solar_zenith": np.full((rows, cols), 120.0), "sensor_zenith": np.zeros((rows, cols)),
        "lunar_zenith": np.full((rows, cols), 120.0), "moon_illumination": 0.0,
        "cloud_mask": np.full((rows, cols), float(cloud_value)),
        "quality_flags": None, "fire_detections": [], "mask_in_range": np.ones((rows, cols), bool),
        "mask_fill": np.zeros((rows, cols), bool),
    }


def test_per_pass_products_and_composite(tmp_path, small_grid, monkeypatch):
    night = "2026-01-05"
    data = tmp_path / "data"
    p20 = "pass_01_2026-01-05_2350IST_noaa20"
    p21 = "pass_01_2026-01-05_2351IST_noaa21"
    _make_pass(data, night, p20, "noaa20")
    _make_pass(data, night, p21, "noaa21")
    out = tmp_path / "root"

    def reader(dnb, geo, cld, fire, **kw):
        # NOAA-21 is brighter and covers only the left half (rows 0-9, cols 0-4)
        if "noaa21" in dnb:
            return _swath(9.0, 3, rows=10, cols=5)
        return _swath(5.0, 3, rows=10, cols=10)

    monkeypatch.setattr(process, "BUILD_CLOUD_LAYER", True)
    result = process.run_per_pass(data, out, night, sats=("noaa20", "noaa21"), grid=small_grid, reader=reader)
    assert len(result["passes"]) == 2
    assert all(r["masks_tif"] for r in result["passes"])
    assert result["composite"]["passes"] == 2

    import rasterio

    with rasterio.open(out / "nights" / "2026" / night / f"night_{night}.tif") as src:
        assert src.count == 10
        best = src.read(1); rmax = src.read(2); rmed = src.read(3); nobs = src.read(4); sat = src.read(5)
        c0 = src.read(6); vza = src.read(10)
    # left half: both satellites, same view angle -> the brighter (NOAA-21, 9) wins
    assert np.isclose(best[0, 0], 9.0) and np.isclose(rmax[0, 0], 9.0) and np.isclose(rmed[0, 0], 7.0)
    assert nobs[0, 0] == 2 and sat[0, 0] == 2
    assert np.isfinite(c0[0, 0]) and np.isfinite(vza[0, 0])
    # right half: only NOAA-20
    assert np.isclose(best[0, 9], 5.0) and nobs[0, 9] == 1 and sat[0, 9] == 1
