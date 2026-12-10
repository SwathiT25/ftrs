"""The Georeferencer: matched points give a plain picture a position, bad matches are refused with a plain message."""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest
from affine import Affine
from PIL import Image

from fortress.modules.imagery.uploads.application import imagery_upload as iu

W = H = 400
LON0, LAT0 = 99.78, 40.41


def _picture(tmp_path: Path) -> Path:
    path = tmp_path / "plain_2026-11-12.png"
    Image.fromarray(np.random.default_rng(2).integers(0, 255, (H, W, 3), dtype=np.uint8), "RGB").save(path)
    return path


def _truth(angle_deg: float = 0.0, mirror: bool = False) -> Affine:
    """A real position for the picture: ~5 m pixels, optionally turned."""
    step = 5.0 / 111_320.0
    base = Affine(step, 0, LON0, 0, -step * (-1 if mirror else 1), LAT0)
    return base * Affine.rotation(angle_deg)


def _points(transform: Affine, pixels, noise_px: float = 0.0, seed: int = 1):
    rng = np.random.default_rng(seed)
    out = []
    for px, py in pixels:
        lon, lat = transform * (px, py)
        out.append({"px": px, "py": py, "lon": lon + rng.normal(0, noise_px * transform.a), "lat": lat + rng.normal(0, noise_px * transform.a)})
    return out


CORNERS = [(20, 20), (380, 25), (375, 380), (30, 370)]


def test_four_good_points_recover_the_real_position_to_within_a_pixel(tmp_path):
    truth = _truth()
    report = iu.georeference_with_points(_picture(tmp_path), _points(truth, CORNERS), tmp_path / "out.tif")
    assert report["rmse_px"] < 0.05 and report["points"] == 4 and report["warnings"] == []
    expected_gsd = (5.0 * math.cos(math.radians(LAT0)) + 5.0) / 2                  # the test truth uses the same degrees both ways, so east-west pixels are shorter on the ground
    assert report["gsd_m"] == pytest.approx(expected_gsd, rel=0.02)
    import rasterio

    with rasterio.open(tmp_path / "out.tif") as src:
        assert src.crs.to_epsg() == 4326 and src.count == 4
        assert abs(src.transform.c - truth.c) < truth.a and abs(src.transform.f - truth.f) < truth.a        # the corner is where it should be, within one pixel
    located = iu.inspect_image(tmp_path / "out.tif", "plain_2026-11-12.tif")
    assert located.located and located.date_guess == "2026-11-12" and 3 < located.gsd_m < 6                  # the rest of the upload flow accepts it as any located picture


def test_a_turned_picture_is_fitted_and_straightened_by_the_normal_conversion(tmp_path):
    truth = _truth(angle_deg=25)
    report = iu.georeference_with_points(_picture(tmp_path), _points(truth, CORNERS), tmp_path / "out.tif")
    assert report["rmse_px"] < 0.05 and abs(report["rotation_deg"] - (-25 if report["rotation_deg"] < 0 else 25)) < 1.0 or abs(abs(report["rotation_deg"]) - 25) < 1.0
    located = iu.inspect_image(tmp_path / "out.tif", "x.tif")
    assert located.warnings and "rotated" in located.warnings[0]
    done = iu.convert_to_mosaic(tmp_path / "out.tif", None, None, None, located, tmp_path / "m.png", tmp_path / "m.pgw")
    vals = [float(v) for v in (tmp_path / "m.pgw").read_text().split()]
    assert vals[1] == 0 and vals[2] == 0 and vals[3] < 0                                                          # north up now
    west, south, east, north = done["bounds"]
    for corner in ((0, 0), (W, 0), (W, H), (0, H)):                                                              # and every corner of the turned picture is inside it
        lon, lat = truth * corner
        assert west - 1e-6 <= lon <= east + 1e-6 and south - 1e-6 <= lat <= north + 1e-6


def test_three_points_work_but_say_there_is_no_check(tmp_path):
    report = iu.georeference_with_points(_picture(tmp_path), _points(_truth(), CORNERS[:3]), tmp_path / "o.tif")
    assert any("only 3 points" in w for w in report["warnings"])


def test_a_slightly_noisy_set_warns_and_a_wrong_match_is_refused_naming_the_worst_point(tmp_path):
    noisy = _points(_truth(), CORNERS + [(200, 200)], noise_px=2.0)
    report = iu.georeference_with_points(_picture(tmp_path), noisy, tmp_path / "n.tif")
    assert 0.3 < report["rmse_px"] < iu.max_rmse_px()
    wrong = _points(_truth(), CORNERS + [(200, 200)])
    wrong[4]["lon"] += 200 * _truth().a * 40                                                                      # point 5 matched 40 pixels away from where it should be
    with pytest.raises(iu.UploadError) as err:
        iu.georeference_with_points(_picture(tmp_path), wrong, tmp_path / "w.tif")
    assert err.value.code == "points_disagree" and "point 5" in err.value.message


@pytest.mark.parametrize("points,code", [
    ([], "too_few_points"),
    (_points(_truth(), CORNERS[:2]), "too_few_points"),
    (_points(_truth(), [(10, 10), (100, 100), (200, 200), (300, 300)]), "collinear_points"),
    ([{"px": 10, "py": 10, "lon": 99.8, "lat": 40.4}] * 4, "collinear_points"),
    (_points(_truth(), CORNERS[:3] + [(500, 10)]), "point_outside"),
    ([{"px": "a", "py": 1, "lon": 1, "lat": 1}] * 3, "bad_points"),
    ([{"px": 1, "py": 1, "lon": 99.8, "lat": 95}, {"px": 100, "py": 1, "lon": 99.8, "lat": 40}, {"px": 1, "py": 100, "lon": 99.8, "lat": 40.1}], "point_outside"),
])
def test_unusable_points_are_refused_with_a_code(tmp_path, points, code):
    with pytest.raises(iu.UploadError) as err:
        iu.georeference_with_points(_picture(tmp_path), json.dumps(points) if points else "[]", tmp_path / "x.tif")
    assert err.value.code == code and len(err.value.message) > 25


def test_a_mirrored_match_is_flagged(tmp_path):
    report = iu.georeference_with_points(_picture(tmp_path), _points(_truth(mirror=True), CORNERS), tmp_path / "m.tif")
    assert any("mirrored" in w for w in report["warnings"])
