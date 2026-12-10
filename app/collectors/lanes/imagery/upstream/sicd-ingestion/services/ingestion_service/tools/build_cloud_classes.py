"""Render cloud confidence separately from DNB radiance."""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "service"))
from jpss_live.cloud_confidence import build_cloud_classes
from jpss_live.config import load_config

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--night", action="append")
    args = parser.parse_args()
    build_cloud_classes(load_config(ROOT / "service/config/config.yaml"), args.night)
