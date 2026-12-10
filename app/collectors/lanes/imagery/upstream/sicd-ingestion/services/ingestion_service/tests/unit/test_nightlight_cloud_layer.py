"""Cloud-class accumulation and the 4-band cloud GeoTIFF (G1), on a tiny synthetic grid."""
from __future__ import annotations

import numpy as np

from ingestion_service.infrastructure.nightlight.process import Grid


def test_accumulate_cloud_counts_only_the_granule_window():
    g = Grid(lat_min=0.0, lat_max=1.0, lon_min=0.0, lon_max=1.0, res=0.1)      # 10 x 10 cells
    c0 = np.zeros((10, 10), "uint16"); c1 = np.zeros((10, 10), "uint16"); c23 = np.zeros((10, 10), "uint16")
    lat = np.array([[0.95, 0.95], [0.85, 0.85]]); lon = np.array([[0.05, 0.15], [0.05, 0.15]])
    cloud = np.array([[0, 1], [2, 3]])
    g.accumulate_cloud(c0, c1, c23, lat, lon, cloud, np.ones((2, 2), bool))
    assert int(c0.sum()) == 1 and int(c1.sum()) == 1 and int(c23.sum()) == 2
    assert c0[0, 0] == 1 and c1[0, 1] == 1 and c23[1, 0] == 1 and c23[1, 1] == 1
    # a second granule adds to the same cells
    g.accumulate_cloud(c0, c1, c23, lat, lon, cloud, np.ones((2, 2), bool))
    assert c0[0, 0] == 2


def test_accumulate_cloud_ignores_missing_mask():
    g = Grid(lat_min=0.0, lat_max=1.0, lon_min=0.0, lon_max=1.0, res=0.1)
    c0 = np.zeros((10, 10), "uint16"); c1 = np.zeros((10, 10), "uint16"); c23 = np.zeros((10, 10), "uint16")
    lat = np.array([[0.5]]); lon = np.array([[0.5]])
    g.accumulate_cloud(c0, c1, c23, lat, lon, None, np.ones((1, 1), bool))
    assert int(c0.sum() + c1.sum() + c23.sum()) == 0


def test_save_multiband_geotiff_writes_bands_and_descriptions(tmp_path):
    import rasterio

    g = Grid(lat_min=0.0, lat_max=0.5, lon_min=0.0, lon_max=0.5, res=0.1)     # 5 x 5
    bands = [np.full((5, 5), 10, np.uint8), np.full((5, 5), 0, np.uint8), np.full((5, 5), 100, np.uint8), np.full((5, 5), 10, np.uint8)]
    path = tmp_path / "noaa21_2026-01-01_cloud.tif"
    g.save_multiband_geotiff(bands, path, "uint8", 255, descriptions=["cloud0_pct", "cloud1_pct", "cloud_unknown_pct", "reason"])
    with rasterio.open(path) as src:
        assert src.count == 4
        assert src.dtypes[0] == "uint8"
        assert src.descriptions == ("cloud0_pct", "cloud1_pct", "cloud_unknown_pct", "reason")
        assert int(src.read(3)[0, 0]) == 100
