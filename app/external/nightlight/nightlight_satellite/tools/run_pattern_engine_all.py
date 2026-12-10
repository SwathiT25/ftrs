"""Run PE1-PE9 continuously from completed preprocessing outputs."""

from __future__ import annotations

import json
import os
from pathlib import Path

from jpss_live.config import load_config
from jpss_live.pattern_engine import run_surface
from jpss_live.pattern_engine.engine import (
    run_pe2,
    run_pe3,
    run_pe4,
    run_pe5_pe6,
    run_pe7,
    run_pe8,
    run_pe9,
)


def main() -> None:
    project_root = Path(os.environ.get("JPSS_PROJECT_ROOT", Path.cwd()))
    config = load_config(project_root / "service/config/config.yaml")
    requested = os.environ.get("PATTERN_RUN_ID", "").strip()
    if requested:
        run_id = requested
    else:
        surface_manifest = run_surface(project_root, config)
        run_id = surface_manifest["run_id"]
    phases = [
        ("PE2", lambda: run_pe2(project_root, run_id, config)),
        ("PE3", lambda: run_pe3(project_root, run_id, config)),
        ("PE4", lambda: run_pe4(project_root, run_id, config)),
        ("PE5_PE6", lambda: run_pe5_pe6(project_root, run_id, config)),
        ("PE7", lambda: run_pe7(project_root, run_id, config)),
        ("PE8", lambda: run_pe8(project_root, run_id, config)),
        ("PE9", lambda: run_pe9(project_root, run_id, config)),
    ]
    results = {"run_id": run_id, "status": "COMPLETE", "phases": {}}
    for name, function in phases:
        phase_dirs = {
            "PE2": "PE2_centres",
            "PE3": "PE3_footprints",
            "PE4": "PE4_validation",
            "PE5_PE6": "PE5_PE6_metrics",
            "PE7": "PE7_spatial_stats",
            "PE8": "PE8_confidence",
            "PE9": "PE9_ui",
        }
        phase_manifest_path = project_root / "data/patterns" / run_id / phase_dirs[name] / "phase_manifest.json"
        if phase_manifest_path.is_file():
            print(f"SKIP {name} (already complete)", flush=True)
            results["phases"][name] = json.loads(phase_manifest_path.read_text(encoding="utf-8"))
            continue
        print(f"START {name}", flush=True)
        results["phases"][name] = function()
        print(f"DONE {name}", flush=True)
    run_root = project_root / "data/patterns" / run_id
    (run_root / "complete_manifest.json").write_text(json.dumps(results, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps({"status": results["status"], "run_id": run_id, "run_root": str(run_root)}, indent=2), flush=True)


if __name__ == "__main__":
    main()
