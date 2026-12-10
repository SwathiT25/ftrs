"""AircraftEngine: run a YOLO-like model over a picture of any size and return clean boxes in the picture's own pixels.

A mosaic is far bigger than the model's input, so the picture is cut into overlapping windows, each window is run, and the boxes are stitched back:
  - optional up-scaling first (small aircraft gain from it), limited by a pixel budget;
  - all-black windows (no picture there) are skipped;
  - a box cut by an INNER window edge is dropped, because the neighbouring window holds the whole object;
  - one global NMS removes what the overlaps found twice.
No GPU or model is needed to test it: it takes any Backend.
"""
from __future__ import annotations

from typing import Any, Optional

import numpy as np

from geoint.modules.medium_resolution.flight_detection.postprocessing.rot_nms import nms, tile_windows


class AircraftEngine:
    def __init__(self, backend: Any, labels: tuple[str, ...], tile: int = 640, overlap: float = 0.25, upscale: float = 1.0, conf: float = 0.25, iou: float = 0.5,
                 batch: int = 8, max_pixels: int = 150_000_000, edge_margin: int = 2, max_det: int = 5000):
        self.backend, self.labels, self.tile, self.overlap, self.upscale = backend, labels, tile, overlap, upscale
        self.conf, self.iou, self.batch, self.max_pixels, self.edge_margin, self.max_det = conf, iou, batch, max_pixels, edge_margin, max_det

    def _scale_for(self, w: int, h: int) -> float:
        s = self.upscale
        if s > 1.0 and w * h * s * s > self.max_pixels:
            s = max(1.0, (self.max_pixels / float(w * h)) ** 0.5)
        return s

    def label(self, cls: int) -> str:
        return self.labels[cls] if 0 <= cls < len(self.labels) else f"class_{cls}"

    def detect(self, rgb: np.ndarray) -> list[dict[str, Any]]:
        """`rgb` is HxWx3 uint8. Returns [{box:(x1,y1,x2,y2), score, cls, label}] in `rgb`'s pixels, best first."""
        from PIL import Image

        h, w = rgb.shape[:2]
        scale = self._scale_for(w, h)
        img = rgb if scale == 1.0 else np.asarray(Image.fromarray(rgb).resize((int(round(w * scale)), int(round(h * scale))), Image.BICUBIC))
        sh, sw = img.shape[:2]
        windows = [wd for wd in tile_windows(sw, sh, self.tile, self.overlap) if img[wd[1]:wd[3], wd[0]:wd[2]].any()]    # skip windows with no picture at all
        boxes: list[np.ndarray] = []
        m = self.edge_margin
        for k in range(0, len(windows), self.batch):
            group = windows[k:k + self.batch]
            for (x0, y0, x1, y1), found in zip(group, self.backend.predict([img[y0:y1, x0:x1] for x0, y0, x1, y1 in group], self.conf, self.iou)):
                for x_1, y_1, x_2, y_2, score, cls in found:
                    cut = ((x_1 <= m and x0 > 0) or (y_1 <= m and y0 > 0) or (x_2 >= (x1 - x0) - m and x1 < sw) or (y_2 >= (y1 - y0) - m and y1 < sh))
                    if cut:
                        continue
                    boxes.append(np.array([x_1 + x0, y_1 + y0, x_2 + x0, y_2 + y0, score, cls], dtype=np.float32))
        if not boxes:
            return []
        arr = np.stack(boxes)
        keep = nms(arr[:, :4], arr[:, 4], self.iou, arr[:, 5].astype(int), self.max_det)
        out = []
        for i in keep:
            x_1, y_1, x_2, y_2, score, cls = (float(v) for v in arr[i])
            box = (max(0.0, x_1 / scale), max(0.0, y_1 / scale), min(float(w), x_2 / scale), min(float(h), y_2 / scale))
            if box[2] - box[0] >= 1.0 and box[3] - box[1] >= 1.0:
                out.append({"box": box, "score": score, "cls": int(cls), "label": self.label(int(cls))})
        return out
