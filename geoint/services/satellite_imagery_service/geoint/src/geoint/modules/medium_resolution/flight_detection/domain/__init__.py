from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Optional, Protocol


class DetectorNotConfigured(RuntimeError):
    """No aircraft model is configured. Raised instead of returning an empty (and misleading) result."""


@dataclass(frozen=True)
class Picture:
    picture_id: str
    path: str
    captured: date
    transform: Any = None            # pixel -> lon/lat (affine or similar); the imagery module supplies it


@dataclass(frozen=True)
class Detection:
    picture_id: str
    lon: Optional[float]             # None when the picture has no position (the box in `box` is still valid)
    lat: Optional[float]
    confidence: float
    label: str = "aircraft"
    box: Optional[tuple[float, float, float, float]] = None      # x1, y1, x2, y2 in picture pixels
    polygon: Optional[list[list[float]]] = None                  # the box as a lon/lat ring (closed), when the picture has a position
    in_cloud: bool = False                                       # the box centre lies under a cloud: a cloud-covered hit is less certain


@dataclass
class DetectionResult:
    area: Any                        # GeoJSON geometry
    day: date
    model: str
    model_version: str
    detections: list[Detection] = field(default_factory=list)
    pictures: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)     # e.g. "no picture for 2026-11-20", "picture p3 failed: ..."
    visible_percent: Optional[float] = None           # share of the pictures' valid ground that was NOT under cloud (None = not measured)
    sizes: dict[str, tuple[int, int]] = field(default_factory=dict)   # picture_id -> (width, height), for drawing the boxes

    @property
    def count(self) -> int:
        return len(self.detections)


class Found(list):
    """What a detector returns for one picture: the detections, plus how much of the picture could be seen. A plain list is fine too (nothing measured)."""
    visible_percent: Optional[float] = None
    width: Optional[int] = None
    height: Optional[int] = None


class FlightDetector(Protocol):
    name: str
    version: str

    def detect(self, picture: Picture) -> list[Detection]: ...


class ImagerySource(Protocol):
    def pictures(self, area: Any, day: date) -> list[Picture]: ...
