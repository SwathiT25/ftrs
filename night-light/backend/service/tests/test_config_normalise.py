from jpss_live.config import normalise_config, satellite_names


def test_satellite_names_from_mapping_are_uppercase_and_enabled_only():
    cfg = {"satellites": {"noaa20": {"enabled": True}, "noaa21": {"enabled": True}, "x": {"enabled": False}}}
    assert satellite_names(cfg) == ["NOAA20", "NOAA21"]
    assert isinstance(cfg["satellites"], dict)  # the mapping with per-satellite prefixes is preserved


def test_satellite_names_from_list_are_uppercased():
    assert satellite_names({"satellites": ["noaa20", "NOAA21"]}) == ["NOAA20", "NOAA21"]
    assert satellite_names({}) == []


def test_region_bbox_derived_from_domain():
    cfg = normalise_config({"domain": {"lat_min": -15.0, "lat_max": 75.0, "lon_min": 25.0, "lon_max": 180.0}})
    assert cfg["region_bbox"] == [25.0, -15.0, 180.0, 75.0]


def test_explicit_region_bbox_is_kept():
    cfg = normalise_config({"region_bbox": [1, 2, 3, 4], "domain": {"lat_min": 0, "lat_max": 1, "lon_min": 0, "lon_max": 1}})
    assert cfg["region_bbox"] == [1, 2, 3, 4]


def test_missing_keys_do_not_raise():
    assert normalise_config({}) == {}


def test_preprocessing_values_are_lifted_to_top_level_only_when_missing():
    pre = {"grid": {"res_deg": 0.004}, "solar_zenith_min_deg": 108.0, "view_zenith_max_deg": 60.0}
    cfg = normalise_config({"preprocessing": dict(pre)})
    assert cfg["grid"] == {"res_deg": 0.004} and cfg["solar_zenith_min_deg"] == 108.0 and cfg["view_zenith_max_deg"] == 60.0
    kept = normalise_config({"grid": {"res_deg": 1.0}, "preprocessing": dict(pre)})
    assert kept["grid"] == {"res_deg": 1.0}
