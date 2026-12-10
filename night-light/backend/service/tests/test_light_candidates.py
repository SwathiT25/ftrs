import csv
import json

import numpy as np
import polars as pl
import pytest
from fastapi import HTTPException
from netCDF4 import Dataset

from jpss_live import api
from jpss_live.light_candidates import build_candidates, candidate_flags, candidate_root, summarize
from jpss_live.observation_quality import REJECTION_FLAGS as F


def test_candidates_keep_atmospheric_advisories_but_exclude_invalid_measurements():
    a = np.ones((1, 12))
    cfg = {"region_bbox": [70, 20, 80, 30], "solar_zenith_min_deg": 108,
           "view_zenith_max_deg": 60, "noise_min_nW": .5}
    rad = a * 10e-9; rad[0, 6:8] = [-1, .1e-9]
    qa = a * 0; qa[0, 4:6] = [1, 4]; qa[0, 11] = np.nan
    solar = a * 125; solar[0, 8] = 70
    view = a * 20; view[0, 9] = 75
    moon = a * .1; moon[0, 3] = .9
    cloud = np.array([[3, 0, 2, 3, 3, 3, 3, 3, 3, 3, -1, 3]])
    selected, flags, status = candidate_flags(rad, qa, a * 28, a * 77, solar, view, moon, a * 60, cloud, {}, cfg)
    assert np.flatnonzero(selected).tolist() == [0, 1, 2, 3, 4, 9, 10]
    assert status[selected].tolist() == [0, 1, 1, 3, 3, 3, 2]
    assert flags[0, 3] & F["bright_moon"] and flags[0, 9] & F["view_angle"]
    assert flags[0, 10] & F["cloud_unknown_or_unmatched"]
    cloud[0, 3] = 0
    _, flags, _ = candidate_flags(rad, qa, a * 28, a * 77, solar, view, moon, a * 60, cloud, {}, cfg)
    assert flags[0, 3] & F["bright_moon"] and flags[0, 3] & F["cloud_or_uncertain"]


def test_map_peak_preserves_its_own_flags_and_native_source():
    frame = pl.DataFrame({"lon": [77.01, 77.02], "lat": [28.01, 28.02], "rad_nW": [10., 20.],
                          "status": [1, 1], "cloud_confidence": [0, 0], "brightness": ["average", "average"],
                          "qa_flags": [0, 1], "rejection_flags": [16, 18], "source_row": [9, 10]})
    row = summarize(frame, [77, 28, 78, 29]).row(0, named=True)
    assert row["observations"] == 2
    assert row["rad_nW"] == 20 and row["source_row"] == 10
    assert row["qa_flags"] == 1 and row["rejection_flags"] == 18
    assert row["lon"] == 77.02 and row["lat"] == 28.02


@pytest.fixture
def candidate_project(tmp_path, monkeypatch):
    root = tmp_path / "quality"
    (root / "manifests").mkdir(parents=True)
    cfg = {"quality_display_root": str(root), "region_bbox": [77, 27.9, 77.4, 28.1],
           "solar_zenith_min_deg": 108, "view_zenith_max_deg": 60, "noise_min_nW": .5}
    lon = [77.01, 77.06, 77.11, 77.16, 77.21, 77.26, 77.31]
    def create(path, groups):
        with Dataset(path, "w") as ds:
            ds.createDimension("row", 1); ds.createDimension("col", 7)
            for group_name, variables in groups.items():
                g = ds.createGroup(group_name)
                for name, (values, units) in variables.items():
                    v = g.createVariable(name, "f8", ("row", "col"))
                    v[:] = [values]; v.units = units
    geo, dnb, cloud = [tmp_path / name for name in ("geo.nc", "dnb.nc", "cloud.nc")]
    create(geo, {"geolocation_data": {
        "latitude": ([28] * 7, "degrees"), "longitude": (lon, "degrees"),
        "solar_zenith": ([125] * 7, "degrees"), "sensor_zenith": ([20, 20, 20, 20, 20, 75, 20], "degrees"),
        "moon_illumination_fraction": ([10, 10, 10, 10, 90, 10, 10], "percent"), "lunar_zenith": ([60] * 7, "degrees")}})
    create(dnb, {"observation_data": {"DNB_observations": ([10e-9] * 7, "W/cm2/sr"), "DNB_quality_flags": ([0, 0, 0, 4, 0, 0, 0], "1")}})
    create(cloud, {"geolocation_data": {"latitude": ([28] * 7, "degrees"), "longitude": (lon[::-1], "degrees")},
                   "geophysical_data": {"Integer_Cloud_Mask": ([-1, 3, 3, 3, 2, 0, 3], "1")}})
    pair = {"night_id": "2025-05-27", "satellite": "NOAA21", "match_key": "2025-147-1900",
            "dnb_resolved_path": str(dnb), "geo_resolved_path": str(geo), "cloud_mask_resolved_path": str(cloud)}
    with (root / "manifests/pairing_manifest.csv").open("w") as f:
        w = csv.DictWriter(f, fieldnames=list(pair)); w.writeheader(); w.writerow(pair)
    report = {"available_dates": [], "granules": [{"night_id": pair["night_id"], "satellite": pair["satellite"],
               "match_key": pair["match_key"], "pixels_in_region": 7, "accepted": 0}]}
    report_path = root / "quality_report.json"
    report_path.write_text(json.dumps(report)); original = report_path.read_bytes()
    build_candidates(cfg, progress=lambda *a, **k: None)
    assert report_path.read_bytes() == original
    monkeypatch.setattr(api, "config", lambda: cfg)
    return cfg, pair


def test_build_keeps_native_cloudy_pixels_and_does_not_write_accepted_tables(candidate_project):
    cfg, pair = candidate_project
    folder = candidate_root(cfg) / pair["night_id"]
    manifest = json.loads((folder / "manifest.json").read_text())
    assert manifest["observations"] == 6
    assert manifest["counts"] == {"quality_accepted": 1, "cloud_affected": 2, "cloud_unknown": 1, "other_qa": 2}
    path = folder / manifest["granules"][0]["path"]
    native = pl.read_parquet(path)
    assert native["source_col"].to_list() == [0, 1, 2, 4, 5, 6]
    cloudy = native.filter(pl.col("cloud_confidence") == 0).row(0, named=True)
    assert cloudy["cloud_confidence"] == 0 and cloudy["source_col"] == 1
    modified = path.stat().st_mtime_ns
    build_candidates(cfg, progress=lambda *a, **k: None)
    assert path.stat().st_mtime_ns == modified
    assert not (folder.parent.parent / "tables").exists()


def test_api_filters_exact_native_observations_and_validates_downloads(candidate_project):
    cfg, pair = candidate_project
    day = pair["night_id"]
    result = api.analysis_light_candidates(day, status="cloud_affected", limit=100)
    assert result["observations"] == 1 and result["displayed"] == 1
    row = result["rows"][0]
    assert row["cloud_label"] == "Probably clear" and row["qa_reasons"] == ["cloud_or_uncertain"]
    result = api.analysis_candidate_observations(day, bbox="77.20,27.99,77.22,28.01", limit=20, offset=0)
    assert result["total"] == 1 and result["rows"][0]["source_col"] == 4
    assert result["rows"][0]["qa_reasons"] == ["bright_moon"]
    assert api.analysis_light_candidates("range", limit=100)["observations"] == 4
    assert api.analysis_light_candidates("2025-05-28", limit=100)["available"] is False
    assert api.analysis_candidate_dates()["nights"][0]["observations"] == 4
    assert api.candidate_export(day, "NOAA21", pair["match_key"] + ".parquet").path.is_file()
    for kwargs in ({"bbox": "nan,0,78,28"}, {"status": "clearish"}, {"brightness": "bright"}, {"night_id": ".."}, {"cloud_policy": "all"}):
        with pytest.raises(HTTPException):
            api.analysis_light_candidates(**dict({"night_id": day, "limit": 100}, **kwargs))
    with pytest.raises(HTTPException):
        api.candidate_export(day, "NOAA21", "other.parquet")


def test_cloud_screening_applies_to_native_measurements_and_every_map_mode(candidate_project):
    _, pair = candidate_project
    day = pair["night_id"]
    native = api.analysis_candidate_observations(day, limit=100, offset=0)
    assert native["total"] == 4
    assert {r["cloud_confidence"] for r in native["rows"]} == {2, 3}
    assert not {1, 6} & {r["source_col"] for r in native["rows"]}
    for date in (day, "range"):
        for policy, allowed in (("clear_or_probably_clear", {2, 3}), ("clear_only", {3}), ("probably_clear_only", {2})):
            data = api.analysis_light_candidates(date, limit=100, cloud_policy=policy)
            assert data["observations"] == (4 if len(allowed) == 2 else 3 if 3 in allowed else 1)
            assert all(r["cloud_confidence"] in allowed for r in data["rows"])
        assert api.analysis_light_candidates(date, status="cloud_unknown", limit=100)["observations"] == 0
