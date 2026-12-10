"""Snow, the second preprocess model: the PyTorch port, the cloud+snow union that keeps change polygons out, and what is stored for it."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

torch = pytest.importorskip("torch")
pytest.importorskip("rasterio")
pytest.importorskip("shapely")

from geoint.modules.medium_resolution.change_detection.postprocessing import polygonize as pp  # noqa: E402
from geoint.modules.medium_resolution.change_detection.preprocessing import snow_mask  # noqa: E402

PGW = [1.0, 0.0, 0.0, -1.0, 0.5, 39.5]          # 1 unit pixels, 40 x 40 grid
WEIGHTS = Path(__file__).resolve().parents[2] / "weights" / "snow" / "best_model.pt"


class _Brightness(torch.nn.Module):
    """Stands in for the network: snow wherever the (caffe-preprocessed) red channel is high, i.e. bright pixels."""

    def forward(self, x):
        snow = x[:, 2:3] > 60.0                                    # channel 2 of a BGR batch is red
        return torch.cat([(~snow).float(), snow.float()], dim=1) * 10.0


def test_the_network_has_the_shape_the_keras_model_had():
    model = snow_mask.build_snow_model().eval()
    with torch.no_grad():
        out = model(torch.zeros(1, 3, 256, 256))
    assert tuple(out.shape) == (1, 2, 256, 256)
    assert 20_000_000 < sum(p.numel() for p in model.parameters()) < 40_000_000          # ResNet50 + ASPP + decoder


@pytest.mark.skipif(not WEIGHTS.is_file(), reason="the converted checkpoint is not installed")
def test_the_converted_checkpoint_loads_and_was_checked_against_keras():
    model, meta = snow_mask.load_snow_checkpoint(snow_mask.build_snow_model(), str(WEIGHTS), torch.device("cpu"))
    assert meta["port_max_abs_diff"] < 1e-4 and "snow" in meta["arch"]
    # a bright white field is snow, a dark field is not
    white = np.full((256, 256, 3), 235, np.uint8)
    dark = np.full((256, 256, 3), 30, np.uint8)
    assert snow_mask.predict_snow_mask(model, torch.device("cpu"), white)["snow_pct"] > snow_mask.predict_snow_mask(model, torch.device("cpu"), dark)["snow_pct"]


def test_a_missing_checkpoint_is_reported_not_guessed():
    with pytest.raises(FileNotFoundError):
        snow_mask.load_snow_checkpoint(snow_mask.build_snow_model(), "/nope/best_model.pt", torch.device("cpu"))


def test_prediction_is_stitched_back_onto_the_original_pixel_grid():
    rgb = np.zeros((300, 520, 3), np.uint8)
    rgb[40:120, 300:450] = 255                                      # a bright block
    out = snow_mask.predict_snow_mask(_Brightness(), torch.device("cpu"), rgb)
    assert out["mask"].shape == (300, 520) and out["mask"].dtype == np.uint8
    assert out["snow_pixels"] == 80 * 150 and out["total_pixels"] == 300 * 520
    assert out["mask"][40:120, 300:450].all() and not out["mask"][:40].any()
    assert out["snow_pct"] == round(100.0 * 80 * 150 / (300 * 520), 2)


def test_a_picture_smaller_than_one_window_still_works():
    rgb = np.full((100, 90, 3), 255, np.uint8)
    out = snow_mask.predict_snow_mask(_Brightness(), torch.device("cpu"), rgb)
    assert out["mask"].shape == (100, 90) and out["snow_pct"] == 100.0


def _inputs():
    change = np.zeros((40, 40), np.uint8); change[2:38, 2:38] = 1                       # change everywhere
    prob = change.astype("float32")
    img = Image.fromarray(np.zeros((40, 40, 3), np.uint8))
    cloud_b = np.zeros((40, 40), np.uint8); cloud_b[:, :6] = 255
    cloud_a = np.zeros((40, 40), np.uint8)
    snow_b = np.zeros((40, 40), np.uint8); snow_b[:6, :] = 255
    snow_a = np.zeros((40, 40), np.uint8); snow_a[:, 34:] = 255
    return change, prob, img, cloud_b, cloud_a, snow_b, snow_a


def test_no_change_polygon_comes_in_the_union_of_cloud_and_snow(tmp_path):
    change, prob, img, cloud_b, cloud_a, snow_b, snow_a = _inputs()
    meta = {"cloud_before": {"cloud_pixels": 240, "cloud_pct": 15.0}, "cloud_after": {"cloud_pixels": 0, "cloud_pct": 0.0},
            "snow_before": {"snow_pixels": 240, "snow_pct": 15.0}, "snow_after": {"snow_pixels": 240, "snow_pct": 15.0}}
    res = pp.run_postprocess(change.copy(), prob.copy(), img, img, PGW, str(tmp_path), "loc_2026-01-01_2026-02-01_m", meta,
                             cloud_before_mask=cloud_b, cloud_after_mask=cloud_a, cloud_union_mask=np.maximum(cloud_b, cloud_a),
                             snow_before_mask=snow_b, snow_after_mask=snow_a, snow_union_mask=np.maximum(snow_b, snow_a))
    excluded = (np.maximum(np.maximum(cloud_b, cloud_a), np.maximum(snow_b, snow_a)) > 0)
    changed = np.asarray(Image.open(res["files"]["mask"]).convert("L")) > 0
    assert not (changed & excluded).any()                                                # the change model's answer is gone under cloud AND snow
    assert changed[6:34, 6:34].all()                                                     # and kept everywhere else
    stats = res["geojson"]["statistics"]
    assert stats["cloud_excluded_pixels"] == int(excluded.sum()) and stats["snow_excluded_pixels"] > 0
    from shapely.geometry import shape
    from shapely.ops import unary_union

    cover = unary_union([shape(f["geometry"]) for f in res["geojson"]["features"]])
    assert cover.intersection(pp.polygonize_mask(excluded.astype(np.uint8), PGW)[0]["geometry"]).area == pytest.approx(0.0, abs=1e-6)


def test_snow_is_written_beside_cloud_and_never_among_the_change_geojson(tmp_path):
    change, prob, img, cloud_b, cloud_a, snow_b, snow_a = _inputs()
    meta = {"snow_before": {"snow_pixels": 240, "snow_pct": 15.0}, "snow_after": {"snow_pixels": 240, "snow_pct": 15.0}}
    res = pp.run_postprocess(change, prob, img, img, PGW, str(tmp_path), "loc_a_b_m", meta, snow_before_mask=snow_b, snow_after_mask=snow_a, snow_union_mask=np.maximum(snow_b, snow_a))
    assert sorted(p.name for p in (tmp_path / "snow").iterdir() if p.suffix == ".png") == ["loc_a_b_m_snow_after.png", "loc_a_b_m_snow_before.png", "loc_a_b_m_snow_union.png"]
    assert [p.name for p in (tmp_path / "geojson").glob("*.geojson")] == ["loc_a_b_m.geojson"]     # the change file is still the only geojson there
    payload = json.loads((tmp_path / "snow" / "loc_a_b_m_snow.geojson").read_text())
    assert {f["properties"]["snow_side"] for f in payload["features"]} == {"before", "after"}
    assert payload["metadata"]["snow"]["before_percentage"] == 15.0 and "snow_area_sqm" in payload["features"][0]["properties"]
    assert res["files"]["snow_geojson"].endswith("loc_a_b_m_snow.geojson") and "cloud_geojson" not in res["files"]
    assert res["geojson"]["metadata"]["snow"]["available"] is True


def test_without_snow_nothing_changes(tmp_path):
    change, prob, img, cloud_b, cloud_a, *_ = _inputs()
    res = pp.run_postprocess(change, prob, img, img, PGW, str(tmp_path), "loc_a_b_m", {}, cloud_before_mask=cloud_b, cloud_after_mask=cloud_a, cloud_union_mask=np.maximum(cloud_b, cloud_a))
    assert not (tmp_path / "snow").exists() and res["snow_geojson"] is None
    assert res["geojson"]["metadata"]["snow"]["available"] is False


def test_cloud_and_snow_of_both_dates_are_unioned_and_the_quality_counts_both():
    from geoint.modules.medium_resolution.change_detection.gpu import runner

    def mk(kind, pct, region):
        m = np.zeros((10, 10), np.uint8); m[region] = 255
        return {"mask": m, f"{kind}_pct": pct, f"{kind}_pixels": int((m > 0).sum()), "total_pixels": 100, "cloud_pct": pct}

    cloud = {"before": mk("cloud", 10.0, (slice(0, 1), slice(None))), "after": mk("cloud", 0.0, (slice(0, 0), slice(None))), "scenario": "one_cloudy", "data_quality": "partial"}
    cloud["union_mask"] = np.maximum(cloud["before"]["mask"], cloud["after"]["mask"])
    snow = {"before": mk("snow", 50.0, (slice(5, 10), slice(None))), "after": mk("snow", 0.0, (slice(0, 0), slice(None)))}
    snow["union_mask"] = np.maximum(snow["before"]["mask"], snow["after"]["mask"])
    excluded, figures = runner._combine_preprocess(cloud, snow)
    assert int(excluded.sum()) == 60 and figures["excluded_pixels"] == 60 and figures["snow_excluded_pixels"] == 50
    assert figures["obscured_before_pct"] == 60.0 and figures["obscured_after_pct"] == 0.0
    assert runner._preprocess_quality(cloud, snow, figures) == ("one_cloudy", "poor")          # 60 % of a picture hidden by cloud + snow is at/above the 40 % limit
    assert runner._combine_preprocess(None, None) [0] is None
    assert runner._preprocess_quality(None, None, {}) == ("unavailable", "unknown")
    only_snow = {**snow, "before": mk("snow", 5.0, (slice(0, 1), slice(None)))}
    only_snow["union_mask"] = only_snow["before"]["mask"]
    ex, fig = runner._combine_preprocess(None, only_snow)
    assert int(ex.sum()) == 10 and runner._preprocess_quality(None, only_snow, fig)[1] == "partial"   # a snowy pair is never "good"
