"""Collect unverified bright DNB observations without altering accepted products."""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "service"))
from jpss_live.config import load_config
from jpss_live.light_candidates import build_candidates

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--night", action="append", help="Build one date; repeat for multiple dates")
    args = parser.parse_args()
    build_candidates(load_config(ROOT / "service/config/config.yaml"), args.night)
