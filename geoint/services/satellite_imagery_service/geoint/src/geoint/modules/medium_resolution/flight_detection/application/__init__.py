from __future__ import annotations

from datetime import date
from typing import Any

from ..domain import DetectionResult, FlightDetector, ImagerySource


def run_flight_detection(area: Any, day: date, imagery: ImagerySource, detector: FlightDetector, min_confidence: float = 0.5) -> DetectionResult:
    """Detect aircraft in every picture that covers `area` on `day`. One bad picture never hides the others: it becomes a gap."""
    result = DetectionResult(area=area, day=day, model=detector.name, model_version=detector.version)
    pics = imagery.pictures(area, day)
    if not pics:
        result.gaps.append(f"no picture for {day.isoformat()}")
        return result
    visible: list[float] = []
    for pic in pics:
        result.pictures.append(pic.picture_id)
        try:
            found = detector.detect(pic)
        except Exception as exc:  # noqa: BLE001 - recorded as evidence, not swallowed
            if type(exc).__name__ == "DetectorNotConfigured":
                raise
            result.gaps.append(f"picture {pic.picture_id} failed: {type(exc).__name__}: {exc}")
            continue
        result.detections += [d for d in found if d.confidence >= min_confidence]
        seen = getattr(found, "visible_percent", None)
        if seen is not None:
            visible.append(float(seen))
        if getattr(found, "width", None) and getattr(found, "height", None):
            result.sizes[pic.picture_id] = (int(found.width), int(found.height))
    result.model, result.model_version = detector.name, detector.version        # a detector learns which model answered only from its answer, so read it after the pictures
    result.detections.sort(key=lambda d: (-d.confidence, d.picture_id))
    if visible:
        result.visible_percent = round(min(visible), 2)       # the worst picture decides how far "none found" can be trusted
    return result
