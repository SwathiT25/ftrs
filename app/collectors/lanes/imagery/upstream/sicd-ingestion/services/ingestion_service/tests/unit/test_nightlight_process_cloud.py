"""Cloud-class layer written next to the nightly radiance (G1): per-cell class 0/1/clear counters and the 4-band GeoTIFF.

Uses a fake swath reader and a small grid, so no real granule, netCDF or NAS is needed.
"""
from __future__ import annotations

import numpy as np
import pytest

from ingestion_service.infrastructure.nightlight import process


@pytest.fixture()
def small_grid():
    return process.Grid(lat_min=0.0, lat_max=1.0, lon_min=0.0, lon_max=1.0, res=0.1)   # 10 x 10


def _swath(cloud: np.ndarray, rad: np.ndarray) -> dict:
    coords = np.arange(0.05, 1.0, 0.1)[: rad.shape[0]]
    lat = np.repeat(coords[:, None], rad.shape[1], axis=1)
    lon = np.tile(coords[None, :], (rad.shape[0], 1))
    shape = lat.shape
    return {
        "radiance_nW": rad.astype("float32"), "latitude": lat, "longitude": lon,
        "solar_zenith": np.full(shape, 120.0), "sensor_zenith": np.full(shape, 10.0),
        "lunar_zenith": np.full(shape, 120.0), "moon_illumination": 0.0,
        "cloud_mask": cloud.astype("float64"), "quality_flags": None, "fire_detections": [],
        "mask_in_range": np.ones(shape, bool), "mask_fill": np.zeros(shape, bool),
    }


def test_accumulate_cloud_counts_window():
    g = process.Grid(lat_min=0.0, lat_max=1.0, lon_min=0.0, lon_max=1.0, res=0.1)
    c0 = np.zeros((10, 10), "uint16"); c1 = np.zeros((10, 10), "uint16"); c23 = np.zeros((10, 10), "uint16")
    lat = np.array([[0.95, 0.95], [0.85, 0.85]]); lon = np.array([[0.05, 0.15], [0.05, 0.15]])
    g.accumulate_cloud(c0, c1, c23, lat, lon, np.array([[0, 1], [2, 3]]), np.ones((2, 2), bool))
    assert c0[0, 0] == 1 and c1[0, 1] == 1 and c23[1, 0] == 1 and c23[1, 1] == 1
    assert int(c0.sum()) == 1 and int(c1.sum()) == 1 and int(c23.sum()) == 2
    g.accumulate_cloud(c0, c1, c23, lat, lon, np.array([[0, 1], [2, 3]]), np.ones((2, 2), bool))
    assert c0[0, 0] == 2                                       # a second granule adds to the same cells


def test_accumulate_cloud_ignores_missing_mask(small_grid):
    c0 = np.zeros((10, 10), "uint16"); c1 = c0.copy(); c23 = c0.copy()
    lat = np.full((5, 5), 0.5); lon = np.full((5, 5), 0.5)
    small_grid.accumulate_cloud(c0, c1, c23, lat, lon, None, np.ones((5, 5), bool))
    assert int(c0.sum() + c1.sum() + c23.sum()) == 0


def _fake_reader(dnb, geo, cld, fire, **kw):
    cloud = np.zeros((10, 10))
    cloud[:, 5:] = 3                                           # left half confident cloud, right half clear
    return _swath(cloud, np.full((10, 10), 5.0))


def test_process_night_writes_cloud_geotiff(tmp_path, small_grid, monkeypatch):
    import rasterio

    monkeypatch.setattr(process, "BUILD_CLOUD_LAYER", True)
    monkeypatch.setattr(process, "discover", lambda data_dir, sat, night: [{"key": "k", "dnb": "d.nc", "geo": "g.nc", "cld": "c.nc", "fires": []}])
    out = tmp_path / "root"
    row = process.process_night(tmp_path / "data", out, "2026-01-05", "noaa21", grid=small_grid, reader=_fake_reader, fire_reader=lambda p: [])
    assert row["cloud_tif"].endswith("noaa21_2026-01-05_cloud.tif")
    with rasterio.open(out / row["cloud_tif"]) as src:
        assert src.count == 5 and src.dtypes[0] == "uint8"
        assert src.descriptions == ("cloud0_pct", "cloud1_pct", "cloud_unknown_pct", "reason", "vza_deg")
        c0 = src.read(1)
        unknown = src.read(3)
        reason = src.read(4)
    assert int(c0[:, :5].mean()) == 100 and int(c0[:, 5:].mean()) == 0
    assert int(unknown.max()) == 0
    assert set(np.unique(reason)) <= {0, 7, 8, 10, 11}          # only documented reason codes


def test_process_night_reason_code_cloud_when_unobserved(tmp_path, small_grid, monkeypatch):
    import rasterio

    monkeypatch.setattr(process, "BUILD_CLOUD_LAYER", True)
    monkeypatch.setattr(process, "discover", lambda data_dir, sat, night: [{"key": "k", "dnb": "d.nc", "geo": "g.nc", "cld": "c.nc", "fires": []}])

    def all_cloud_reader(dnb, geo, cld, fire, **kw):
        sw = _fake_reader(dnb, geo, cld, fire, **kw)
        sw["cloud_mask"] = np.zeros((10, 10))                  # every pixel cloudy -> nothing survives
        return sw

    out = tmp_path / "root"
    row = process.process_night(tmp_path / "data", out, "2026-01-05", "noaa21", grid=small_grid, reader=all_cloud_reader, fire_reader=lambda p: [])
    with rasterio.open(out / row["cloud_tif"]) as src:
        reason = src.read(4)
    assert int((reason == 7).sum()) == 100                      # 7 = cloud


def test_cloud_layer_can_be_switched_off(tmp_path, small_grid, monkeypatch):
    monkeypatch.setattr(process, "BUILD_CLOUD_LAYER", False)
    monkeypatch.setattr(process, "discover", lambda data_dir, sat, night: [{"key": "k", "dnb": "d.nc", "geo": "g.nc", "cld": "c.nc", "fires": []}])
    row = process.process_night(tmp_path / "data", tmp_path / "out", "2026-01-05", "noaa21", grid=small_grid, reader=_fake_reader, fire_reader=lambda p: [])
    assert row["cloud_tif"] == ""


def test_thermal_mask_rules():
    m10 = np.zeros((5, 5)); m10[2, 2] = 20
    m07 = np.zeros((5, 5)); m07[2, 2] = 8
    m08 = np.zeros((5, 5)); m08[2, 2] = 9
    assert bool(process.thermal_mask(m10, m07, m08, None, None)[2, 2])          # detected + 2 confirmations
    assert not bool(process.thermal_mask(m10, m07, None, None, None)[2, 2])     # only 1 confirmation
    i04 = np.full((5, 5), 250.0); i05 = np.full((5, 5), 230.0); i04[2, 2] = 270.0
    assert bool(process.thermal_mask(None, None, None, None, None, i04, i05)[2, 2])   # local (I04-I05) excess


def _write_nc_set(tmp_path):
    import netCDF4 as nc

    shape = (4, 4)
    lat = np.linspace(20.3, 20.0, shape[0])[:, None] * np.ones((1, shape[1]))
    lon = np.linspace(70.0, 70.3, shape[1])[None, :] * np.ones((shape[0], 1))

    def var(group, name, dims=("rows", "cols"), length=None):
        if dims == ("rows", "cols"):
            if "rows" not in group.dimensions:
                group.createDimension("rows", shape[0]); group.createDimension("cols", shape[1])
        elif "lut" not in group.dimensions:
            group.createDimension("lut", length)
        return group.createVariable(name, "f4", dims)

    dnb = tmp_path / "noaa21_2026-01-05_2342IST_dnb.nc"
    with nc.Dataset(dnb, "w") as ds:
        o = ds.createGroup("observation_data")
        v = o.createVariable("DNB_observations", "f4", ("rows", "cols"), fill_value=-999.9) if "rows" in o.dimensions else None
        if v is None:
            o.createDimension("rows", shape[0]); o.createDimension("cols", shape[1])
            v = o.createVariable("DNB_observations", "f4", ("rows", "cols"), fill_value=-999.9)
        v[:] = np.full(shape, 1e-9)
        v.scale_factor, v.add_offset = 1.0, 0.0
        v.valid_min, v.valid_max, v.units = 0.0, 0.04, "Watts/cm^2/steradian"
    geo = tmp_path / "noaa21_2026-01-05_2342IST_geo.nc"
    with nc.Dataset(geo, "w") as ds:
        g = ds.createGroup("geolocation_data")
        var(g, "latitude")[:] = lat
        var(g, "longitude")[:] = lon
        for name, val in (("solar_zenith", 120.0), ("sensor_zenith", 5.0), ("lunar_zenith", 120.0)):
            vv = var(g, name); vv[:] = val / 0.01; vv.scale_factor = 0.01
        mi = var(g, "moon_illumination_fraction"); mi[:] = 0.0; mi.scale_factor = 0.01
    mod = tmp_path / "noaa21_2026-01-05_2342IST_mod.nc"
    with nc.Dataset(mod, "w") as ds:
        o = ds.createGroup("observation_data")
        for b, bg_val, hot_val in (("M07", 1.0, 8.0), ("M08", 1.0, 9.0), ("M10", 3.0, 20.0), ("M12", 290.0, 300.0), ("M13", 290.0, 295.0)):
            arr = np.full(shape, bg_val); arr[0, 0] = hot_val
            v = var(o, b)
            v[:] = arr
            v.valid_max = 65535.0
            if b in ("M12", "M13"):
                lut = var(o, b + "_brightness_temperature_lut", dims=("lut",), length=65536)
                lut[:] = np.arange(65536) * 0.01
    return dnb, geo, mod


def test_read_dnb_swath_extracts_the_thermal_layer(tmp_path):
    dnb, geo, mod = _write_nc_set(tmp_path)
    sw = process.read_dnb_swath(str(dnb), str(geo), mod=str(mod))
    assert sw["thermal"] is not None and sw["thermal"].shape == (4, 4)
    assert bool(sw["thermal"][0, 0])                        # M10 high with M07/M08 confirmation
    # no MOD file: thermal is absent, the swath is still readable
    plain = process.read_dnb_swath(str(dnb), str(geo))
    assert plain["thermal"] is None
    assert plain["radiance_nW"].shape == (4, 4)
