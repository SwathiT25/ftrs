"""Run Phase 4 pairing and granule quality checks."""

from __future__ import annotations

import json
import os
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .config import load_config
from .inventory import build_nas_manifest
from .pairing import (
    MAX_TIME_MISMATCH_SECONDS,
    PAIRING_FIELDS,
    QUALITY_FIELDS,
    Phase4Error,
    build_pairings,
    compute_quality,
    load_downloaded_granules,
    write_csv,
)
from .storage import output_root


def _report(path: Path, started: str, config: dict, pairings: list[dict], quality: list[dict], status: str, error: str = "") -> None:
    dnb = [row for row in pairings if row.get("dnb_granule_id")]
    satellite_summary: dict[str, dict[str, int]] = defaultdict(lambda: {"dnb": 0, "geo_matched": 0, "cloud_matched": 0, "cloud_unmatched": 0})
    night_summary: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: {"dnb": 0, "geo_matched": 0, "cloud_matched": 0, "cloud_unmatched": 0})
    for row in dnb:
        sat = row["satellite"]
        key = (sat, row["night_id"])
        for target in (satellite_summary[sat], night_summary[key]):
            target["dnb"] += 1
            target["geo_matched"] += row["geo_match_status"] == "matched_exact"
            target["cloud_matched"] += row["cloud_mask_match_status"] == "matched_exact"
            target["cloud_unmatched"] += row["cloud_mask_match_status"] != "matched_exact"
    causes = Counter(row["unmatched_cause"] or "none" for row in pairings)
    lines = [
        "# Phase 4 — Pairing and quality checks",
        "",
        f"Started UTC: {started}",
        f"Completed UTC: {datetime.now(timezone.utc).isoformat()}",
        f"Status: **{status}**",
        "",
        "## Inputs",
        "",
        f"- NAS inventory manifest: `{config.get('nas_output_root')}/manifests/download_manifest.csv`",
        f"- Read-only NAS input root: `{config.get('nas_input_root')}`",
        f"- Satellites: `{', '.join(config.get('satellites', []))}`",
        f"- Nights: `{config.get('dates', {}).get('start')}` through `{config.get('dates', {}).get('end')}`",
        "",
        "## Operations",
        "",
        "- Parsed the JPSS acquisition timestamp from each granule filename (`AYYYYDDD.HHMM`).",
        "- Matched DNB, GEO, and cloud-mask granules by satellite and acquisition timestamp.",
        "- When multiple cloud-mask versions shared a timestamp, selected the highest processing version and recorded the choice.",
        f"- A non-exact candidate within {MAX_TIME_MISMATCH_SECONDS} seconds is recorded as a time mismatch; a more distant candidate is treated as no exact cloud-mask granule.",
        "- Computed quality metrics from the actual NetCDF variables and their fill/valid metadata.",
        f"- Generated data products are written under `nas_output_root`: `{config.get('nas_output_root')}`.",
        "",
        "## Outputs",
        "",
        "- `manifests/pairing_manifest.csv`",
        "- `data/tables/granule_quality.csv`",
        "- `reports/04_pairing_qc/cloud_mask_match_report.md`",
        "- `reports/04_pairing_qc/stage_completion.md`",
        "",
        "## Pairing counts",
        "",
        f"- Pairing rows: **{len(pairings)}**; DNB primary rows: **{len(dnb)}**.",
        f"- Cause counts: `{dict(causes)}`",
        "",
        "| Satellite | DNB granules | GEO exact | Cloud exact | Cloud unmatched | Cloud unmatched fraction |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for sat in sorted(satellite_summary):
        value = satellite_summary[sat]
        fraction = value["cloud_unmatched"] / value["dnb"] if value["dnb"] else 0.0
        lines.append(f"| {sat} | {value['dnb']} | {value['geo_matched']} | {value['cloud_matched']} | {value['cloud_unmatched']} | {fraction:.4f} |")
    lines += [
        "",
        "### Per-night cloud-mask matching",
        "",
        "| Satellite | Night | DNB | GEO exact | Cloud exact | Cloud unmatched | Unmatched fraction |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for (sat, night), value in sorted(night_summary.items()):
        fraction = value["cloud_unmatched"] / value["dnb"] if value["dnb"] else 0.0
        lines.append(f"| {sat} | {night} | {value['dnb']} | {value['geo_matched']} | {value['cloud_matched']} | {value['cloud_unmatched']} | {fraction:.4f} |")
    lines += [
        "",
        "### Per-granule unmatched detail",
        "",
        "The complete per-granule record, including match keys, time differences, candidate counts, and causes, is in `manifests/pairing_manifest.csv`.",
        "",
        "| Satellite | Night | Match key | Cloud status | Cause |",
        "|---|---|---|---|---|",
    ]
    unmatched = [row for row in dnb if row["cloud_mask_match_status"] != "matched_exact"]
    for row in unmatched:
        lines.append(f"| {row['satellite']} | {row['night_id']} | {row['match_key']} | {row['cloud_mask_match_status']} | {row['unmatched_cause']} |")
    if not unmatched:
        lines.append("| — | — | — | none | No unmatched DNB cloud-mask pairs |")
    lines += [
        "",
        "## Quality metrics",
        "",
        f"- Granule quality rows: **{len(quality)}**.",
        "- `valid_fraction` is the fraction of DNB pixels passing radiance valid-range checks and `DNB_quality_flags == 0`.",
        "- `clear_fraction` is the fraction of valid `Integer_Cloud_Mask` pixels equal to the file-defined confident-clear value `3`.",
        "- `edge_fraction` is the fraction of valid DNB pixels on the outermost one-pixel swath border.",
        "- Moon illumination is retained as a percentage flag; it is not used to delete observations in Phase 4.",
        "- For missing cloud masks, cloud-dependent values are blank/NaN and remain unknown, never clear.",
        "",
        "## Warnings and interpretation limits",
        "",
        "- A detected pattern is where light is detected, not proof of settlement.",
        "- Moonlight, cloud, snow, fires, flares, and sensor differences can alter intensity.",
        "- Seven nights do not support trend or growth claims.",
    ]
    if error:
        lines += ["", "## Error", "", error]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_match_report(path: Path, pairings: list[dict], config: dict) -> None:
    dnb = [row for row in pairings if row.get("dnb_granule_id")]
    satellite_summary: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "matched": 0, "unmatched": 0})
    night_summary: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: {"total": 0, "matched": 0, "unmatched": 0})
    for row in dnb:
        sat = row["satellite"]
        key = (sat, row["night_id"])
        for target in (satellite_summary[sat], night_summary[key]):
            target["total"] += 1
            target["matched"] += row["cloud_mask_match_status"] == "matched_exact"
            target["unmatched"] += row["cloud_mask_match_status"] != "matched_exact"
    lines = [
        "# Cloud-mask match report",
        "",
        "Cloud-mask matching is evaluated against DNB radiance granules. Unmatched cloud-dependent cells are unknown, never clear.",
        "",
        "## Per-satellite",
        "",
        "| Satellite | DNB granules | Cloud-mask matched | Unmatched | Unmatched fraction |",
        "|---|---:|---:|---:|---:|",
    ]
    for sat, value in sorted(satellite_summary.items()):
        lines.append(f"| {sat} | {value['total']} | {value['matched']} | {value['unmatched']} | {value['unmatched'] / value['total']:.4f} |")
    lines += ["", "## Per-night", "", "| Satellite | Night | DNB granules | Matched | Unmatched | Unmatched fraction |", "|---|---|---:|---:|---:|---:|"]
    for (sat, night), value in sorted(night_summary.items()):
        lines.append(f"| {sat} | {night} | {value['total']} | {value['matched']} | {value['unmatched']} | {value['unmatched'] / value['total']:.4f} |")
    lines += ["", "## Causes", "", "| Cause | Count |", "|---|---:|"]
    for cause, count in sorted(Counter(row["unmatched_cause"] or "none" for row in pairings).items()):
        lines.append(f"| {cause} | {count} |")
    lines += [
        "",
        "## Per-granule detail",
        "",
        "See `manifests/pairing_manifest.csv` for every granule, exact match key, selected cloud-mask version, time difference, and unmatched cause.",
        "",
        "## Cause definitions",
        "",
        "- **no cloud-mask granule**: no cloud-mask file was found for the DNB acquisition timestamp.",
        "- **time mismatch**: a cloud-mask candidate exists but its acquisition timestamp is not exact.",
        "- **cloud-mask hole (missing input radiance)**: a cloud-mask granule exists without a DNB granule at its timestamp.",
        "- **collection or version mismatch**: reserved for a candidate that cannot be selected because its collection/version is incompatible.",
        "- **off-swath**: reserved for a candidate whose spatial footprint does not overlap the radiance granule.",
        "",
        "The current run records all unmatched causes explicitly; zero-count categories are not hidden from the pairing logic.",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    root = Path(os.environ.get("JPSS_PROJECT_ROOT", Path.cwd()))
    config_path = root / "service/config/config.yaml"
    config = load_config(config_path)
    report_dir = root / "data/reports/04_pairing_qc"
    report_dir.mkdir(parents=True, exist_ok=True)
    started = datetime.now(timezone.utc).isoformat()
    try:
        data_root = output_root(config)
        inventory = build_nas_manifest(config, data_root / "manifests/download_manifest.csv")
        granules = load_downloaded_granules(data_root / "manifests/download_manifest.csv", config)
        pairings = build_pairings(granules)
        quality = compute_quality(pairings)
        write_csv(data_root / "manifests/pairing_manifest.csv", pairings, PAIRING_FIELDS)
        write_csv(data_root / "data/tables/granule_quality.csv", quality, QUALITY_FIELDS)
        _write_match_report(report_dir / "cloud_mask_match_report.md", pairings, config)
        _report(report_dir / "stage_completion.md", started, config, pairings, quality, "COMPLETE")
        print(json.dumps({"status": "COMPLETE", "inventory": inventory, "granules": len(granules), "pairing_rows": len(pairings), "quality_rows": len(quality)}, indent=2))
    except (Phase4Error, OSError, ValueError) as exc:
        _report(report_dir / "stage_completion.md", started, config, [], [], "INCOMPLETE", str(exc))
        print(json.dumps({"status": "INCOMPLETE", "reason": str(exc)}, indent=2))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
