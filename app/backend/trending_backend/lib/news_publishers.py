"""Publisher registry support for the News dashboard."""
from pathlib import Path
import csv

from . import news_config as C

REGISTRY_FILE = C.DATA_DIR / "publisher_registry.csv"


def load_registry() -> dict:
    if not REGISTRY_FILE.exists():
        return {}
    with REGISTRY_FILE.open(newline="", encoding="utf-8") as fh:
        return {row.get("domain", row.get("source_domain", "")): row for row in csv.DictReader(fh) if row}
