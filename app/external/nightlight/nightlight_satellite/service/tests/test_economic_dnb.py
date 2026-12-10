from pathlib import Path

import numpy as np
import pytest
import rasterio
from fastapi import HTTPException
from rasterio.transform import from_origin

from jpss_live import api


@pytest.fixture
def dnb_project(monkeypatch, tmp_path):
    cfg = {"project_areas": {"Airport": [70.005, 29.965, 70.035, 29.995]},
           "intensity_classes": {"noise_min_nW": 0.5, "low_max_nW": 5, "average_max_nW": 30}}
    monkeypatch.setattr(api, "config", lambda: cfg)
    monkeypatch.setattr(api, "output_root", lambda _: tmp_path)
    monkeypatch.setattr(api, "_quality_root", lambda: tmp_path)
    monkeypatch.setattr(api, "_quality_report", lambda: {"available_dates": ["2026-01-01", "2026-01-02", "2026-01-03"]})
    # api now discovers dates from outputs/nightly + the catalogue (live data); pin them to this fixture's rasters.
    monkeypatch.setattr(api, "_available_dnb_dates", lambda: ["2026-01-01", "2026-01-02", "2026-01-03"])
    api._cached_project_dnb_series.cache_clear()

    def write_day(date, values, image=True):
        folder = tmp_path / "data/overlays/daily" / date
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "night_light_basemap.json").write_text("{}")
        if image:
            (folder / "night_light_basemap.png").touch()
        path = folder / "original_dnb_range.tif"
        with rasterio.open(path, "w", driver="GTiff", width=3, height=3, count=1,
                           dtype="float32", crs="EPSG:4326", transform=from_origin(70, 30, .02, .02), nodata=0) as r:
            r.write(np.asarray(values, dtype=np.float32) * 1e-9, 1)
        return path

    write_day("2026-01-01", [[.1, 1, 100], [10, 60, 80], [20, 20, 20]])
    write_day("2026-01-02", [[0, 0, 100], [0, 0, 80], [20, 20, 20]])
    write_day("2026-01-03", [[.1, .2, 100], [.3, .4, 80], [20, 20, 20]])
    write_day("2026-01-04", [[1] * 3] * 3, image=False)
    return cfg, write_day


def test_economic_map_is_the_same_dnb_detection_clipped_to_bbox(dnb_project):
    bbox = dnb_project[0]["project_areas"]["Airport"]
    normal = api._analysis_map_dnb("2026-01-01", 12000, "source")
    economic = api.analysis_project_area("Airport", "2026-01-01", 12000)
    expected = {r["cell_id"]: (r["rad_nW"], r["brightness"]) for r in normal["rows"]
                if bbox[0] <= r["lon"] <= bbox[2] and bbox[1] <= r["lat"] <= bbox[3]}
    actual = {r["cell_id"]: (r["rad_nW"], r["brightness"]) for r in economic["rows"]}
    assert actual == expected
    assert economic["class_counts"] == {"low": 1, "average": 1, "high": 1}
    assert economic["source"] == "quality_filtered_dnb"
    assert economic["radiance_breaks"] == normal["radiance_breaks"]
    assert economic["observed_cells"] == 4


def test_timeline_omits_missing_coverage_but_preserves_observed_dark_dates(dnb_project):
    dates = api.analysis_projects()["available_dates"]
    assert dates == ["2026-01-01", "2026-01-02", "2026-01-03"]
    assert [row["geotiff_url"].split("/")[3] for row in api.analysis_dnb_basemap_daily()["nights"]] == dates
    timeline = api.analysis_project_timeline("Airport")
    assert timeline["available_dates"] == ["2026-01-01", "2026-01-03"]
    assert timeline["trend"][0]["pixels"] == 3
    assert timeline["trend"][0]["class_counts"] == {"low": 1, "average": 1, "high": 1}
    assert timeline["trend"][1]["pixels"] == 0
    assert timeline["trend"][1]["observed_cells"] == 4


def test_timeline_cache_refreshes_when_raster_or_thresholds_change(dnb_project):
    cfg, write_day = dnb_project
    assert api.analysis_project_timeline("Airport")["trend"][0]["class_counts"]["high"] == 1
    cfg["intensity_classes"]["average_max_nW"] = 90
    assert api.analysis_project_timeline("Airport")["trend"][0]["class_counts"]["high"] == 0
    write_day("2026-01-02", [[1] * 3] * 3)
    assert api.analysis_project_timeline("Airport")["available_dates"] == ["2026-01-01", "2026-01-02", "2026-01-03"]


def test_bbox_edges_never_include_neighboring_pixels_and_no_year_substitution(dnb_project):
    result = api._analysis_map_dnb("2026-01-01", 100, "source", (70.015, 29.975, 70.025, 29.985))
    assert result["observed_cells"] == 0
    assert result["rows"] == []
    with pytest.raises(HTTPException) as exc:
        api.analysis_project_area("Airport", "2026", 100)
    assert exc.value.status_code == 400
