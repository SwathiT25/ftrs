"""Pictures with no position are compared on a valid pretend grid: the answer can be sent (no NaN) and its areas count pixels."""
from __future__ import annotations

import json
import math

import numpy as np
from PIL import Image

from geoint.modules.medium_resolution.change_detection.postprocessing import polygonize as pp


def _run(pgw, tmp_path):
    size = 256
    mask = np.zeros((size, size), dtype=np.uint8)
    mask[60:120, 80:160] = 1                                           # a 60 x 80 block of change
    prob = mask.astype("float32")
    img = Image.fromarray(np.zeros((size, size, 3), dtype=np.uint8))
    return pp.run_postprocess(mask, prob, img, img, pgw, str(tmp_path), "t_before_after_m", {"file_name": "t"})


def _numbers(value):
    if isinstance(value, dict):
        for v in value.values():
            yield from _numbers(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _numbers(v)
    elif isinstance(value, float):
        yield value


def test_the_old_fallback_grid_could_not_be_sent_and_the_pretend_grid_can(tmp_path):
    from geoint.modules.medium_resolution.change_detection.gpu.runner import PIXEL_SPACE_PGW

    good = _run(PIXEL_SPACE_PGW, tmp_path / "good")
    json.dumps(good, allow_nan=False, default=lambda o: o.decode("ascii", "ignore") if isinstance(o, bytes) else str(o))      # the real failure was here: "Out of range float values are not JSON compliant: nan"
    assert all(math.isfinite(n) for n in _numbers(good))
    old = _run([1, 0, 0, -1, 0, 0], tmp_path / "old")                   # 1 degree per pixel: the picture lies beyond the poles
    assert any(not math.isfinite(n) for n in _numbers(old)), "the old fallback was expected to produce NaN; if it no longer does, this test can be relaxed"


def test_areas_on_the_pretend_grid_count_pixels(tmp_path):
    from geoint.modules.medium_resolution.change_detection.gpu.runner import PIXEL_SPACE_PGW

    result = _run(PIXEL_SPACE_PGW, tmp_path)
    stats = (result.get("geojson") or {}).get("statistics") or {}
    assert stats.get("changed_pixels") == 60 * 80
    assert abs(stats["changed_area_sqm"] - 4800) / 4800 < 0.05          # one pixel is about one square metre
