"""Run Phase 6 intensity tables and range composite."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

from .config import load_config
from .table import TableError, run_table
from .storage import output_root


def main() -> None:
    root = Path(os.environ.get("JPSS_PROJECT_ROOT", Path.cwd()))
    config = load_config(root / "service/config/config.yaml")
    report_dir = root / "data/reports/06_intensity_table"
    report_dir.mkdir(parents=True, exist_ok=True)
    started = datetime.now(timezone.utc).isoformat()
    try:
        result = run_table(root, config, progress=print)
        lines = [
            "# Phase 6 — Full unthresholded intensity table", "", f"Started UTC: {started}", f"Completed UTC: {datetime.now(timezone.utc).isoformat()}", "Status: **COMPLETE**", "",
            "- Separate NOAA-20 and NOAA-21 analysis tables were generated from the Phase 5 sparse grids; no uncalibrated sensor merge is performed here.",
            "- One-observation cells are retained; the Phase 5 DNB/noise quality flag removes invalid and below-noise cells.",
            f"- Night partitions: **{len(result['summaries'])}**; range-composite rows: **{result['range_rows']}**.",
            "- `log10_rad` uses the configured floor; the raw `rad_nW` field is retained.",
            f"- The table is partitioned by `night_id` under NAS `{output_root(config)}/data/tables/intensity/`.",
            "",
            "Outputs: `data/tables/intensity/`, `data/tables/night_summary.csv`, `data/tables/range_composite.parquet`, and `data/tables/intensity_table_manifest.json` on the NAS output root.",
            "",
            "Thresholds are intentionally absent from the stored table; they belong only to Phase 7 pattern filtering.",
            "",
            "Interpretation limits: seven nights do not support trend or growth claims; thresholds remain exploratory.",
        ]
        (report_dir / "stage_completion.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        print({"status": "COMPLETE", "range_rows": result["range_rows"]})
    except (TableError, OSError, ValueError) as exc:
        (report_dir / "stage_completion.md").write_text(f"# Phase 6 — Full unthresholded intensity table\n\nStarted UTC: {started}\nStatus: **INCOMPLETE**\n\n{exc}\n", encoding="utf-8")
        print({"status": "INCOMPLETE", "reason": str(exc)})
        raise SystemExit(1)


if __name__ == "__main__":
    main()
