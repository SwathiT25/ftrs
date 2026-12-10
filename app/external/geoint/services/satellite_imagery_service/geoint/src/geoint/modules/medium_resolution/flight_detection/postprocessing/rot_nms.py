"""Pure geometry for aircraft detection: windows over a big picture, YOLO output decoding, NMS, and pixel -> lon/lat. numpy only (pyproj only when a picture is not in degrees)."""
from __future__ import annotations

import math
from typing import Optional, Sequence

import numpy as np

Box = tuple[float, float, float, float]


# ------------------------------------------------------------------------------------------------- windows
def window_starts(length: int, window: int, stride: int) -> list[int]:
    """Start offsets that cover `length` with windows of `window`, the last one flush with the end (never a short window)."""
    if length <= window:
        return [0]
    starts = list(range(0, length - window + 1, max(1, stride)))
    if starts[-1] != length - window:
        starts.append(length - window)
    return starts


def tile_windows(width: int, height: int, tile: int, overlap: float) -> list[tuple[int, int, int, int]]:
    """(x0, y0, x1, y1) windows. Two neighbours overlap by `overlap` of a tile, so an object smaller than that overlap is whole in at least one window."""
    stride = max(1, int(round(tile * (1.0 - min(max(overlap, 0.0), 0.9)))))
    return [(x, y, min(x + tile, width), min(y + tile, height)) for y in window_starts(height, tile, stride) for x in window_starts(width, tile, stride)]


# ------------------------------------------------------------------------------------------------- letterbox
def letterbox(rgb: np.ndarray, size: int) -> tuple[np.ndarray, float, int, int]:
    """Fit an HxWx3 uint8 picture into a size x size square (aspect kept, grey padding). Returns (CHW float32 0..1, scale, pad_x, pad_y)."""
    from PIL import Image

    h, w = rgb.shape[:2]
    scale = min(size / w, size / h)
    nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    img = rgb if (nw, nh) == (w, h) else np.asarray(Image.fromarray(rgb).resize((nw, nh), Image.BILINEAR))
    canvas = np.full((size, size, 3), 114, dtype=np.uint8)
    pad_x, pad_y = (size - nw) // 2, (size - nh) // 2
    canvas[pad_y:pad_y + nh, pad_x:pad_x + nw] = img
    return np.ascontiguousarray(canvas.transpose(2, 0, 1), dtype=np.float32) / 255.0, scale, pad_x, pad_y


def unletterbox(boxes: np.ndarray, scale: float, pad_x: int, pad_y: int) -> np.ndarray:
    """Boxes (n, >=4: x1, y1, x2, y2 first) in the letterboxed square -> the window's own pixels."""
    out = boxes.copy()
    out[:, [0, 2]] = (out[:, [0, 2]] - pad_x) / scale
    out[:, [1, 3]] = (out[:, [1, 3]] - pad_y) / scale
    return out


# ------------------------------------------------------------------------------------------------- NMS + decoding
def iou_matrix(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    x1 = np.maximum(a[:, None, 0], b[None, :, 0]); y1 = np.maximum(a[:, None, 1], b[None, :, 1])
    x2 = np.minimum(a[:, None, 2], b[None, :, 2]); y2 = np.minimum(a[:, None, 3], b[None, :, 3])
    inter = np.clip(x2 - x1, 0, None) * np.clip(y2 - y1, 0, None)
    area = lambda z: np.clip(z[:, 2] - z[:, 0], 0, None) * np.clip(z[:, 3] - z[:, 1], 0, None)
    return inter / np.clip(area(a)[:, None] + area(b)[None, :] - inter, 1e-9, None)


def nms(boxes: np.ndarray, scores: np.ndarray, iou: float, classes: Optional[np.ndarray] = None, max_det: int = 1000) -> list[int]:
    """Greedy non-maximum suppression (class-aware when `classes` is given). Returns kept indices, best score first."""
    if len(boxes) == 0:
        return []
    order = np.argsort(-scores, kind="stable")
    keep: list[int] = []
    while len(order) and len(keep) < max_det:
        i = int(order[0]); keep.append(i)
        if len(order) == 1:
            break
        rest = order[1:]
        over = iou_matrix(boxes[i:i + 1], boxes[rest])[0] > iou
        if classes is not None:
            over &= classes[rest] == classes[i]
        order = rest[~over]
    return keep


def _xywh_to_xyxy(b: np.ndarray) -> np.ndarray:
    out = np.empty_like(b)
    out[:, 0] = b[:, 0] - b[:, 2] / 2; out[:, 1] = b[:, 1] - b[:, 3] / 2
    out[:, 2] = b[:, 0] + b[:, 2] / 2; out[:, 3] = b[:, 1] + b[:, 3] / 2
    return out


def decode_yolo(out: np.ndarray, num_classes: int, conf: float, iou: float, layout: str = "auto", max_det: int = 1000) -> np.ndarray:
    """One picture's raw YOLO output -> (n, 6) float32 rows [x1, y1, x2, y2, score, class] in the model's input pixels, after NMS.

    layout: 'v8' channels-first (4+nc, N); 'v8t' (N, 4+nc); 'v5' (N, 5+nc) with an objectness column; 'e2e' (N, 6) already x1 y1 x2 y2 score class (NMS done in the
    model); 'auto' picks from the shape and the class count (a model exported with its own NMS must say 'e2e').
    """
    a = np.asarray(out, dtype=np.float32)
    if a.ndim == 3:
        a = a[0]
    if a.ndim != 2:
        raise ValueError(f"unexpected model output shape {np.asarray(out).shape}")
    if layout == "auto":
        rows, cols = a.shape
        if rows == 4 + num_classes and cols != rows:
            layout = "v8"
        elif cols == 4 + num_classes:
            layout = "v8t"
        elif cols == 5 + num_classes:
            layout = "v5"
        elif rows == 5 + num_classes:
            layout = "v5c"
        else:
            raise ValueError(f"cannot tell the output layout from shape {a.shape} with {num_classes} class(es); set the layout explicitly")
    if layout == "v8":
        a, layout = a.T, "v8t"
    elif layout == "v5c":
        a, layout = a.T, "v5"
    if layout == "e2e":
        keep = a[:, 4] >= conf
        return a[keep][:max_det, :6].astype(np.float32)
    if layout == "v8t":
        cls_scores = a[:, 4:4 + num_classes]
        scores = cls_scores.max(axis=1); cls = cls_scores.argmax(axis=1)
    elif layout == "v5":
        cls_scores = a[:, 5:5 + num_classes] * a[:, 4:5]
        scores = cls_scores.max(axis=1); cls = cls_scores.argmax(axis=1)
    else:
        raise ValueError(f"unknown layout {layout!r}")
    keep = scores >= conf
    boxes, scores, cls = _xywh_to_xyxy(a[keep, :4]), scores[keep], cls[keep]
    kept = nms(boxes, scores, iou, cls, max_det)
    return np.column_stack([boxes[kept], scores[kept], cls[kept]]).astype(np.float32) if kept else np.zeros((0, 6), np.float32)


# ------------------------------------------------------------------------------------------------- georeferencing
Affine6 = tuple[float, float, float, float, float, float]       # x = a*px + b*py + c ; y = d*px + e*py + f, with (px, py) measured from the picture's top-left CORNER


def affine_from_world_file(pgw: Sequence[float]) -> Affine6:
    """A world file lists [A, D, B, E, C, F] for the CENTRE of the first pixel; move it to the corner."""
    a, d, b, e, c, f = (float(v) for v in pgw[:6])
    return (a, b, c - 0.5 * a - 0.5 * b, d, e, f - 0.5 * d - 0.5 * e)


def affine_from_header(pgw_like: Sequence[float]) -> Affine6:
    """The [a, d, b, e, c, f] a GeoTIFF header gives is already corner based."""
    a, d, b, e, c, f = (float(v) for v in pgw_like[:6])
    return (a, b, c, d, e, f)


def guess_crs(affine: Affine6) -> str:
    """A world file has no CRS. Metre-sized pixels / metre-sized origins mean Web Mercator; anything small is degrees."""
    return "EPSG:3857" if abs(affine[0]) > 1.0 or abs(affine[2]) > 400.0 else "EPSG:4326"


def pixel_to_lonlat(affine: Affine6, crs: str, px: float, py: float) -> tuple[float, float]:
    a, b, c, d, e, f = affine
    x, y = a * px + b * py + c, d * px + e * py + f
    if crs.upper() in ("EPSG:4326", "OGC:CRS84", "WGS84"):
        return float(x), float(y)
    from pyproj import Transformer

    lon, lat = Transformer.from_crs(crs, "EPSG:4326", always_xy=True).transform(x, y)
    return float(lon), float(lat)


def box_to_lonlat(affine: Affine6, crs: str, box: Box) -> tuple[float, float, list[list[float]]]:
    """(centre lon, centre lat, closed lon/lat ring of the box)."""
    x1, y1, x2, y2 = box
    ring = [list(pixel_to_lonlat(affine, crs, x, y)) for x, y in ((x1, y1), (x2, y1), (x2, y2), (x1, y2), (x1, y1))]
    lon, lat = pixel_to_lonlat(affine, crs, (x1 + x2) / 2, (y1 + y2) / 2)
    return lon, lat, ring


def ground_size_m(affine: Affine6, crs: str, width: int, height: int) -> Optional[float]:
    """Metres per pixel (across), to report the picture's resolution. None when it cannot be told."""
    try:
        lon0, lat0 = pixel_to_lonlat(affine, crs, 0, height / 2); lon1, lat1 = pixel_to_lonlat(affine, crs, width, height / 2)
    except Exception:  # noqa: BLE001
        return None
    dx = (lon1 - lon0) * 111_320.0 * math.cos(math.radians((lat0 + lat1) / 2)); dy = (lat1 - lat0) * 110_540.0
    return round(math.hypot(dx, dy) / max(width, 1), 3)
