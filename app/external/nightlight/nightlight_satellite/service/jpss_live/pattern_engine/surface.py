"""PE1: build a clean, sparse intensity surface from preprocessing outputs."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import math
import platform
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from netCDF4 import Dataset
from scipy.spatial import cKDTree
from rasterio.warp import transform


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _json_default(value: Any) -> str:
    return str(value)


def _config_hash(config: dict[str, Any]) -> str:
    encoded = json.dumps(config, sort_keys=True, default=_json_default).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _run_id(config: dict[str, Any]) -> str:
    return f"{_utc_now().strftime('%Y%m%dT%H%M%SZ')}-{_config_hash(config)[:10]}"


def _package_versions() -> dict[str, str]:
    names = ("numpy", "netCDF4", "rasterio", "scipy")
    versions: dict[str, str] = {}
    for name in names:
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = "unavailable"
    return versions


def _data_roots(project_root: Path, config: dict[str, Any]) -> list[Path]:
    roots = [project_root / "data"]
    configured = str(config.get("nas_output_root", "")).strip()
    if configured:
        roots.append(Path(configured).expanduser() / "data")
    unique: list[Path] = []
    for root in roots:
        if root not in unique:
            unique.append(root)
    return unique


def _resolve_inputs(project_root: Path, config: dict[str, Any]) -> tuple[Path, Path, Path]:
    for data_root in _data_roots(project_root, config):
        processed = data_root / "processed"
        table = data_root / "tables/range_composite.parquet"
        table_manifest = data_root / "tables/intensity_table_manifest.json"
        if processed.is_dir() and table.is_file() and table_manifest.is_file():
            files = sorted(processed.glob("*_*.nc"))
            if files:
                return processed, table, table_manifest
    checked = ", ".join(str(root) for root in _data_roots(project_root, config))
    raise FileNotFoundError(f"Completed P5/P6 inputs were not found under: {checked}")


def _read_nc(path: Path) -> dict[str, Any]:
    required = (
        "cell_id", "row", "col", "lon", "lat", "rad_nW", "moon_illum",
        "cloud_clear_frac", "below_noise_floor", "edge_flag",
    )
    with Dataset(str(path), "r") as dataset:
        missing = [name for name in required if name not in dataset.variables]
        if missing:
            raise ValueError(f"{path} is missing required variables: {missing}")
        data = {name: np.asarray(dataset.variables[name][:]) for name in required}
        attrs = {
            "crs": str(getattr(dataset, "crs", "EPSG:4326")),
            "resolution_deg": float(getattr(dataset, "grid_resolution_deg")),
            "origin_lon": float(getattr(dataset, "grid_origin_lon")),
            "origin_lat": float(getattr(dataset, "grid_origin_lat")),
            "night_id": str(getattr(dataset, "night_id", path.stem)),
        }
    return {"path": path, "data": data, "attrs": attrs}


def _normalise_moon_illumination(values: np.ndarray) -> tuple[np.ndarray, str]:
    """Return moon illumination as a fraction even when P5 stored percent."""
    finite = values[np.isfinite(values)]
    if finite.size and float(np.nanmedian(finite)) > 1.0:
        return values.astype(np.float32, copy=False) / 100.0, "percent_to_fraction"
    return values.astype(np.float32, copy=False), "already_fraction"


def _night_summary(record: dict[str, Any]) -> dict[str, Any]:
    data = record["data"]
    radiance = data["rad_nW"].astype(np.float32, copy=False)
    clear = data["cloud_clear_frac"].astype(np.float32, copy=False)
    moon, moon_conversion = _normalise_moon_illumination(data["moon_illum"].astype(np.float32, copy=False))
    valid = np.isfinite(radiance) & (radiance > 0) & np.isfinite(clear) & np.isfinite(moon)
    if not np.any(valid):
        return {
            "night_id": record["attrs"]["night_id"], "path": str(record["path"]),
            "valid_cells": 0, "clear_frac_mean": float("nan"),
            "moon_illum_mean": float("nan"), "moon_illum_conversion": moon_conversion,
        }
    return {
        "night_id": record["attrs"]["night_id"], "path": str(record["path"]),
        "valid_cells": int(np.count_nonzero(valid)),
        "clear_frac_mean": float(np.nanmean(clear[valid])),
        "moon_illum_mean": float(np.nanmean(moon[valid])),
        "moon_illum_conversion": moon_conversion,
    }


def _select_nights(records: list[dict[str, Any]], pattern_config: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    filter_config = pattern_config.get("night_filter", {})
    clear_min = float(filter_config.get("clear_frac_min", 0.7))
    moon_max = float(filter_config.get("moon_illum_max", 0.5))
    min_obs = int(pattern_config.get("min_obs", 3))
    allow_fallback = bool(filter_config.get("allow_moon_fallback", True))
    summaries = [_night_summary(record) for record in records]
    clear_nights = [
        record for record, summary in zip(records, summaries)
        if summary["valid_cells"] > 0 and summary["clear_frac_mean"] >= clear_min
    ]
    preferred = [
        record for record, summary in zip(records, summaries)
        if summary["valid_cells"] > 0
        and summary["clear_frac_mean"] >= clear_min
        and summary["moon_illum_mean"] <= moon_max
    ]
    fallback = False
    selected = preferred
    if len(selected) < min_obs and allow_fallback:
        selected = clear_nights
        fallback = True
    if len(selected) < min_obs:
        raise ValueError(
            f"Only {len(selected)} nights satisfy PE1 filters; at least {min_obs} are required"
        )
    return selected, summaries, fallback


def _bloom_flags(
    lon: np.ndarray,
    lat: np.ndarray,
    log10_rad: np.ndarray,
    radius_m: float,
    bright_log10: float,
    metric_crs: str,
) -> np.ndarray:
    """Mark cells within radius_m of bright cells in a projected CRS."""
    result = np.zeros(lon.shape, dtype=np.uint8)
    bright = np.isfinite(log10_rad) & (log10_rad >= bright_log10)
    if not np.any(bright):
        return result
    bright_x, bright_y = transform("EPSG:4326", metric_crs, lon[bright].tolist(), lat[bright].tolist())
    tree = cKDTree(np.column_stack((bright_x, bright_y)))
    chunk_size = 250_000
    for start in range(0, lon.size, chunk_size):
        end = min(start + chunk_size, lon.size)
        x, y = transform("EPSG:4326", metric_crs, lon[start:end].tolist(), lat[start:end].tolist())
        distances, _ = tree.query(np.column_stack((x, y)), distance_upper_bound=radius_m)
        result[start:end] = np.isfinite(distances).astype(np.uint8)
    return result


def _write_surface(path: Path, arrays: dict[str, np.ndarray], attrs: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with Dataset(str(path), "w", format="NETCDF4") as dataset:
        dataset.createDimension("cell", int(arrays["cell_id"].size))
        for key, value in attrs.items():
            dataset.setncattr(key, value)
        variables = {
            "cell_id": ("i8", arrays["cell_id"]),
            "row": ("i4", arrays["row"]),
            "col": ("i4", arrays["col"]),
            "lon": ("f4", arrays["lon"]),
            "lat": ("f4", arrays["lat"]),
            "rad_nW": ("f4", arrays["rad_nW"]),
            "log10_rad": ("f4", arrays["log10_rad"]),
            "n_valid_nights": ("i2", arrays["n_valid_nights"]),
            "cross_night_mad_log10": ("f4", arrays["cross_night_mad_log10"]),
            "below_noise_floor": ("u1", arrays["below_noise_floor"]),
            "bloom_zone": ("u1", arrays["bloom_zone"]),
            "edge_flag": ("u1", arrays["edge_flag"]),
        }
        for name, (dtype, value) in variables.items():
            variable = dataset.createVariable(name, dtype, ("cell",), zlib=True)
            variable[:] = value
        dataset.sync()


def _read_p6_metadata(table_manifest: Path) -> dict[str, Any]:
    return json.loads(table_manifest.read_text(encoding="utf-8"))


def run_surface(project_root: Path, config: dict[str, Any]) -> dict[str, Any]:
    pattern_config = dict(config.get("pattern", {}))
    processed_root, table_path, table_manifest_path = _resolve_inputs(project_root, config)
    records = [_read_nc(path) for path in sorted(processed_root.glob("*_*.nc"))]
    if not records:
        raise FileNotFoundError(f"No preprocessing NetCDF files found under {processed_root}")
    selected, summaries, moon_fallback = _select_nights(records, pattern_config)

    ids_by_night: list[np.ndarray] = []
    records_by_night: list[dict[str, Any]] = []
    for record in selected:
        data = record["data"]
        radiance = data["rad_nW"].astype(np.float32, copy=False)
        valid = np.isfinite(radiance) & (radiance > 0)
        ids_by_night.append(data["cell_id"][valid].astype(np.int64, copy=False))
        records_by_night.append({
            "record": record,
            "valid": valid,
            "radiance": radiance[valid],
            "below": data["below_noise_floor"][valid].astype(np.uint8, copy=False),
            "edge": data["edge_flag"][valid].astype(np.uint8, copy=False),
        })
    all_ids = np.concatenate(ids_by_night)
    union_ids = np.unique(all_ids)
    del all_ids
    n_cells = union_ids.size
    n_nights = len(records_by_night)
    radiance_matrix = np.full((n_cells, n_nights), np.nan, dtype=np.float32)
    below_matrix = np.zeros((n_cells, n_nights), dtype=np.uint8)
    edge_matrix = np.zeros((n_cells, n_nights), dtype=np.uint8)
    for night_index, item in enumerate(records_by_night):
        indices = np.searchsorted(union_ids, item["record"]["data"]["cell_id"][item["valid"]])
        radiance_matrix[indices, night_index] = item["radiance"]
        below_matrix[indices, night_index] = item["below"]
        edge_matrix[indices, night_index] = item["edge"]

    n_valid_nights = np.sum(np.isfinite(radiance_matrix), axis=1).astype(np.int16)
    median_radiance = np.nanmedian(radiance_matrix, axis=1).astype(np.float32)
    with np.errstate(invalid="ignore", divide="ignore"):
        radiance_matrix[np.isfinite(radiance_matrix)] = np.log10(
            np.maximum(radiance_matrix[np.isfinite(radiance_matrix)], float(pattern_config.get("log_floor", 0.01)))
        )
    median_log = np.nanmedian(radiance_matrix, axis=1).astype(np.float32)
    mad_log = np.nanmedian(np.abs(radiance_matrix - median_log[:, None]), axis=1).astype(np.float32)
    minimum_nights = int(pattern_config.get("min_obs", 3))
    surface_radiance = median_radiance.copy()
    surface_log = median_log.copy()
    insufficient = n_valid_nights < minimum_nights
    surface_radiance[insufficient] = np.nan
    surface_log[insufficient] = np.nan

    attrs = selected[0]["attrs"]
    resolution = float(attrs["resolution_deg"])
    origin_lon = float(attrs["origin_lon"])
    origin_lat = float(attrs["origin_lat"])
    width = max(int(record["data"]["col"].max()) for record in selected) + 1
    rows = (union_ids // width).astype(np.int32)
    cols = (union_ids % width).astype(np.int32)
    lon = (origin_lon + (cols + 0.5) * resolution).astype(np.float32)
    lat = (origin_lat - (rows + 0.5) * resolution).astype(np.float32)

    bloom_config = pattern_config.get("bloom", {})
    bloom_zone = _bloom_flags(
        lon,
        lat,
        surface_log,
        float(bloom_config.get("radius_m", 1500)),
        float(bloom_config.get("bright_log10", 1.5)),
        str(pattern_config.get("metric_crs", "EPSG:32646")),
    )
    run_id = _run_id(config)
    output_root = project_root / "data/patterns" / run_id
    phase_root = output_root / "PE1_surface"
    phase_root.mkdir(parents=True, exist_ok=True)
    output_path = phase_root / "surface.nc"
    _write_surface(
        output_path,
        {
            "cell_id": union_ids,
            "row": rows,
            "col": cols,
            "lon": lon,
            "lat": lat,
            "rad_nW": surface_radiance,
            "log10_rad": surface_log,
            "n_valid_nights": n_valid_nights,
            "cross_night_mad_log10": mad_log,
            "below_noise_floor": np.max(below_matrix, axis=1).astype(np.uint8),
            "bloom_zone": bloom_zone,
            "edge_flag": np.max(edge_matrix, axis=1).astype(np.uint8),
        },
        {
            "title": "PE1 clean NOAA-21 DNB intensity surface",
            "crs": attrs["crs"],
            "grid_resolution_deg": resolution,
            "grid_origin_lon": origin_lon,
            "grid_origin_lat": origin_lat,
            "sparse_representation": "cell dimension; cells with insufficient nights are NaN",
            "radiance_units": "nW/cm^2/sr",
            "log_units": "log10(nW/cm^2/sr)",
            "min_valid_nights": minimum_nights,
            "moon_fallback": int(moon_fallback),
            "metric_crs": str(pattern_config.get("metric_crs", "EPSG:32646")),
        },
    )
    p6_metadata = _read_p6_metadata(table_manifest_path)
    manifest = {
        "status": "COMPLETE",
        "phase": "PE1",
        "run_id": run_id,
        "config_hash": _config_hash(config),
        "created_utc": _utc_now().isoformat(),
        "platform": platform.platform(),
        "package_versions": _package_versions(),
        "inputs": {
            "processed_root": str(processed_root),
            "intensity_table": str(table_path),
            "intensity_table_manifest": str(table_manifest_path),
            "p6_status": p6_metadata.get("status"),
        },
        "parameters": pattern_config,
        "night_filter": {
            "summaries": summaries,
            "selected_nights": [record["attrs"]["night_id"] for record in selected],
            "preferred_nights": [summary["night_id"] for summary in summaries if summary["clear_frac_mean"] >= float(pattern_config.get("night_filter", {}).get("clear_frac_min", 0.7)) and summary["moon_illum_mean"] <= float(pattern_config.get("night_filter", {}).get("moon_illum_max", 0.5))],
            "moon_fallback": moon_fallback,
        },
        "counts": {
            "input_nights": len(records),
            "selected_nights": len(selected),
            "union_cells": int(n_cells),
            "cells_meeting_min_obs": int(np.count_nonzero(~insufficient)),
            "cells_insufficient_nights": int(np.count_nonzero(insufficient)),
            "below_noise_floor_cells": int(np.count_nonzero(np.max(below_matrix, axis=1))),
            "bloom_zone_cells": int(np.count_nonzero(bloom_zone)),
        },
        "outputs": {"surface": str(output_path)},
        "nan_rule": "Unobserved cells are absent from this sparse surface; cells with fewer than min_obs valid nights contain NaN radiance/log values.",
        "warnings": [
            "The source P5 moon illumination values were stored as percent and normalized to fraction before applying the 0.5 filter." if any(summary["moon_illum_conversion"] == "percent_to_fraction" for summary in summaries) else "",
            "The preferred moon filter did not provide min_obs nights; all clear nights were used because moon fallback is enabled." if moon_fallback else "",
        ],
    }
    manifest["warnings"] = [warning for warning in manifest["warnings"] if warning]
    (output_root / "run_manifest.json").write_text(json.dumps(manifest, indent=2, default=_json_default) + "\n", encoding="utf-8")
    report_root = project_root / "data/reports/pattern_engine/PE1_surface"
    report_root.mkdir(parents=True, exist_ok=True)
    report = [
        "# PE1 — Clean intensity surface",
        "",
        f"Status: **COMPLETE**",
        f"Run ID: `{run_id}`",
        f"Created UTC: `{manifest['created_utc']}`",
        "",
        "## Inputs",
        f"- P5 processed grids: `{processed_root}`",
        f"- P6 intensity table: `{table_path}`",
        f"- P6 manifest status: **{p6_metadata.get('status')}**",
        "",
        "## Operations",
        "- Selected clear nights using clear fraction and normalized moon illumination.",
        "- Used the configured moon fallback because the preferred moon filter did not provide enough nights." if moon_fallback else "- Used the preferred clear and low-moon night selection.",
        "- Calculated per-cell median linear radiance across selected nights.",
        "- Calculated log10 radiance, valid-night count, cross-night MAD, noise flags, edge flags, and bloom-zone flags.",
        "- Kept insufficient-night cells as NaN in the sparse output.",
        "",
        "## Counts",
        f"- Input nights: **{len(records)}**",
        f"- Selected nights: **{len(selected)}**",
        f"- Union cells: **{n_cells:,}**",
        f"- Cells meeting minimum valid nights: **{int(np.count_nonzero(~insufficient)):,}**",
        f"- Cells with insufficient nights: **{int(np.count_nonzero(insufficient)):,}**",
        f"- Below-noise-floor flagged cells: **{int(np.count_nonzero(np.max(below_matrix, axis=1))):,}**",
        f"- Bloom-zone cells: **{int(np.count_nonzero(bloom_zone)):,}**",
        "",
        "## Output",
        f"- Surface: `{output_path}`",
        f"- Run manifest: `{output_root / 'run_manifest.json'}`",
        "",
        "## QC and reproducibility",
        f"- Config hash: `{manifest['config_hash']}`",
        f"- Metric CRS: `{pattern_config.get('metric_crs', 'EPSG:32646')}`",
        f"- Package versions: `{json.dumps(manifest['package_versions'], sort_keys=True)}`",
        "- No writes were made under the NAS input root.",
        "- PE2 has not been run; this report intentionally stops after PE1.",
    ]
    (report_root / "stage_completion.md").write_text("\n".join(report) + "\n", encoding="utf-8")
    return manifest
