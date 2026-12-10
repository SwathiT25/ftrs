"""PGW-based alignment for a before/after mosaic pair.

The change model must compare the same ground pixels.  Two mosaics from the
same location can still have different extents, origins, or dimensions, so
this module warps both images onto a common grid covering their geographic
intersection.  PGW C/F values are pixel centres; raster boundaries are always
computed with the half-pixel correction.
"""

from __future__ import annotations

import math
import os
from typing import Any, Iterable

import cv2
import numpy as np
from PIL import Image


def read_pgw(path: str) -> list[float]:
    with open(path, encoding="utf-8") as stream:
        values = [float(line.strip()) for line in stream if line.strip()]
    if len(values) < 6:
        raise ValueError(f"Invalid PGW file: {path}")
    return values[:6]


def _world_from_pixel(pgw: list[float], x: float, y: float) -> tuple[float, float]:
    a, d, b, e, c, f = pgw[:6]
    return c + x * a + y * b, f + x * d + y * e


def _world_from_edge(pgw: list[float], x: float, y: float) -> tuple[float, float]:
    return _world_from_pixel(pgw, x - 0.5, y - 0.5)


def bbox_of(pgw: list[float], width: int, height: int) -> tuple[float, float, float, float]:
    points = [_world_from_edge(pgw, x, y) for x, y in ((0, 0), (width, 0), (width, height), (0, height))]
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return min(xs), min(ys), max(xs), max(ys)


def bbox_area(bbox: tuple[float, float, float, float]) -> float:
    west, south, east, north = bbox
    return max(0.0, east - west) * max(0.0, north - south)


def tile_to_bbox(x: int, y: int, z: int) -> tuple[float, float, float, float]:
    n = 2.0 ** z
    west = x / n * 360.0 - 180.0
    east = (x + 1) / n * 360.0 - 180.0
    north = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    south = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + 1) / n))))
    return west, south, east, north


def coverage_mask_for_bboxes(
    pgw: list[float], width: int, height: int, bboxes: Iterable[tuple[float, float, float, float]] | None,
) -> np.ndarray:
    """Mark output pixel centres covered by the source XYZ tiles."""
    boxes = list(bboxes or [])
    if not boxes:
        return np.ones((height, width), dtype=bool)
    a, d, b, e, c, f = pgw[:6]
    if abs(d) > 1e-12 or abs(b) > 1e-12:
        raise ValueError("Tile coverage masks require north-up PGW files")
    x_coords = c + np.arange(width, dtype=np.float64) * a
    y_coords = f + np.arange(height, dtype=np.float64) * e
    covered = np.zeros((height, width), dtype=bool)
    for west, south, east, north in boxes:
        x_ok = (x_coords >= west - 1e-12) & (x_coords <= east + 1e-12)
        y_ok = (y_coords >= south - 1e-12) & (y_coords <= north + 1e-12)
        if np.any(x_ok) and np.any(y_ok):
            covered[np.ix_(y_ok, x_ok)] = True
    return covered


def _optical_coregister(
    reference: np.ndarray,
    moving: np.ndarray,
    valid: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    """Safely refine a PGW-aligned pair with a translation-only ECC pass.

    PGW alignment remains authoritative for the geographic grid. This optional
    refinement only moves the already aligned after-image within that grid to
    absorb small off-nadir/terrain-parallax shifts. Weak or implausible
    correlations are rejected and the original pair is returned unchanged.
    """
    enabled = os.environ.get("GEOINT_CD_OPTICAL_ALIGNMENT", "false").strip().lower()
    if enabled not in {"1", "true", "yes", "on"}:
        return moving, valid, {"optical_alignment": "disabled"}
    height, width = reference.shape[:2]
    if width < 64 or height < 64 or not np.any(valid):
        return moving, valid, {"optical_alignment": "skipped", "reason": "insufficient_valid_pixels"}

    max_shift = float(os.environ.get("GEOINT_CD_MAX_OPTICAL_SHIFT_PX", "100"))
    scale = min(1.0, 1024.0 / max(width, height))
    small_size = (max(32, int(round(width * scale))), max(32, int(round(height * scale))))

    def gray(image: np.ndarray) -> np.ndarray:
        value = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY).astype(np.float32)
        value = cv2.resize(value, small_size, interpolation=cv2.INTER_AREA)
        value = cv2.GaussianBlur(value, (5, 5), 0)
        return cv2.normalize(value, None, 0.0, 1.0, cv2.NORM_MINMAX)

    template = gray(reference)
    input_image = gray(moving)
    small_valid = cv2.resize(valid.astype(np.uint8), small_size, interpolation=cv2.INTER_NEAREST)
    if int(np.count_nonzero(small_valid)) < 1024:
        return moving, valid, {"optical_alignment": "skipped", "reason": "small_valid_area"}

    warp = np.eye(2, 3, dtype=np.float32)
    criteria = (
        cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT,
        int(os.environ.get("GEOINT_CD_ECC_ITERATIONS", "80")),
        float(os.environ.get("GEOINT_CD_ECC_EPSILON", "1e-5")),
    )
    try:
        correlation, warp = cv2.findTransformECC(
            template,
            input_image,
            warp,
            cv2.MOTION_TRANSLATION,
            criteria,
            inputMask=small_valid,
            gaussFiltSize=5,
        )
    except cv2.error as exc:
        return moving, valid, {"optical_alignment": "skipped", "reason": "ecc_failed"}

    dx = float(warp[0, 2]) / scale
    dy = float(warp[1, 2]) / scale
    min_correlation = float(os.environ.get("GEOINT_CD_ECC_MIN_CORRELATION", "0.20"))
    if (
        not math.isfinite(dx)
        or not math.isfinite(dy)
        or not math.isfinite(float(correlation))
        or float(correlation) < min_correlation
        or abs(dx) > max_shift
        or abs(dy) > max_shift
    ):
        return moving, valid, {
            "optical_alignment": "rejected",
            "correlation": round(float(correlation), 4),
            "shift_px": [round(dx, 2), round(dy, 2)],
        }

    translation = np.array([[1.0, 0.0, dx], [0.0, 1.0, dy]], dtype=np.float32)
    aligned = cv2.warpAffine(
        moving,
        translation,
        (width, height),
        flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
        borderMode=cv2.BORDER_REPLICATE,
    )
    aligned_valid = cv2.warpAffine(
        valid.astype(np.uint8),
        translation,
        (width, height),
        flags=cv2.INTER_NEAREST | cv2.WARP_INVERSE_MAP,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=0,
    ).astype(bool)
    return aligned, aligned_valid, {
        "optical_alignment": "applied",
        "correlation": round(float(correlation), 4),
        "shift_px": [round(dx, 2), round(dy, 2)],
    }


def align_pair(
    pre_img: Image.Image,
    pre_pgw: list[float],
    post_img: Image.Image,
    post_pgw: list[float],
    *,
    pre_tile_bboxes: Iterable[tuple[float, float, float, float]] | None = None,
    post_tile_bboxes: Iterable[tuple[float, float, float, float]] | None = None,
) -> tuple[Image.Image, Image.Image, list[float], dict[str, Any]]:
    """Return RGB images on one common PGW grid plus alignment metadata."""
    pre = pre_img.convert("RGB")
    post = post_img.convert("RGB")
    # Materialize once: callers may provide generators, and the same tile
    # footprints are used for masking and for the exported alignment metadata.
    pre_boxes = list(pre_tile_bboxes or [])
    post_boxes = list(post_tile_bboxes or [])
    pre_width, pre_height = pre.size
    post_width, post_height = post.size
    pre_bbox = bbox_of(pre_pgw, pre_width, pre_height)
    post_bbox = bbox_of(post_pgw, post_width, post_height)
    pre_area = bbox_area(pre_bbox)
    post_area = bbox_area(post_bbox)

    lon_min = max(pre_bbox[0], post_bbox[0])
    lat_min = max(pre_bbox[1], post_bbox[1])
    lon_max = min(pre_bbox[2], post_bbox[2])
    lat_max = min(pre_bbox[3], post_bbox[3])
    if lon_max <= lon_min or lat_max <= lat_min:
        raise ValueError(f"Before/after mosaics do not overlap geographically: {pre_bbox} vs {post_bbox}")

    for label, pgw in (("before", pre_pgw), ("after", post_pgw)):
        if abs(pgw[1]) > 1e-12 or abs(pgw[2]) > 1e-12:
            raise ValueError(f"{label} PGW contains rotation terms; north-up mosaics are required")
        if pgw[0] <= 0 or pgw[3] >= 0:
            raise ValueError(f"{label} PGW must have A > 0 and E < 0")

    if pre_area <= post_area:
        a_ref, e_ref, reference = pre_pgw[0], pre_pgw[3], "before"
    else:
        a_ref, e_ref, reference = post_pgw[0], post_pgw[3], "after"

    def grid_size(span: float, resolution: float) -> int:
        raw = span / resolution
        nearest = round(raw)
        if abs(raw - nearest) <= 1e-3:
            return max(1, int(nearest))
        return max(1, int(math.floor(raw + 1e-8)))

    width = grid_size(lon_max - lon_min, a_ref)
    height = grid_size(lat_max - lat_min, abs(e_ref))
    common_pgw = [a_ref, 0.0, 0.0, e_ref, lon_min + a_ref / 2.0, lat_max + e_ref / 2.0]

    def warp(image: Image.Image, pgw: list[float]) -> Image.Image:
        a, _d, _b, e, c, f = pgw[:6]
        matrix = np.array(
            [[a_ref / a, 0.0, (common_pgw[4] - c) / a],
             [0.0, e_ref / e, (common_pgw[5] - f) / e]],
            dtype=np.float64,
        )
        result = cv2.warpAffine(
            np.asarray(image), matrix, (width, height),
            flags=cv2.INTER_CUBIC | cv2.WARP_INVERSE_MAP,
            borderMode=cv2.BORDER_REPLICATE,
        )
        return Image.fromarray(result)

    def warp_valid(source: np.ndarray, pgw: list[float]) -> np.ndarray:
        a, _d, _b, e, c, f = pgw[:6]
        matrix = np.array(
            [[a_ref / a, 0.0, (common_pgw[4] - c) / a],
             [0.0, e_ref / e, (common_pgw[5] - f) / e]],
            dtype=np.float64,
        )
        return cv2.warpAffine(
            source, matrix, (width, height), flags=cv2.INTER_NEAREST | cv2.WARP_INVERSE_MAP,
            borderMode=cv2.BORDER_CONSTANT, borderValue=0,
        ).astype(bool)

    before = warp(pre, pre_pgw)
    after = warp(post, post_pgw)
    pre_valid = warp_valid(np.any(np.asarray(pre) != 0, axis=2).astype(np.uint8), pre_pgw)
    pre_valid &= coverage_mask_for_bboxes(common_pgw, width, height, pre_boxes)
    post_valid = warp_valid(np.any(np.asarray(post) != 0, axis=2).astype(np.uint8), post_pgw)
    post_valid &= coverage_mask_for_bboxes(common_pgw, width, height, post_boxes)
    valid = pre_valid & post_valid

    # PIL may expose a read-only view; the invalid-overlap mask must be
    # applied to writable arrays before the aligned images are returned.
    before_array = np.asarray(before).copy()
    after_array = np.asarray(after).copy()
    before_array[~valid] = 0
    after_array[~valid] = 0

    after_array, optical_valid, optical_meta = _optical_coregister(
        before_array, after_array, valid
    )
    valid &= optical_valid
    before_array[~valid] = 0
    after_array[~valid] = 0

    common_bbox = bbox_of(common_pgw, width, height)
    return Image.fromarray(before_array), Image.fromarray(after_array), common_pgw, {
        "pre_bbox": pre_bbox,
        "post_bbox": post_bbox,
        "pre_area_deg2": pre_area,
        "post_area_deg2": post_area,
        "reference_grid_from": reference,
        "intersection_bbox": (lon_min, lat_min, lon_max, lat_max),
        "common_bbox": common_bbox,
        "output_size": (width, height),
        "valid_mask": valid,
        "pre_valid_mask": pre_valid,
        "post_valid_mask": post_valid,
        "valid_pixels": int(valid.sum()),
        "pre_tile_count": len(pre_boxes),
        "post_tile_count": len(post_boxes),
        **optical_meta,
    }
