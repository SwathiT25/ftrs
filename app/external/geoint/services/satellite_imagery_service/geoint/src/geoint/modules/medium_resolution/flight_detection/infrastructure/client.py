"""InferenceDetector: the FlightDetector that asks the GPU inference service (the same service change detection uses) to count aircraft in one picture."""
from __future__ import annotations

import os
from typing import Any, Optional

import httpx

from ..domain import Detection, DetectorNotConfigured, Found, Picture


def inference_base_url() -> str:
    base = os.environ.get("GEOINT_CHANGE_DETECTION_URL", "http://127.0.0.1:8000").rstrip("/")
    return base.split("/predict_paths/", 1)[0]


def parse_found(picture_id: str, body: dict[str, Any]) -> Found:
    """The inference service's answer for one picture -> Found (detections + how much could be seen)."""
    out = Found()
    out.visible_percent = body.get("visible_percent")
    out.width, out.height = body.get("width"), body.get("height")
    for d in body.get("detections", []):
        box = tuple(float(v) for v in d["box"]) if d.get("box") else None
        out.append(Detection(picture_id, d.get("lon"), d.get("lat"), float(d["confidence"]), str(d.get("label", "aircraft")), box, d.get("polygon"), bool(d.get("in_cloud", False))))
    return out


class InferenceDetector:
    name = "aircraft"
    version = "unknown"

    def __init__(self, base_url: Optional[str] = None, timeout_s: float = 900.0, min_confidence: float = 0.0, transport: "httpx.BaseTransport | None" = None):
        self.base, self.timeout, self.min_confidence, self._transport = (base_url or inference_base_url()).rstrip("/"), timeout_s, min_confidence, transport

    def info(self) -> dict[str, Any]:
        """The loaded model as the service reports it ({'loaded': bool, 'name', 'version', ...}); {'loaded': False, 'error': ...} when unreachable."""
        try:
            with httpx.Client(timeout=10.0, transport=self._transport) as c:
                r = c.get(f"{self.base}/health")
            r.raise_for_status()
            return {"reachable": True, **(r.json().get("aircraft") or {"loaded": False})}
        except Exception as exc:  # noqa: BLE001
            return {"reachable": False, "loaded": False, "error": f"{type(exc).__name__}"}

    def detect(self, picture: Picture) -> Found:
        try:
            with httpx.Client(timeout=self.timeout, transport=self._transport) as c:
                r = c.post(f"{self.base}/detect_paths/aircraft", data={"path": picture.path, "min_confidence": str(self.min_confidence)})
        except httpx.HTTPError as exc:
            raise RuntimeError(f"the detection service cannot be reached ({type(exc).__name__})") from exc
        if r.status_code == 503:
            raise DetectorNotConfigured(self._detail(r) or "no aircraft model is loaded in the inference service")
        if r.status_code >= 400:
            raise RuntimeError(self._detail(r) or f"the detection service answered HTTP {r.status_code}")
        body = r.json()
        self.name, self.version = str(body.get("model", self.name)), str(body.get("model_version", self.version))
        return parse_found(picture.picture_id, body)

    def detect_bytes(self, raw: bytes, filename: str, pgw_text: Optional[str] = None, min_confidence: float = 0.0) -> dict[str, Any]:
        """Count aircraft in an uploaded picture (nothing is stored anywhere). Returns the service's answer: boxes in picture pixels, positions only when the picture has one."""
        files: dict[str, Any] = {"file": (filename or "picture", raw)}
        if pgw_text:
            files["pgw"] = ("picture.pgw", pgw_text.encode("utf-8"))
        try:
            with httpx.Client(timeout=self.timeout, transport=self._transport) as c:
                r = c.post(f"{self.base}/detect/aircraft", files=files, data={"min_confidence": str(min_confidence)})
        except httpx.HTTPError as exc:
            raise RuntimeError(f"the detection service cannot be reached ({type(exc).__name__})") from exc
        if r.status_code == 503:
            raise DetectorNotConfigured(self._detail(r) or "no aircraft model is loaded in the inference service")
        if r.status_code >= 400:
            raise ValueError(self._detail(r) or f"the detection service answered HTTP {r.status_code}")
        return r.json()

    @staticmethod
    def _detail(r: httpx.Response) -> str:
        try:
            d = r.json().get("detail")
            return d if isinstance(d, str) else ""
        except Exception:  # noqa: BLE001
            return ""
