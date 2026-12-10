"""What a customer module calls aircraft detection through (re-exported by ``geoint.sdk.core.flight_detection``; a customer never imports the module paths)."""
from __future__ import annotations

from geoint.modules.medium_resolution.flight_detection.domain import Detection, DetectionResult, DetectorNotConfigured, Found, Picture
from geoint.modules.medium_resolution.flight_detection.infrastructure.client import InferenceDetector, inference_base_url
from geoint.modules.medium_resolution.flight_detection.infrastructure.config import load_config
from geoint.modules.medium_resolution.flight_detection.application import run_flight_detection

__all__ = ["Detection", "DetectionResult", "DetectorNotConfigured", "Found", "Picture", "InferenceDetector", "inference_base_url", "load_config", "run_flight_detection"]
