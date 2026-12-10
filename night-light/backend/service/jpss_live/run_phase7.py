"""Run Phase 7 thresholded patterns."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from .config import load_config
from .patterns import PatternError, run_patterns
from .storage import output_root


def main() -> None:
    root = Path(os.environ.get("JPSS_PROJECT_ROOT", Path.cwd()))
    config = load_config(root / "service/config/config.yaml")
    report_dir = root / "data/reports/07_patterns"
    report_dir.mkdir(parents=True, exist_ok=True)
    started = datetime.now(timezone.utc).isoformat()
    try:
        manifest = run_patterns(root, config)
        lines = [
            "# Phase 7 — Pattern finding", "", f"Started UTC: {started}", f"Completed UTC: {datetime.now(timezone.utc).isoformat()}", "Status: **COMPLETE**", "",
            f"- Analysis satellites: `{manifest['satellites']}`.",
            f"- Thresholds applied: `{manifest['thresholds_log10']}`.",
            f"- Patch count: **{manifest['patch_count']}**.",
            f"- Valid composite cells: **{manifest['valid_cells']}**.",
            "- An empty threshold list produces no patches while retaining the full intensity table.",
            "- Hotspots use a documented 3×3 neighbourhood z-score fallback because PySAL/esda are unavailable in this environment.",
            "- GeoPackage patch geometries are bounding-box footprints; patch metrics are calculated from the exact labelled cells.",
            "",
            f"Outputs on NAS `{output_root(config)}`: `data/patterns/patches.gpkg`, `metrics_by_threshold.csv`, `hotspots.tif`, `radial_profiles.csv`, and `pattern_manifest.json`.",
            "",
            "Interpretation limits: a pattern is detected light, not proof of settlement; seven nights do not support trends; thresholds remain exploratory.",
        ]
        (report_dir / "stage_completion.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(json.dumps(manifest, indent=2))
    except (PatternError, OSError, ValueError) as exc:
        (report_dir / "stage_completion.md").write_text(f"# Phase 7 — Pattern finding\n\nStarted UTC: {started}\nStatus: **INCOMPLETE**\n\n{exc}\n", encoding="utf-8")
        print(json.dumps({"status": "INCOMPLETE", "reason": str(exc)}, indent=2))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
