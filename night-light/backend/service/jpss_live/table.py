"""Phase 6 full, unthresholded intensity table generation."""

from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
from netCDF4 import Dataset

from .storage import output_root as nas_output_root


class TableError(RuntimeError):
    pass


FIELDS = [
    "night_id", "satellite", "cell_id", "lon", "lat", "rad_nW", "log10_rad", "n_obs", "n_sources",
    "moon_illum", "lunar_zenith", "solar_zenith", "view_zenith", "cloud_clear_frac", "below_noise_floor", "edge_flag", "quality_flag",
]


def _analysis_satellites(config: dict[str, Any]) -> list[str]:
    return [str(value) for value in (config.get("analysis_satellites") or config.get("satellites") or [])]


def _read_grid(path: Path, min_obs: int, log_floor: float) -> tuple[str, str, dict[str, np.ndarray], int]:
    with Dataset(str(path), "r") as dataset:
        night = str(getattr(dataset, "night_id"))
        satellite = str(getattr(dataset, "satellite"))
        data = {name: np.asarray(dataset.variables[name][:]) for name in (
            "cell_id", "lon", "lat", "rad_nW", "n_obs", "n_sources", "moon_illum", "lunar_zenith", "solar_zenith", "view_zenith", "cloud_clear_frac", "below_noise_floor", "edge_flag", "quality_flag"
        )}
    # Keep one-observation cells: at the native grid, most valid radiance
    # pixels are seen once per night. The preprocessing quality flag already
    # records the DNB/noise-floor decision, so discarding cells solely because
    # they have fewer than three observations removes real swath coverage.
    valid = np.isfinite(data["rad_nW"]) & (data["n_obs"] >= min_obs) & (data["quality_flag"] == 1)
    count_before = int(valid.size)
    for key in data:
        data[key] = data[key][valid]
    data["log10_rad"] = np.log10(np.maximum(data["rad_nW"].astype(np.float64), log_floor)).astype(np.float32)
    return night, satellite, data, count_before


def _frame(night: str, satellite: str, data: dict[str, np.ndarray]) -> pl.DataFrame:
    numeric = {name: data[name] for name in FIELDS if name not in {"night_id", "satellite", "log10_rad"}}
    numeric["log10_rad"] = data["log10_rad"]
    return pl.DataFrame(numeric).with_columns(
        pl.lit(night).alias("night_id"),
        pl.lit(satellite).alias("satellite"),
    ).select(FIELDS)


def run_table(root: Path, config: dict[str, Any], progress=None) -> dict[str, Any]:
    data_root = nas_output_root(config)
    processed = data_root / "data/processed"
    table_root = data_root / "data/tables"
    partition_root = table_root / "intensity"
    partition_root.mkdir(parents=True, exist_ok=True)
    min_obs = int(config.get("min_obs", 3))
    log_floor = float(config.get("log_floor", 0.01))
    satellites = set(_analysis_satellites(config))
    grids = sorted(processed.glob("*.nc"))
    grids = [path for path in grids if any(path.name.startswith(f"{satellite}_") for satellite in satellites)]
    if not grids:
        raise TableError("No Phase 5 processed grids found")
    summaries: list[dict[str, Any]] = []
    partitions: list[str] = []
    for index, grid_path in enumerate(grids, start=1):
        night, satellite, data, count_before = _read_grid(grid_path, min_obs, log_floor)
        frame = _frame(night, satellite, data)
        partition = partition_root / f"night_id={night}" / f"satellite={satellite}"
        partition.mkdir(parents=True, exist_ok=True)
        parquet_path = partition / "part-000.parquet"
        frame.write_parquet(parquet_path, compression="zstd")
        partitions.append(str(parquet_path))
        rad = data["rad_nW"].astype(np.float64)
        clear = data["cloud_clear_frac"].astype(np.float64)
        summaries.append({
            "night_id": night,
            "satellite": satellite,
            "cells_before_min_obs": count_before,
            "valid_cells": int(rad.size),
            "mean_rad_nW": float(np.mean(rad)) if rad.size else float("nan"),
            "median_rad_nW": float(np.median(rad)) if rad.size else float("nan"),
            "p90_rad_nW": float(np.percentile(rad, 90)) if rad.size else float("nan"),
            "max_rad_nW": float(np.max(rad)) if rad.size else float("nan"),
            "sum_of_lights_nW": float(np.sum(rad)) if rad.size else 0.0,
            "clear_coverage_percent": float(np.nanmean(clear) * 100.0) if clear.size else float("nan"),
        })
        if progress:
            progress(f"{index}/{len(grids)} {night}: {rad.size} table rows")

    summary_path = table_root / "night_summary.csv"
    with summary_path.open("w", newline="", encoding="utf-8") as handle:
        fields = list(summaries[0])
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(summaries)

    scan = pl.scan_parquet([str(path) for path in partitions])
    # Keep sensors separate in the range view.  NOAA-20/NOAA-21 are not
    # combined here; the calibrated merge belongs to the trend pipeline.
    composite = (
        scan.group_by(["satellite", "cell_id"])
        .agg([
            pl.col("lon").first(),
            pl.col("lat").first(),
            pl.col("rad_nW").median(),
            pl.col("log10_rad").median(),
            pl.col("night_id").n_unique().alias("n_valid_nights"),
            pl.col("n_obs").sum(),
            pl.col("n_sources").sum(),
            pl.col("moon_illum").mean(),
            pl.col("lunar_zenith").mean(),
            pl.col("solar_zenith").mean(),
            pl.col("view_zenith").mean(),
            pl.col("cloud_clear_frac").mean(),
            pl.col("below_noise_floor").max(),
            pl.col("edge_flag").max(),
            pl.col("quality_flag").min(),
        ])
        .with_columns(pl.lit("range").alias("night_id"))
        .select(["night_id", "satellite", "cell_id", "lon", "lat", "rad_nW", "log10_rad", "n_obs", "n_sources", "moon_illum", "lunar_zenith", "solar_zenith", "view_zenith", "cloud_clear_frac", "below_noise_floor", "edge_flag", "quality_flag", "n_valid_nights"])
        .collect(streaming=True)
    )
    composite_path = table_root / "range_composite.parquet"
    composite.write_parquet(composite_path, compression="zstd")
    index = {
        "status": "COMPLETE",
        "satellites": sorted(satellites),
        "min_obs": min_obs,
        "log_floor": log_floor,
        "thresholds_applied": False,
        "partitions": partitions,
        "summary": str(summary_path),
        "range_composite": str(composite_path),
        "created_utc": datetime.now(timezone.utc).isoformat(),
    }
    (table_root / "intensity_table_manifest.json").write_text(json.dumps(index, indent=2) + "\n", encoding="utf-8")
    return {"index": index, "summaries": summaries, "range_rows": composite.height}
