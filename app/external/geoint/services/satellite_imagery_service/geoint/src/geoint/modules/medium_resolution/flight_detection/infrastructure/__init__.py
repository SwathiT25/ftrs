from __future__ import annotations

from ..domain import Detection, DetectorNotConfigured, Picture
from .client import InferenceDetector, inference_base_url, parse_found
from .config import AircraftConfig, load_config


class NoDetector:
    """The default until a model exists: refuses to run (an empty result would read as 'no aircraft')."""
    name = "none"
    version = "0"

    def detect(self, picture: Picture) -> list[Detection]:
        raise DetectorNotConfigured("no aircraft model is configured (needs a model and annotated aircraft data)")
