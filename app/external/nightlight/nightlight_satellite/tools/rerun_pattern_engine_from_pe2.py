"""Refresh PE2-PE9 for an existing PE1 run after algorithm changes."""

from __future__ import annotations

import os
from pathlib import Path

from jpss_live.config import load_config
from jpss_live.pattern_engine.engine import run_pe2, run_pe3, run_pe4, run_pe5_pe6, run_pe7, run_pe8, run_pe9


def main() -> None:
    project_root = Path(os.environ.get("JPSS_PROJECT_ROOT", Path.cwd()))
    run_id = os.environ.get("PATTERN_RUN_ID", "").strip()
    if not run_id:
        raise SystemExit("PATTERN_RUN_ID is required")
    config = load_config(project_root / "service/config/config.yaml")
    phases = [
        ("PE2", run_pe2), ("PE3", run_pe3), ("PE4", run_pe4),
        ("PE5_PE6", run_pe5_pe6), ("PE7", run_pe7), ("PE8", run_pe8), ("PE9", run_pe9),
    ]
    results = {"run_id": run_id, "status": "COMPLETE", "phases": {}}
    for name, function in phases:
        print(f"START {name}", flush=True)
        results["phases"][name] = function(project_root, run_id, config)
        print(f"DONE {name}", flush=True)
    run_root = project_root / "data/patterns" / run_id
    (run_root / "complete_manifest.json").write_text(__import__("json").dumps(results, indent=2, default=str) + "\n", encoding="utf-8")
    print({"status": results["status"], "run_id": run_id, "run_root": str(run_root)}, flush=True)


if __name__ == "__main__":
    main()
