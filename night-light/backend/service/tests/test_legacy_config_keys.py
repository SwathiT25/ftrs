"""/plan and /preprocess read settings from the live config.yaml; these tests catch a layout change before the UI does."""
from pathlib import Path

import pytest
from fastapi import HTTPException

from jpss_live import api
from jpss_live.config import load_config
from jpss_live.preprocess import _analysis_satellites

CONFIG = Path(__file__).parents[2] / "service/config/config.yaml"


def test_live_config_has_the_keys_the_planner_and_preprocess_read():
    cfg = load_config(CONFIG)
    assert cfg["night_window_local"]["start"] and cfg["night_window_local"]["end"]
    assert float(cfg["utc_offset_hours"]) == 5.5
    assert len(cfg["region_bbox"]) == 4 and cfg["grid"]["res_deg"] > 0
    assert cfg["solar_zenith_min_deg"] and cfg["view_zenith_max_deg"]


def test_preprocess_satellites_are_uppercase_for_the_mapping_layout():
    assert _analysis_satellites(load_config(CONFIG)) == ["NOAA20", "NOAA21"]
    assert _analysis_satellites({"analysis_satellites": ["NOAA21"], "satellites": ["NOAA20"]}) == ["NOAA21"]


def test_plan_reports_a_missing_config_setting_as_400_not_500(monkeypatch):
    def boom(_request):
        raise KeyError("night_window_local")

    monkeypatch.setattr(api, "_planning_config", boom)
    with pytest.raises(HTTPException) as exc:
        api.plan(api.PlanRequest())
    assert exc.value.status_code == 400 and "night_window_local" in exc.value.detail
