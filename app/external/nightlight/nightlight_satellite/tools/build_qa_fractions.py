"""Build observation-weighted QA display layers from retained native flags."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "service"))
from jpss_live.config import load_config
from jpss_live.qa_fractions import build_qa_fractions, qa_root

if __name__ == "__main__":
    config = load_config(ROOT / "service/config/config.yaml")
    report = json.loads((qa_root(config).parent.parent / "quality_report.json").read_text())
    build_qa_fractions(config, report)
