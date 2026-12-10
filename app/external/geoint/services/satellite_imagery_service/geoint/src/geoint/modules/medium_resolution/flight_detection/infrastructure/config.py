"""Aircraft-detection settings, read from the environment (nothing hard-coded; every value has a safe default)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

MODEL_NAMES = ("model.onnx", "best.onnx", "aircraft.onnx", "model.torchscript", "best.torchscript", "model.ts", "best.pt", "model.pt")


def _f(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def _i(name: str, default: int) -> int:
    try:
        return int(float(os.environ.get(name, default)))
    except ValueError:
        return default


@dataclass(frozen=True)
class AircraftConfig:
    model_path: Optional[str]            # None = no model file found (the engine then refuses to run; it never returns "no aircraft")
    labels: tuple[str, ...]
    imgsz: int                           # the size the model was trained at (square)
    tile: int                            # window cut from a big picture; defaults to imgsz so one window is one model pass
    overlap: float                       # fraction of a window shared with its neighbour
    upscale: float                       # enlarge the picture first (small aircraft at ~4 m/px gain from 2x); 1 = off
    conf: float                          # the model's own floor; the app stores/uses a stricter minimum
    iou: float
    batch: int
    layout: str                          # YOLO output layout: auto | v8 | v8t | v5 | e2e (ignored for Ultralytics .pt)
    device: str
    max_pixels: int                      # a picture larger than this (after upscaling) is processed at a smaller upscale
    edge_margin: int                     # a box cut by an inner window edge within this many px is dropped (it is whole in the neighbour)
    enabled: bool


def find_model(weights_dir: str) -> Optional[str]:
    explicit = os.environ.get("GEOINT_AIRCRAFT_MODEL", "").strip()
    if explicit:
        return explicit if os.path.isfile(explicit) else None
    folder = Path(weights_dir) / "aircraft"
    for name in MODEL_NAMES:
        if (folder / name).is_file():
            return str(folder / name)
    return None


def load_config(weights_dir: Optional[str] = None, device: Optional[str] = None) -> AircraftConfig:
    weights = weights_dir or os.environ.get("WEIGHTS_DIR", "/app/weights")
    imgsz = max(32, _i("GEOINT_AIRCRAFT_IMGSZ", 640))
    labels = tuple(x.strip() for x in os.environ.get("GEOINT_AIRCRAFT_LABELS", "aircraft").split(",") if x.strip()) or ("aircraft",)
    return AircraftConfig(
        model_path=find_model(weights), labels=labels, imgsz=imgsz, tile=max(64, _i("GEOINT_AIRCRAFT_TILE", imgsz)),
        overlap=min(max(_f("GEOINT_AIRCRAFT_OVERLAP", 0.25), 0.0), 0.75), upscale=min(max(_f("GEOINT_AIRCRAFT_UPSCALE", 1.0), 0.25), 8.0),
        conf=min(max(_f("GEOINT_AIRCRAFT_CONF", 0.25), 0.01), 0.99), iou=min(max(_f("GEOINT_AIRCRAFT_IOU", 0.5), 0.05), 0.95),
        batch=max(1, _i("GEOINT_AIRCRAFT_BATCH", 8)), layout=os.environ.get("GEOINT_AIRCRAFT_LAYOUT", "auto").strip().lower() or "auto",
        device=device or os.environ.get("DEVICE", "cpu"), max_pixels=max(1_000_000, _i("GEOINT_AIRCRAFT_MAX_PIXELS", 150_000_000)),
        edge_margin=max(0, _i("GEOINT_AIRCRAFT_EDGE_MARGIN", 2)),
        enabled=os.environ.get("GEOINT_AIRCRAFT_ENABLED", "true").strip().lower() not in ("0", "false", "no"))
