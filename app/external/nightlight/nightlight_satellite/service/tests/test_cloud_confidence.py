import csv
import json

import numpy as np
import rasterio
from netCDF4 import Dataset
from PIL import Image

from jpss_live import api
from jpss_live.cloud_confidence import accumulate_classes, build_cloud_classes, class_colors, cloud_root


def test_classes_keep_clear_cloud_unknown_and_mixed_observations_distinct():
    bounds = [70, 29.98, 70.04, 30]
    grid = np.zeros((2, 4), np.uint8)
    lon = np.array([[70.005, 70.015, 70.025, 70.035, 70.005, 70.015, 70.025]])
    lat = np.array([[29.995] * 4 + [29.985] * 3])
    counts = accumulate_classes(grid, lon, lat, np.array([[0, 1, 2, 3, -1, 3, 0]]), bounds)
    accumulate_classes(grid, np.array([[70.025]]), np.array([[29.985]]), np.array([[3]]), bounds)
    assert grid.tolist() == [[1, 2, 4, 8], [16, 8, 9, 0]]
    assert counts == {"0": 2, "1": 1, "2": 1, "3": 2, "unknown": 1}
    colors = class_colors(grid)
    assert len({tuple(p) for p in colors[0]}) == 4
    assert colors[1, 2].tolist() == [192, 132, 252, 110]  # Mixed, not falsely all cloudy.
    assert colors[1, 3, 3] == 0  # No coverage is distinct from clear sky.


def test_builder_uses_native_geolocation_excludes_daylight_and_exports_categories(tmp_path, monkeypatch):
    quality = tmp_path / "quality"
    (quality / "manifests").mkdir(parents=True)
    cfg = {"quality_display_root": str(quality), "nas_output_root": str(tmp_path), "region_bbox": [70, 29.98, 70.04, 30]}
    cloud = tmp_path / "cloud.nc"
    with Dataset(cloud, "w") as ds:
        ds.createDimension("row", 2); ds.createDimension("col", 4)
        geo = ds.createGroup("geolocation_data")
        geo.createVariable("latitude", "f8", ("row", "col"))[:] = [[29.995] * 4, [29.985] * 4]
        geo.createVariable("longitude", "f8", ("row", "col"))[:] = [[70.005, 70.015, 70.025, 70.035]] * 2
        geo.createVariable("solar_zenith", "f8", ("row", "col"))[:] = [[125] * 4, [125, 125, 70, 125]]
        g = ds.createGroup("geophysical_data")
        g.createVariable("Integer_Cloud_Mask", "i1", ("row", "col"))[:] = [[0, 1, 2, 3], [-1, 3, 0, 2]]
    pair = {"night_id": "2025-05-27", "satellite": "NOAA21", "match_key": "sample", "cloud_mask_resolved_path": str(cloud)}
    with (quality / "manifests/pairing_manifest.csv").open("w") as f:
        w = csv.DictWriter(f, fieldnames=list(pair)); w.writeheader(); w.writerow(pair)
    report = {"granules": [{**{k: pair[k] for k in ("night_id", "satellite", "match_key")}, "pixels_in_region": 8}]}
    (quality / "quality_report.json").write_text(json.dumps(report))
    build_cloud_classes(cfg, progress=lambda *a, **k: None)
    folder = cloud_root(cfg) / "daily/2025-05-27"
    with np.load(folder / "geographic_classes.npz") as data:
        assert data["classes"][:, :4].tolist() == [[1, 2, 4, 8], [16, 8, 0, 4]]
        assert not data["classes"][:, 4:].any()  # Any rounding padding has no coverage.
    metadata = json.loads((folder / "metadata.json").read_text())
    assert sum(metadata["native_class_counts"].values()) == 7
    with rasterio.open(folder / "cloud_classes.tif") as ds:
        assert ds.crs.to_epsg() == 3857
        np.testing.assert_array_equal(np.asarray(Image.open(folder / "cloud_classes.png")), class_colors(ds.read(1)))
    modified = (folder / "cloud_classes.png").stat().st_mtime_ns
    build_cloud_classes(cfg, progress=lambda *a, **k: None)
    assert (folder / "cloud_classes.png").stat().st_mtime_ns == modified
    monkeypatch.setattr(api, "config", lambda: cfg)
    monkeypatch.setattr(api, "_quality_root", lambda: quality)
    monkeypatch.setattr(api, "_available_dnb_dates", lambda: [])
    result = api.analysis_inspection_layers("2025-05-27")
    assert result["cloud"]["url"].endswith("cloud_classes.png")
    assert len(result["cloud_legend"]) == 6
    assert api.inspection_export("2025-05-27", "cloud_classes.tif").path.is_file()
