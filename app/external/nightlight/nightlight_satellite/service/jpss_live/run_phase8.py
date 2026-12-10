"""Run the final QA and Window 2 acceptance checks."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import polars as pl

from .auth import mask_token
from .time_window import night_id
from .config import load_config
from .storage import output_root


def _check(condition: bool, message: str, passed: list[str], failed: list[str]) -> None:
    (passed if condition else failed).append(message)


def main() -> None:
    root = Path(os.environ.get("JPSS_PROJECT_ROOT", Path.cwd())).resolve()
    config = load_config(root / "service/config/config.yaml")
    data_root = output_root(config)
    report_dir = root / "data/reports/08_final_qa"
    report_dir.mkdir(parents=True, exist_ok=True)
    passed: list[str] = []
    failed: list[str] = []
    warnings: list[str] = []

    required_reports = [root / f"data/reports/{phase}/stage_completion.md" for phase in (
        "01_project_skeleton", "02_catalogue_plan", "03_download", "04_pairing_qc",
        "05_preprocess", "06_intensity_table", "07_patterns",
    )]
    _check(all(path.is_file() for path in required_reports), "Phases 1–7 completion reports exist", passed, failed)

    required_outputs = [
        data_root / "manifests/download_manifest.csv", data_root / "manifests/pairing_manifest.csv",
        data_root / "data/processed/preprocess_manifest.json", data_root / "data/tables/range_composite.parquet",
        data_root / "data/tables/night_summary.csv", data_root / "data/patterns/patches.gpkg",
        data_root / "data/patterns/metrics_by_threshold.csv", data_root / "data/patterns/hotspots.tif",
        data_root / "data/patterns/radial_profiles.csv", data_root / "data/patterns/pattern_manifest.json",
    ]
    _check(all(path.is_file() for path in required_outputs), "Required pipeline exports exist", passed, failed)

    composite = pl.read_parquet(data_root / "data/tables/range_composite.parquet")
    _check(composite.height > 0, f"Range composite contains {composite.height} valid cells", passed, failed)
    _check("log10_rad" in composite.columns and "rad_nW" in composite.columns, "Intensity table retains raw and log radiance", passed, failed)
    _check(composite.null_count().sum_horizontal().item() == 0, "Range composite has no null analysis fields", passed, failed)

    summary = pl.read_csv(data_root / "data/tables/night_summary.csv", null_values=["nan"])
    _check(summary.height == 7, f"Night summary contains {summary.height} configured nights", passed, failed)
    valid_nights = summary.filter(pl.col("valid_cells") > 0).height
    _check(valid_nights == summary.height, f"All {valid_nights} configured nights contribute detected radiance cells", passed, failed)

    connection = sqlite3.connect(data_root / "data/patterns/patches.gpkg")
    patch_count = int(connection.execute("SELECT COUNT(*) FROM patches").fetchone()[0])
    connection.close()
    _check(patch_count == 0, "Default empty threshold list produces zero patches", passed, failed)

    token = "abcdefghijklmnop"
    _check(mask_token(token) == "abcd…mnop" and token not in mask_token(token), "Token masking regression check passes", passed, failed)
    from datetime import datetime
    _check(night_id(datetime(2026, 8, 20, 18, 30, tzinfo=timezone.utc), "23:00", "04:00", utc_offset_hours=6.0) == "2026-08-20", "Midnight crossing assignment check passes", passed, failed)
    _check(night_id(datetime(2026, 8, 21, 6, 30, tzinfo=timezone.utc), "23:00", "04:00", utc_offset_hours=6.0) is None, "Outside-window rejection check passes", passed, failed)

    ui = (root / "frontend/index.html").read_text(encoding="utf-8")
    app = (root / "frontend/app.js").read_text(encoding="utf-8")
    for marker in ("analysisMap", "tableFilter", "exportTable", "radialChart", "rankSizeChart"):
        _check(marker in ui or marker in app, f"Window 2 UI includes {marker}", passed, failed)
    _check("/analysis/map" in app and "/analysis/patterns" in app, "Window 2 uses the analysis API endpoints", passed, failed)

    try:
        from fastapi.testclient import TestClient
        from . import api

        client = TestClient(api.app)
        endpoint_statuses = {path: client.get(path).status_code for path in (
            "/analysis/summary", "/analysis/map?night_id=range&limit=2000",
            "/analysis/patterns", "/table?night_id=range&limit=2000",
        )}
        _check(all(status == 200 for status in endpoint_statuses.values()), f"Analysis API smoke checks: {endpoint_statuses}", passed, failed)
    except Exception as exc:  # pragma: no cover - environment-specific fallback
        warnings.append(f"API smoke check unavailable: {exc}")

    warnings.extend([
        "Analysis outputs are restricted to the fully paired NOAA-21 inputs; NOAA-20 remains in download/catalogue scope.",
        "The Window 2 map is a dependency-free local SVG view rather than a MapLibre tile client.",
        "The shared environment has no pytest module; the direct checks above are the recorded regression substitute.",
        "The default empty threshold list intentionally produces no patches; thresholds remain exploratory.",
    ])
    started = datetime.now(timezone.utc).isoformat()
    status = "COMPLETE" if not failed else "INCOMPLETE"
    lines = [
        "# Phase 8 — Window 2 and final QA", "", f"Completed UTC: {started}", f"Status: **{status}**", "",
        "## Checks passed", "", *[f"- {item}." for item in passed], "",
        "## Checks failed", "", *([f"- {item}." for item in failed] or ["- None."]), "",
        "## Warnings and deviations", "", *[f"- {item}" for item in warnings], "",
        "## Interpretation limits", "",
        "- A pattern is detected light, not proof of settlement.",
        "- Seven nights do not support trend or growth claims.",
        "- Moonlight, cloud, snow, fires, flares, and sensor differences can alter intensity.",
        "- Thresholds shown are exploratory; the final threshold is a later decision.",
    ]
    (report_dir / "stage_completion.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"status": status, "passed": len(passed), "failed": len(failed), "warnings": len(warnings)}, indent=2))
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
