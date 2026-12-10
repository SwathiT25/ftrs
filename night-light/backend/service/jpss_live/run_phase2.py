"""Run Phase 2 catalogue verification and dry-run planning."""

from __future__ import annotations

import json
import os
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .catalog import write_products_verified
from .cmr import CMRSearchError, discover_products_cmr
from .config import load_config
from .planner import plan_download_cmr


def _write_report(
    path: Path,
    started_at: str,
    config: dict,
    *,
    products: dict | None = None,
    plan: dict | None = None,
    status: str,
    error: str = "",
) -> None:
    bbox = config.get("region_bbox")
    lines = [
        "# Phase 2 — Catalogue check and dry-run plan",
        "",
        f"Started UTC: {started_at}",
        f"Completed UTC: {datetime.now(timezone.utc).isoformat()}",
        "",
        f"Status: **{status}**",
        "",
        "## Inputs and parameters",
        "",
        f"- Configuration: `{Path(config.get('_config_path', 'service/config/config.yaml'))}`",
        f"- Satellites: `{', '.join(config.get('satellites', []))}`",
        f"- Dates: `{config.get('dates', {}).get('start')}` through `{config.get('dates', {}).get('end')}`",
        f"- Night window: `{config.get('night_window_local', {}).get('start')}`–`{config.get('night_window_local', {}).get('end')}`",
        f"- Time mode: `{config.get('time_mode')}`",
        f"- Region bbox `[west, south, east, north]`: `{bbox}`",
        "",
        "## Operations",
        "",
        "- Queried NASA CMR collections for provider `LAADS` and selected the standard collection when available.",
        "- Queried DNB, geolocation, and cloud-mask granules for the configured bbox and date window.",
        "- Assigned granules to night IDs using each CMR granule’s centre longitude and the local-solar midnight window.",
        "- Deduplicated data links by filename before creating the dry-run plan.",
        "- The Window 1 token field is memory-only; no token is needed for CMR planning and no download was started.",
        "",
        "## Outputs",
        "",
        "- `manifests/products_verified.json`",
        "- `manifests/plan.json`",
        "- `reports/02_catalogue_plan/stage_completion.md`",
        "- Window 1 UI: token save, catalogue/plan controls, plan result table, and download controls are wired in `ui/`.",
    ]
    if products is not None:
        lines += ["", "## Catalogue verification", ""]
        for satellite in config.get("satellites", []):
            info = products.get("satellites", {}).get(satellite, {})
            lines.append(f"- **{satellite}**: `{info.get('status', 'UNKNOWN')}`")
            for role, entries in info.get("products", {}).items():
                descriptions = [
                    f"{entry.get('short_name')} v{entry.get('version')} ({entry.get('variant')})"
                    for entry in entries
                ]
                lines.append(f"  - {role}: {', '.join(descriptions) if descriptions else 'none found'}")
    if plan is not None:
        rows = plan.get("rows", [])
        satellite_counts = Counter(row.get("satellite") for row in rows)
        role_counts = Counter(row.get("role") for row in rows)
        represented_nights = sorted({row.get("night_id") for row in rows if row.get("night_id")})
        configured_nights = config.get("dates", {})
        try:
            first_night = date.fromisoformat(str(configured_nights["start"]))
            last_night = date.fromisoformat(str(configured_nights["end"]))
            expected_nights = [
                (first_night + timedelta(days=offset)).isoformat()
                for offset in range((last_night - first_night).days + 1)
            ]
        except (KeyError, TypeError, ValueError):
            expected_nights = []
        lines += [
            "",
            "## Plan counts and QC",
            "",
            f"- Planned files: **{plan.get('planned_files', len(rows))}**",
            f"- By satellite: `{dict(satellite_counts)}`",
            f"- By role: `{dict(role_counts)}`",
            f"- Represented night IDs: `{represented_nights}`",
            f"- Estimated download size: **{sum(float(row.get('granule_size_mb') or 0) for row in rows):.2f} MB**",
            f"- Files already present in the configured project destination: **{sum(bool(row.get('already_present')) for row in rows)}**",
            f"- Free disk at planning time: **{int(plan.get('free_disk_bytes', 0))} bytes**",
            f"- All configured nights represented: **{bool(expected_nights) and all(night in represented_nights for night in expected_nights)}**",
        ]
    if error:
        lines += ["", "## Error", "", error]
    lines += [
        "",
        "## Warnings and deviations",
        "",
        "- `aoi_polygon_path` is empty, so the explicit configured bbox is used.",
        "- This runtime uses the reachable NASA CMR provider path for catalogue and granule discovery; the classic LAADS API-V2 `content/details` path is not used by this Phase 2 runner.",
        "- Product availability and granule counts are date- and catalogue-query-dependent; rerunning Phase 2 may refresh the plan.",
        "",
        "## Interpretation limits",
        "",
        "- A detected pattern is where light is detected, not proof of settlement.",
        "- Moonlight, cloud, snow, fires, flares, and sensor differences can alter intensity.",
        "- Seven nights do not support trend or growth claims.",
        "- Thresholds are exploratory; the final threshold is a later decision.",
        "",
        "## Reproducibility",
        "",
        "- Runner: `python -m jpss_live.run_phase2` with `PYTHONPATH=service`.",
        "- No credentials are written by this phase.",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    root = Path(os.environ.get("JPSS_PROJECT_ROOT", Path.cwd()))
    config_path = root / "service/config/config.yaml"
    config = load_config(config_path)
    config["_config_path"] = config_path
    report_dir = root / "data/reports/02_catalogue_plan"
    report_dir.mkdir(parents=True, exist_ok=True)
    started_at = datetime.now(timezone.utc).isoformat()
    try:
        products = discover_products_cmr(config["satellites"])
        write_products_verified(root / "data/manifests/products_verified.json", products)
        plan = plan_download_cmr(config, products)
        (root / "data/manifests/plan.json").write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
        _write_report(report_dir / "stage_completion.md", started_at, config, products=products, plan=plan, status="COMPLETE")
        print(json.dumps({"status": "COMPLETE", "planned_files": plan["planned_files"]}, indent=2))
    except CMRSearchError as exc:
        _write_report(report_dir / "stage_completion.md", started_at, config, status="INCOMPLETE — NASA CMR error", error=str(exc))
        print(json.dumps({"status": "INCOMPLETE", "reason": str(exc)}, indent=2))


if __name__ == "__main__":
    main()
