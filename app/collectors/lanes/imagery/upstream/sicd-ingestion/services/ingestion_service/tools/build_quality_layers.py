"""Build separate cloud and noise inspection overlays from retained source masks."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"service"))
from jpss_live.config import load_config
from jpss_live.quality_layers import build_quality_layers
from jpss_live.qa_fractions import build_qa_fractions
from jpss_live.storage import output_root

if __name__ == "__main__":
    config = load_config(ROOT/"service/config/config.yaml")
    target = Path(config.get("quality_display_root") or output_root(config)/"data/quality_v2")
    report = json.loads((target/"quality_report.json").read_text())
    build_quality_layers(config, report)
    build_qa_fractions(config, report)
