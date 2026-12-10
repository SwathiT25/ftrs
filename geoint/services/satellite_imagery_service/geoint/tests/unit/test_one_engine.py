"""One change-detection engine: the Fortress scan, the chatbot, the re-processing job and the comparison without a position all go through
``run_change_detection`` (which makes the one call to the model service). A new caller has to be added here on purpose, after a review, so a second
algorithm or a second way of reading the model's answer cannot appear by accident."""
from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "geoint"
FORTRESS_SRC = Path(__file__).resolve().parents[3] / "fortress" / "src" / "fortress"     # the customer package calls the engine too: scan the same rule over both

# modules that call the shared engine
ENGINE_USERS = {
    "modules/assistant/application/live_pipeline.py",      # the chatbot
    "fortress::modules/medium_resolution/daily_scan/application/pipeline.py",            # daily, manual, operation and regrid scans
    "fortress::modules/imagery/maintenance/application/reprocess.py",           # re-processing a stored pair
    "fortress::modules/medium_resolution/scans/place_trigger.py",            # a comparison without a position
}

# files that name the model service's endpoints: the service itself, the adapter, the browser's pass-through, and the code that only builds the URL for the adapter
ENDPOINT_MENTIONS = {
    "modules/medium_resolution/change_detection/gpu/runner.py",       # the model service
    "modules/medium_resolution/change_detection/postprocessing/polygonize.py",  # the model service
    "modules/assistant/application/live_change_detection.py",       # THE adapter
    "modules/assistant/infrastructure/live_config.py",                 # configuration of the adapter
    "modules/medium_resolution/change_detection/gpu/client.py", "modules/medium_resolution/api/change_client.py",   # the Change Detection dialog's pass-through to the same service
    "fortress::modules/medium_resolution/daily_scan/application/pipeline.py", "fortress::modules/imagery/maintenance/application/reprocess.py", "fortress::modules/medium_resolution/scans/place_trigger.py",    # build the URL they hand to the adapter
    "access/policy.py",                                 # route inventory text
    "modules/medium_resolution/flight_detection/infrastructure/client.py",     # counts aircraft in one picture on the same service (its own endpoint, not a comparison); only strips /predict_paths/ from the address
}


# files that read the model service's ADDRESS without running a comparison: the settings, and the regrid job's "is the service up yet?" probe
ADDRESS_READERS = {"platform/config.py", "fortress::modules/imagery/maintenance/application/regrid.py", "modules/medium_resolution/flight_detection/infrastructure/client.py"}   # the aircraft client reads the address to count aircraft, never to compare pictures


def _py_files():
    return [p for root in (SRC, FORTRESS_SRC) if root.exists() for p in root.rglob("*.py") if "__pycache__" not in p.parts]


def _rel(path: Path) -> str:
    """Path relative to its package; files of the customer package are marked ``fortress::``."""
    if FORTRESS_SRC in path.parents:
        return "fortress::" + path.relative_to(FORTRESS_SRC).as_posix()
    return path.relative_to(SRC).as_posix()


def test_the_model_service_is_called_only_through_the_one_adapter():
    users = {_rel(p) for p in _py_files() if re.search(r"\b(call_change_detection|run_change_detection|run_chatbot_change_detect\w*)\(", p.read_text(encoding="utf-8")) and
             _rel(p) != "modules/assistant/application/live_change_detection.py"}
    assert users == ENGINE_USERS, f"new or lost engine callers: {sorted(users ^ ENGINE_USERS)} (review, then update this list)"


def test_only_known_files_mention_the_model_endpoints():
    mentions = {_rel(p) for p in _py_files() if re.search(r"/predict_paths|/predict/|predict_paths/", p.read_text(encoding="utf-8"))}
    assert mentions <= ENDPOINT_MENTIONS, f"a new file talks to the model service: {sorted(mentions - ENDPOINT_MENTIONS)}"


def test_the_adapter_makes_the_only_http_call_to_the_model_service():
    text = (SRC / "modules/assistant/application/live_change_detection.py").read_text(encoding="utf-8")
    assert text.count("def call_change_detection") == 1
    others = [_rel(p) for p in _py_files() if _rel(p) not in ENDPOINT_MENTIONS | ADDRESS_READERS and re.search(r"GEOINT_CHANGE_DETECTION_URL", p.read_text(encoding="utf-8"))]
    assert others == [], f"these read the model service address without being a reviewed caller: {others}"
