"""Run Phase 5 preprocessing for the configured analysis satellites."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from .config import load_config
from .preprocess import PreprocessError, run_preprocess
from .storage import output_root


def main() -> None:
    root = Path(os.environ.get("JPSS_PROJECT_ROOT", Path.cwd()))
    config = load_config(root / "service/config/config.yaml")
    report_dir = root / "data/reports/05_preprocess"
    report_dir.mkdir(parents=True, exist_ok=True)
    started = datetime.now(timezone.utc).isoformat()
    try:
        manifest = run_preprocess(root, config, progress=print)
        lines = [
            "# Phase 5 — Preprocessing to sparse night grids", "", f"Started UTC: {started}", f"Completed UTC: {datetime.now(timezone.utc).isoformat()}", "Status: **COMPLETE**", "",
            f"- Analysis satellites: `{config.get('analysis_satellites', config.get('satellites'))}`",
            f"- Night outputs: **{len(manifest['nights'])}**",
            f"- Input pairs inspected: **{manifest['input_pairs']}**; pairs contributing valid bbox pixels: **{manifest['pairs_with_valid_pixels']}**.",
            "- Radiance units were read from the DNB variable and converted from W/cm²/sr to nW/cm²/sr.",
            "- Fill values, DNB quality flags, solar/view-angle thresholds, bbox, and configured clear-cloud confidence were applied.",
            "- Unpacked moon illumination percentages are converted to fractions before the configured bright-moon rule; normalized values remain in the grids for QA.",
            "- Unlit and unobserved cells are absent from the sparse representation and are treated as NaN/unknown downstream.",
            "- The applied noise floor is the configured fixed cutoff; background median/MAD estimates are descriptive and are not subtracted.",
            "- Cloud masks are matched by geolocation with a distance cap. Unmatched cloud pixels and incompatible DNB/GEO scan shapes are rejected.",
            "- Source-pixel rejection masks preserve separate cloud, moon, QA, unknown metadata, geometry and noise-floor flags.",
            "",
            f"Outputs on NAS `{output_root(config)}`: `data/processed/*.nc`, `data/processed/file_inventory.json`, and `data/processed/preprocess_manifest.json`.",
            "",
            "Interpretation limits: patterns are detected light, not proof of settlement; seven nights do not support trends; thresholds remain exploratory.",
        ]
        (report_dir / "stage_completion.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(json.dumps({"status": "COMPLETE", "nights": len(manifest["nights"])}, indent=2))
    except (PreprocessError, OSError, ValueError) as exc:
        (report_dir / "stage_completion.md").write_text(
            f"# Phase 5 — Preprocessing to sparse night grids\n\nStarted UTC: {started}\nStatus: **INCOMPLETE**\n\n{exc}\n",
            encoding="utf-8",
        )
        print(json.dumps({"status": "INCOMPLETE", "reason": str(exc)}, indent=2))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
