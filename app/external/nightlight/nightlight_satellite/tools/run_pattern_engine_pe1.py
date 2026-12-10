"""Run Pattern Engine Phase PE1 from completed preprocessing outputs."""

from __future__ import annotations

import json
import os
from pathlib import Path

from jpss_live.config import load_config
from jpss_live.pattern_engine import run_surface


def main() -> None:
    project_root = Path(os.environ.get("JPSS_PROJECT_ROOT", Path.cwd()))
    config = load_config(project_root / "service/config/config.yaml")
    manifest = run_surface(project_root, config)
    print(json.dumps({"status": manifest["status"], "run_id": manifest["run_id"], "outputs": manifest["outputs"]}, indent=2))


if __name__ == "__main__":
    main()
