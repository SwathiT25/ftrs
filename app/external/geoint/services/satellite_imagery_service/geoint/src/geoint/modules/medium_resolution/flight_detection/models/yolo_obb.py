"""Model backends: turn a list of RGB tiles into detections. Chosen by the model file's extension; heavy libraries are imported only when used.

  .onnx                      onnxruntime (GPU when available)          -- exported YOLO, any version whose output layout decode_yolo knows
  .torchscript / .ts         torch.jit (no extra library)              -- exported YOLO
  .pt                        Ultralytics when installed, else TorchScript (a TorchScript archive saved as .pt)

Every backend has the same call: predict(tiles, conf, iou) -> one (n, 6) array per tile, rows [x1, y1, x2, y2, score, class] in that tile's own pixels.
"""
from __future__ import annotations

import logging
from typing import Any, Optional, Protocol, Sequence

import numpy as np

from geoint.modules.medium_resolution.flight_detection.postprocessing.rot_nms import decode_yolo, letterbox, unletterbox

logger = logging.getLogger(__name__)


class ModelUnavailable(RuntimeError):
    """The model file cannot be loaded here (a missing library, a bad file). Carries a sentence an operator can act on."""


class Backend(Protocol):
    name: str

    def predict(self, tiles: Sequence[np.ndarray], conf: float, iou: float) -> list[np.ndarray]: ...


class _Raw:
    """Shared letterbox -> run -> decode -> un-letterbox for models that return a raw YOLO tensor."""
    name = "raw"

    def __init__(self, imgsz: int, num_classes: int, layout: str):
        self.imgsz, self.num_classes, self.layout = imgsz, num_classes, layout

    def _run(self, batch: np.ndarray) -> list[np.ndarray]:       # (N, 3, S, S) float32 -> one raw output per tile
        raise NotImplementedError

    def predict(self, tiles: Sequence[np.ndarray], conf: float, iou: float) -> list[np.ndarray]:
        prepared = [letterbox(t, self.imgsz) for t in tiles]
        raw = self._run(np.stack([p[0] for p in prepared]))
        out = []
        for (_, scale, px, py), r in zip(prepared, raw):
            d = decode_yolo(r, self.num_classes, conf, iou, self.layout)
            out.append(np.column_stack([unletterbox(d, scale, px, py)[:, :4], d[:, 4:6]]).astype(np.float32) if len(d) else np.zeros((0, 6), np.float32))
        return out


class OnnxBackend(_Raw):
    name = "onnx"

    def __init__(self, path: str, imgsz: int, num_classes: int, layout: str, device: str):
        super().__init__(imgsz, num_classes, layout)
        try:
            import onnxruntime as ort
        except ImportError as exc:
            raise ModelUnavailable("This model is an .onnx file but onnxruntime is not installed in the image (pip install onnxruntime-gpu, or onnxruntime for CPU).") from exc
        want = ["CUDAExecutionProvider", "CPUExecutionProvider"] if device.startswith("cuda") else ["CPUExecutionProvider"]
        providers = [p for p in want if p in ort.get_available_providers()] or ["CPUExecutionProvider"]
        self.session = ort.InferenceSession(path, providers=providers)
        meta = self.session.get_inputs()[0]
        self.input_name = meta.name
        h, w = (meta.shape[2], meta.shape[3]) if len(meta.shape) == 4 else (None, None)
        if isinstance(h, int) and isinstance(w, int) and h == w:
            self.imgsz = h                                   # the file knows its own size better than the setting
        self.static_batch = meta.shape[0] if isinstance(meta.shape[0], int) else None

    def _run(self, batch: np.ndarray) -> list[np.ndarray]:
        if self.static_batch is None:
            return list(self.session.run(None, {self.input_name: batch})[0])
        return [self.session.run(None, {self.input_name: batch[i:i + 1]})[0][0] for i in range(len(batch))]


class TorchScriptBackend(_Raw):
    name = "torchscript"

    def __init__(self, path: str, imgsz: int, num_classes: int, layout: str, device: str):
        super().__init__(imgsz, num_classes, layout)
        import torch

        self.torch, self.device = torch, torch.device(device)
        self.model = torch.jit.load(path, map_location=self.device).eval()

    def _run(self, batch: np.ndarray) -> list[np.ndarray]:
        torch = self.torch
        with torch.no_grad():
            out = self.model(torch.from_numpy(batch).to(self.device))
        if isinstance(out, (list, tuple)):
            out = out[0]
        arr = out.detach().float().cpu().numpy()
        return list(arr)


class UltralyticsBackend:
    name = "ultralytics"

    def __init__(self, path: str, imgsz: int, device: str):
        try:
            from ultralytics import YOLO
        except ImportError as exc:
            raise ModelUnavailable("ultralytics is not installed in the image") from exc
        self.model, self.imgsz, self.device = YOLO(path), imgsz, device
        self.names = dict(getattr(self.model, "names", {}) or {})

    def predict(self, tiles: Sequence[np.ndarray], conf: float, iou: float) -> list[np.ndarray]:
        results = self.model.predict([np.ascontiguousarray(t[:, :, ::-1]) for t in tiles], imgsz=self.imgsz, conf=conf, iou=iou, device=self.device, verbose=False)   # it expects BGR
        out = []
        for r in results:
            b = r.boxes
            out.append(np.column_stack([b.xyxy.cpu().numpy(), b.conf.cpu().numpy(), b.cls.cpu().numpy()]).astype(np.float32) if b is not None and len(b) else np.zeros((0, 6), np.float32))
        return out


def load_backend(path: str, imgsz: int, num_classes: int, layout: str, device: str) -> Backend:
    low = path.lower()
    try:
        if low.endswith(".onnx"):
            return OnnxBackend(path, imgsz, num_classes, layout, device)
        if low.endswith((".torchscript", ".ts")):
            return TorchScriptBackend(path, imgsz, num_classes, layout, device)
        if low.endswith(".pt"):
            try:
                return UltralyticsBackend(path, imgsz, device)
            except ModelUnavailable:
                logger.info("ultralytics is not installed; trying %s as a TorchScript archive", path)
                try:
                    return TorchScriptBackend(path, imgsz, num_classes, layout, device)
                except Exception as exc:  # noqa: BLE001
                    raise ModelUnavailable(f"{path} is a .pt file. Install ultralytics in the image, or export the model to ONNX / TorchScript. ({type(exc).__name__})") from exc
    except ModelUnavailable:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ModelUnavailable(f"The aircraft model {path} could not be loaded: {type(exc).__name__}: {exc}") from exc
    raise ModelUnavailable(f"Unknown model file type: {path} (use .onnx, .torchscript or .pt)")
