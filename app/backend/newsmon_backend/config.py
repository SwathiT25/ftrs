"""
config.py
=========
All paths here can be overridden with environment variables when this is
deployed against the real production log locations. Until then, they point
at the bundled sample data (real logs provided during development) so the
UI works out of the box.

To point this at the real SATP / GDELT servers later, set:
    SATP_LOG_DIR=/actual/path/on/that/server
    GDELT_LOG_DIR=/actual/path/on/that/server  # directory containing trusted_pipeline_*.log, gdelt_daily_pipeline_*.log and checkpoint JSONs
and restart the backend. No code changes needed.
"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
SAMPLE_DATA_DIR = BASE_DIR / "data" / "sample_logs"

SATP_LOG_DIR = Path(os.environ.get("SATP_LOG_DIR", SAMPLE_DATA_DIR / "satp"))
SATP_LOG_URL = os.environ.get("SATP_LOG_URL", "").strip()          # e.g. http://192.168.200.15:8765/logs?lines=5000
SATP_HEALTH_URL = os.environ.get("SATP_HEALTH_URL", "").strip()    # e.g. http://192.168.200.15:8765/health
GDELT_LOG_DIR = Path(os.environ.get("GDELT_LOG_DIR", SAMPLE_DATA_DIR / "gdelt"))

# How stale a pipeline's last activity can be before we call it
# Warning / Critical / Not Reporting. Tuned to each pipeline's real cadence.
SLA_HOURS = {
    # SATP - daily pipelines
    "satp.terrorism_updates": {"cadence": "daily", "warn": 30, "critical": 48, "not_reporting": 96},
    "satp.incidents":         {"cadence": "daily", "warn": 30, "critical": 48, "not_reporting": 96},
    "satp.second_sight":      {"cadence": "daily", "warn": 30, "critical": 48, "not_reporting": 96},
    "satp.assessments":       {"cadence": "daily", "warn": 30, "critical": 48, "not_reporting": 96},
    "satp.documents":         {"cadence": "daily", "warn": 30, "critical": 48, "not_reporting": 96},
    # GDELT
    "gdelt.trusted_scraping": {"cadence": "hourly", "warn": 3, "critical": 6, "not_reporting": 24},
    "gdelt.daily_ingestion":  {"cadence": "hourly", "warn": 3, "critical": 6, "not_reporting": 24},
}

# Threshold used to flag a "chronic" (sustained) failure pattern rather than
# treating every run's failure count as isolated noise.
CHRONIC_FAILURE_RATE_THRESHOLD = 0.25   # 25%+ of items failing
CHRONIC_FAILURE_MIN_RUNS = 4            # ...across at least this many recent runs
