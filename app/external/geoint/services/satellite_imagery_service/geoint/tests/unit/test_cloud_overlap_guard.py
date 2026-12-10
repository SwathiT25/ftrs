"""No change polygon may cover any part of the cloud union (the union of the before and after clouds)."""
from __future__ import annotations

import numpy as np
import pytest

pytest.importorskip("rasterio")
pytest.importorskip("shapely")

from geoint.modules.medium_resolution.change_detection.postprocessing.polygonize import polygonize_mask, remove_cloud_overlap  # noqa: E402

PGW = [1.0, 0.0, 0.0, -1.0, 0.5, 19.5]          # 1 unit pixels, 20 x 20 grid


def _area(records):
    return sum(r["geometry"].area for r in records)


def _overlap(records, cloud):
    clouds = polygonize_mask(cloud.astype(np.uint8), PGW)
    return sum(r["geometry"].intersection(c["geometry"]).area for r in records for c in clouds)


def test_a_mask_already_cleared_under_cloud_is_left_alone():
    change = np.zeros((20, 20), np.uint8); change[4:10, 3:9] = 1
    cloud = np.zeros((20, 20), np.uint8); cloud[4:10, 9:15] = 255                      # beside the change, touching its edge
    records = polygonize_mask(change, PGW)
    kept, stats = remove_cloud_overlap(records, cloud, PGW)
    assert stats["clipped_polygons"] == 0 and stats["removed_pixels"] == 0 and len(kept) == len(records) and _area(kept) == _area(records)


def test_a_polygon_that_overlaps_cloud_is_cut_back_to_clear_sky():
    change = np.zeros((20, 20), np.uint8); change[4:12, 4:14] = 1                      # 8 x 10 = 80 px
    cloud = np.zeros((20, 20), np.uint8); cloud[6:10, 10:20] = 255                     # covers 4 x 4 = 16 px of the change
    kept, stats = remove_cloud_overlap(polygonize_mask(change, PGW), cloud, PGW)
    assert stats["clipped_polygons"] == 1 and stats["removed_pixels"] == 16
    assert _overlap(kept, cloud) == pytest.approx(0.0, abs=1e-9)                       # nothing left over the cloud
    assert _area(kept) == pytest.approx(80 - 16)
    assert sum(r["changed_pixels"] for r in kept) == 64


def test_a_polygon_wholly_under_cloud_is_dropped_and_the_union_of_both_clouds_counts():
    change = np.zeros((20, 20), np.uint8); change[2:6, 2:6] = 1; change[12:16, 12:16] = 1
    before_cloud = np.zeros((20, 20), np.uint8); before_cloud[1:7, 1:7] = 255
    after_cloud = np.zeros((20, 20), np.uint8); after_cloud[12:14, 12:20] = 255        # half of the second polygon
    union = np.maximum(before_cloud, after_cloud)
    kept, stats = remove_cloud_overlap(polygonize_mask(change, PGW), union, PGW)
    assert stats["dropped_polygons"] == 1 and stats["clipped_polygons"] == 2
    assert _overlap(kept, union) == pytest.approx(0.0, abs=1e-9) and _area(kept) == pytest.approx(8)


def test_no_cloud_means_no_change():
    records = polygonize_mask(np.ones((20, 20), np.uint8), PGW)
    assert remove_cloud_overlap(records, None, PGW)[0] is records
    assert remove_cloud_overlap(records, np.zeros((20, 20), np.uint8), PGW)[1]["clipped_polygons"] == 0
