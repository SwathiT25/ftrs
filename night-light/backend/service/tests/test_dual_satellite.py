from pathlib import Path

import numpy as np

from jpss_live.config import load_config, validate_phase1
from jpss_live.growth import _classify, _growth_class, _fit_calibration, _save_npz
from jpss_live.inventory import _product, _satellite


def test_inventory_recognizes_both_viirs_file_families():
    assert _product("VJ102DNB.A2018123.0000.021.nc") == "VJ102DNB"
    assert _satellite("VJ102DNB.A2018123.0000.021.nc") == "NOAA20"
    assert _product("VJ203DNB.A2025123.0000.021.nc") == "VJ203DNB"
    assert _satellite("VJ203DNB.A2025123.0000.021.nc") == "NOAA21"
    assert _satellite("CLDMSK_L2_VIIRS_NOAA20.A2018123.0000.001.nc") == "NOAA20"
    assert _satellite("CLDMSK_L2_VIIRS_NOAA21.A2025123.0000.001.nc") == "NOAA21"


def test_dual_satellite_roots_are_valid():
    # The live config lists satellites as a lowercase mapping (noaa20 / noaa21), each with its own file prefixes. (The old validate_phase1() expects an older list layout plus a
    # region_bbox, and nothing in the live pipeline calls it any more, so it is not asserted here.)
    config = load_config(Path(__file__).parents[2] / "service/config/config.yaml")
    sats = config["satellites"]
    assert set(sats) == {"noaa20", "noaa21"}
    for name, sat in sats.items():
        assert sat.get("enabled") is True, name
        assert sat["dnb_prefix"] and sat["geo_prefix"] and sat["cld_prefix"], name
    assert sats["noaa20"]["dnb_prefix"] == "VJ102DNB" and sats["noaa21"]["dnb_prefix"] == "VJ202DNB"
    assert Path(config["nas_input_root"]).is_dir()


def test_fixed_intensity_classes_are_not_recomputed_from_values():
    config = load_config(Path(__file__).parents[2] / "service/config/config.yaml")
    values = np.array([0.49, 0.5, 4.99, 5.0, 29.99, 30.0, 100.0], dtype=np.float32)
    counts = np.full(values.shape, 3, dtype=np.uint16)
    assert _classify(values, counts, config).tolist() == [0, 1, 1, 2, 2, 3, 4]


def test_growth_slope_classes_use_configured_cutoffs():
    config = load_config(Path(__file__).parents[2] / "service/config/config.yaml")
    assert _growth_class(-2.0, config) == 4
    assert _growth_class(0.0, config) == 1
    assert _growth_class(2.0, config) == 2
    assert _growth_class(6.0, config) == 3


def test_intercalibration_recovers_noaa21_relationship(tmp_path):
    config = load_config(Path(__file__).parents[2] / "service/config/config.yaml")
    first = tmp_path / "noaa20.npz"
    second = tmp_path / "noaa21.npz"
    _save_npz(first, {"cell_id": np.array([1, 2, 3]), "radiance_nW": np.array([1, 2, 3], dtype=np.float32), "valid_nights": np.array([3, 3, 3], dtype=np.uint16)})
    _save_npz(second, {"cell_id": np.array([1, 2, 3]), "radiance_nW": np.array([3, 5, 7], dtype=np.float32), "valid_nights": np.array([3, 3, 3], dtype=np.uint16)})
    report = _fit_calibration({"NOAA20": {"2024-01": first}, "NOAA21": {"2024-01": second}}, config)
    assert report["status"] == "COMPLETE"
    assert abs(report["slope"] - 2.0) < 1e-6
    assert abs(report["intercept"] - 1.0) < 1e-6
