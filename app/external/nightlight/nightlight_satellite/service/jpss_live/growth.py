"""Dual-satellite monthly composites and cached growth-trend products.

The module consumes the separate NOAA-20/NOAA-21 sparse night grids produced
by :mod:`jpss_live.preprocess`.  It never downloads input data and never
deletes raw granules.  The two sensors are calibrated in their overlap before
the merged monthly/yearly series is built.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import numpy as np
from netCDF4 import Dataset

from .config import satellite_names
from .storage import output_root


class GrowthError(RuntimeError):
    """Raised when the local growth inputs are incomplete or invalid."""


def _cfg(config: dict[str, Any], name: str, default: Any) -> Any:
    value = config.get("growth", {}) or {}
    return value.get(name, default) if isinstance(value, dict) else default


def _class_cfg(config: dict[str, Any]) -> dict[str, float | int | bool]:
    value = config.get("intensity_classes", {}) or {}
    return {
        "noise_min_nW": float(value.get("noise_min_nW", config.get("noise_min_nW", 0.5))),
        "low_max_nW": float(value.get("low_max_nW", 5.0)),
        "average_max_nW": float(value.get("average_max_nW", 30.0)),
        "very_high_min_nW": float(value.get("very_high_min_nW", 100.0)),
        "min_nights": int(value.get("min_nights", 3)),
        "percentile_mode": bool(value.get("percentile_mode", False)),
    }


def _processed_root(config: dict[str, Any]) -> Path:
    return output_root(config) / "data/processed"


def _growth_root(config: dict[str, Any]) -> Path:
    return output_root(config) / "data/growth"


def _grid_shape(config: dict[str, Any]) -> tuple[int, int, float, float, float]:
    bbox = [float(value) for value in config["region_bbox"]]
    grid = config["grid"]
    resolution = float(grid["res_deg"])
    origin_lon = float(grid.get("origin_lon", bbox[0]))
    origin_lat = float(grid.get("origin_lat", bbox[3]))
    width = int(math.ceil((bbox[2] - origin_lon) / resolution))
    height = int(math.ceil((origin_lat - bbox[1]) / resolution))
    if width <= 0 or height <= 0:
        raise GrowthError("Configured grid has no cells")
    return height, width, resolution, origin_lon, origin_lat


def _read_grid(path: Path) -> tuple[str, str, dict[str, np.ndarray]]:
    with Dataset(str(path), "r") as dataset:
        night = str(getattr(dataset, "night_id", ""))
        satellite = str(getattr(dataset, "satellite", ""))
        names = ["cell_id", "rad_nW", "n_obs"]
        data = {name: np.asarray(dataset.variables[name][:]) for name in names}
        for name in ("land_water_mask", "quality_flag"):
            if name in dataset.variables:
                data[name] = np.asarray(dataset.variables[name][:])
    valid = np.isfinite(data["rad_nW"]) & (data["rad_nW"] >= 0.5)
    if "quality_flag" in data:
        valid &= data["quality_flag"] > 0
    for name in data:
        data[name] = data[name][valid]
    return night, satellite, data


def _grid_paths(config: dict[str, Any]) -> list[Path]:
    configured = [str(value) for value in config["analysis_satellites"]] if config.get("analysis_satellites") else satellite_names(config)
    paths: list[Path] = []
    root = _processed_root(config)
    for satellite in configured:
        paths.extend(sorted(root.glob(f"{satellite}_*.nc")))
    return [path for path in paths if path.is_file()]


def _month(night: str) -> str:
    try:
        return datetime.fromisoformat(night).strftime("%Y-%m")
    except ValueError as exc:
        raise GrowthError(f"Invalid night_id in processed grid: {night}") from exc


def _save_npz(path: Path, records: dict[str, np.ndarray]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(path, **records)


def _load_npz(path: Path) -> dict[str, np.ndarray]:
    with np.load(path, allow_pickle=False) as values:
        return {name: np.asarray(values[name]) for name in values.files}


def _classify(values: np.ndarray, valid_nights: np.ndarray, config: dict[str, Any], thresholds: dict[str, float] | None = None) -> np.ndarray:
    classes = _class_cfg(config)
    noise = float((thresholds or {}).get("noise_min_nW", classes["noise_min_nW"]))
    low = float((thresholds or {}).get("low_max_nW", classes["low_max_nW"]))
    average = float((thresholds or {}).get("average_max_nW", classes["average_max_nW"]))
    very_high = float((thresholds or {}).get("very_high_min_nW", classes["very_high_min_nW"]))
    minimum = int(classes["min_nights"])
    output = np.zeros(values.shape, dtype=np.uint8)
    valid = np.isfinite(values) & np.isfinite(valid_nights) & (values >= noise) & (valid_nights >= minimum)
    output[valid & (values < low)] = 1
    output[valid & (values >= low) & (values < average)] = 2
    output[valid & (values >= average)] = 3
    output[valid & (values >= very_high)] = 4
    return output


def _raster_bounds(cell_ids: np.ndarray, config: dict[str, Any]) -> tuple[int, int, int, int]:
    _height, width, _res, _origin_lon, _origin_lat = _grid_shape(config)
    rows = cell_ids.astype(np.int64) // width
    cols = cell_ids.astype(np.int64) % width
    return int(rows.min()), int(rows.max()), int(cols.min()), int(cols.max())


def _write_raster(path: Path, cell_ids: np.ndarray, values: np.ndarray, config: dict[str, Any], dtype: str, nodata: float | int) -> None:
    import rasterio
    from rasterio.transform import from_origin

    if cell_ids.size == 0:
        return
    _height, width, resolution, origin_lon, origin_lat = _grid_shape(config)
    row_min, row_max, col_min, col_max = _raster_bounds(cell_ids, config)
    array = np.full((row_max - row_min + 1, col_max - col_min + 1), nodata, dtype=np.dtype(dtype))
    rows = cell_ids.astype(np.int64) // width - row_min
    cols = cell_ids.astype(np.int64) % width - col_min
    array[rows, cols] = values.astype(dtype)
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=array.shape[0],
        width=array.shape[1],
        count=1,
        dtype=dtype,
        crs=str(config["grid"].get("crs", "EPSG:4326")),
        transform=from_origin(
            origin_lon + col_min * resolution,
            origin_lat - row_min * resolution,
            resolution,
            resolution,
        ),
        nodata=nodata,
        compress="deflate",
        predictor=3 if dtype.startswith("float") else 2,
        tiled=True,
        blockxsize=256,
        blockysize=256,
    ) as raster:
        raster.write(array, 1)


def _write_monthly_products(records: dict[str, np.ndarray], directory: Path, month: str, config: dict[str, Any]) -> None:
    cell_ids = records["cell_id"]
    radiance = records["radiance_nW"].astype(np.float32)
    valid_nights = records["valid_nights"].astype(np.uint16)
    classes = _classify(radiance, valid_nights, config)
    _save_npz(directory / f"{month}.npz", {**records, "class": classes})
    _write_raster(directory / f"{month}_radiance.tif", cell_ids, radiance, config, "float32", np.nan)
    _write_raster(directory / f"{month}_count.tif", cell_ids, valid_nights, config, "uint16", 0)
    _write_raster(directory / f"{month}_class.tif", cell_ids, classes, config, "uint8", 0)


def _aggregate_monthly(config: dict[str, Any], progress=None) -> dict[str, dict[str, Path]]:
    grids = _grid_paths(config)
    if not grids:
        raise GrowthError(f"No processed NOAA-20/NOAA-21 grids found under {_processed_root(config)}")
    grouped: dict[tuple[str, str], dict[int, list[float]]] = defaultdict(lambda: defaultdict(list))
    land: dict[tuple[str, str], dict[int, list[float]]] = defaultdict(lambda: defaultdict(list))
    seen_nights: dict[tuple[str, str], dict[int, set[str]]] = defaultdict(lambda: defaultdict(set))
    for index, path in enumerate(grids, start=1):
        night, satellite, data = _read_grid(path)
        if satellite not in {"NOAA20", "NOAA21"}:
            continue
        month = _month(night)
        key = (satellite, month)
        land_values = data.get("land_water_mask")
        for pos, cell_id in enumerate(data["cell_id"].astype(np.int64)):
            cell = int(cell_id)
            grouped[key][cell].append(float(data["rad_nW"][pos]))
            seen_nights[key][cell].add(night)
            if land_values is not None and np.isfinite(land_values[pos]):
                land[key][cell].append(float(land_values[pos]))
        if progress and (index == 1 or index % 10 == 0 or index == len(grids)):
            progress(f"Growth monthly input {index}/{len(grids)}: {path.name}")
    output: dict[str, dict[str, Path]] = {}
    for (satellite, month), cells in sorted(grouped.items()):
        cell_ids = np.array(sorted(cells), dtype=np.int64)
        radiance = np.array([np.median(cells[int(cell)]) for cell in cell_ids], dtype=np.float32)
        valid_nights = np.array([len(seen_nights[(satellite, month)][int(cell)]) for cell in cell_ids], dtype=np.uint16)
        land_values = np.array([
            np.median(land[(satellite, month)].get(int(cell), [np.nan]))
            for cell in cell_ids
        ], dtype=np.float32)
        directory = _growth_root(config) / "monthly" / satellite
        _write_monthly_products(
            {"cell_id": cell_ids, "radiance_nW": radiance, "valid_nights": valid_nights, "land_water_mask": land_values},
            directory,
            month,
            config,
        )
        output.setdefault(satellite, {})[month] = directory / f"{month}.npz"
    return output


def _fit_calibration(monthly: dict[str, dict[str, Path]], config: dict[str, Any]) -> dict[str, Any]:
    common = sorted(set(monthly.get("NOAA20", {})) & set(monthly.get("NOAA21", {})))
    x_values: list[float] = []
    y_values: list[float] = []
    minimum = int(_class_cfg(config)["min_nights"])
    for month in common:
        noaa20 = _load_npz(monthly["NOAA20"][month])
        noaa21 = _load_npz(monthly["NOAA21"][month])
        left = {int(cell): (float(value), int(count)) for cell, value, count in zip(noaa20["cell_id"], noaa20["radiance_nW"], noaa20["valid_nights"])}
        for cell, value, count in zip(noaa21["cell_id"], noaa21["radiance_nW"], noaa21["valid_nights"]):
            prior = left.get(int(cell))
            if prior and prior[1] >= minimum and int(count) >= minimum and np.isfinite(value) and np.isfinite(prior[0]):
                x_values.append(prior[0]); y_values.append(float(value))
    if len(x_values) < 2:
        return {"status": "INSUFFICIENT_OVERLAP", "months": common, "n": len(x_values), "slope": 1.0, "intercept": 0.0, "r2": None, "rmse": None}
    x = np.asarray(x_values, dtype=np.float64)
    y = np.asarray(y_values, dtype=np.float64)
    slope, intercept = np.polyfit(x, y, 1)
    predicted = slope * x + intercept
    residual = y - predicted
    ss_res = float(np.sum(residual ** 2))
    ss_tot = float(np.sum((y - np.mean(y)) ** 2))
    return {
        "status": "COMPLETE",
        "months": common,
        "n": int(x.size),
        "slope": float(slope),
        "intercept": float(intercept),
        "r2": float(1.0 - ss_res / ss_tot) if ss_tot else 1.0,
        "rmse": float(np.sqrt(np.mean(residual ** 2))),
        "relationship": "NOAA21 = slope * NOAA20 + intercept",
    }


def _merge_monthly(monthly: dict[str, dict[str, Path]], calibration: dict[str, Any], config: dict[str, Any], progress=None) -> dict[str, Path]:
    months = sorted(set(monthly.get("NOAA20", {})) | set(monthly.get("NOAA21", {})))
    if not months:
        return {}
    slope = float(calibration.get("slope", 1.0) or 1.0)
    intercept = float(calibration.get("intercept", 0.0) or 0.0)
    if not np.isfinite(slope) or abs(slope) < 1e-12:
        slope, intercept = 1.0, 0.0
    output: dict[str, Path] = {}
    directory = _growth_root(config) / "monthly" / "MERGED"
    for month in months:
        by_cell: dict[int, list[tuple[float, int, int]]] = defaultdict(list)
        for satellite, correction in (("NOAA20", lambda value: value), ("NOAA21", lambda value: (value - intercept) / slope)):
            path = monthly.get(satellite, {}).get(month)
            if not path:
                continue
            data = _load_npz(path)
            classes = data.get("class", _classify(data["radiance_nW"], data["valid_nights"], config))
            source_code = 20 if satellite == "NOAA20" else 21
            for cell, value, count, klass in zip(data["cell_id"], data["radiance_nW"], data["valid_nights"], classes):
                if int(count) >= int(_class_cfg(config)["min_nights"]):
                    by_cell[int(cell)].append((float(correction(float(value))), int(count), source_code))
        cell_ids = np.array(sorted(by_cell), dtype=np.int64)
        radiance = np.array([float(np.median([item[0] for item in by_cell[int(cell)]])) for cell in cell_ids], dtype=np.float32)
        valid_nights = np.array([max(item[1] for item in by_cell[int(cell)]) for cell in cell_ids], dtype=np.uint16)
        source = np.array([
            0 if len(by_cell[int(cell)]) == 2 else by_cell[int(cell)][0][2]
            for cell in cell_ids
        ], dtype=np.uint8)
        land = np.full(cell_ids.shape, np.nan, dtype=np.float32)
        records = {"cell_id": cell_ids, "radiance_nW": radiance, "valid_nights": valid_nights, "source": source, "land_water_mask": land}
        _write_monthly_products(records, directory, month, config)
        # `_write_monthly_products` stores the class field; add the source flag
        # afterward so the source is retained for map popups and exports.
        saved = _load_npz(directory / f"{month}.npz")
        saved["source"] = source
        _save_npz(directory / f"{month}.npz", saved)
        output[month] = directory / f"{month}.npz"
        if progress:
            progress(f"Growth merged month {month}: {len(cell_ids)} cells")
    return output


def _yearly_merged(merged: dict[str, Path], config: dict[str, Any], progress=None) -> dict[int, Path]:
    by_year: dict[int, list[Path]] = defaultdict(list)
    for month, path in merged.items():
        by_year[int(month[:4])].append(path)
    yearly: dict[int, Path] = {}
    for year, paths in sorted(by_year.items()):
        values: dict[int, list[float]] = defaultdict(list)
        counts: dict[int, list[int]] = defaultdict(list)
        sources: dict[int, list[int]] = defaultdict(list)
        lands: dict[int, list[float]] = defaultdict(list)
        for path in paths:
            data = _load_npz(path)
            for cell, value, count, source in zip(data["cell_id"], data["radiance_nW"], data["valid_nights"], data["source"]):
                values[int(cell)].append(float(value)); counts[int(cell)].append(int(count)); sources[int(cell)].append(int(source))
        cell_ids = np.array(sorted(values), dtype=np.int64)
        radiance = np.array([np.median(values[int(cell)]) for cell in cell_ids], dtype=np.float32)
        valid_nights = np.array([sum(counts[int(cell)]) for cell in cell_ids], dtype=np.uint16)
        source = np.array([0 if 0 in sources[int(cell)] else (20 if all(item == 20 for item in sources[int(cell)]) else 21) for cell in cell_ids], dtype=np.uint8)
        records = {"cell_id": cell_ids, "radiance_nW": radiance, "valid_nights": valid_nights, "source": source}
        directory = _growth_root(config) / "yearly" / "MERGED"
        _save_npz(directory / f"{year}.npz", records)
        _write_raster(directory / f"{year}_radiance.tif", cell_ids, radiance, config, "float32", np.nan)
        _write_raster(directory / f"{year}_count.tif", cell_ids, valid_nights, config, "uint16", 0)
        _write_raster(directory / f"{year}_class.tif", cell_ids, _classify(radiance, valid_nights, config), config, "uint8", 0)
        yearly[year] = directory / f"{year}.npz"
        if progress:
            progress(f"Growth yearly composite {year}: {len(cell_ids)} cells")
    return yearly


def _growth_class(slope: float, config: dict[str, Any]) -> int:
    strong = float(_cfg(config, "strong_min_slope_nW_per_year", 5.0))
    moderate = float(_cfg(config, "moderate_min_slope_nW_per_year", 1.0))
    stable = float(_cfg(config, "stable_abs_max_slope_nW_per_year", 1.0))
    decline = float(_cfg(config, "decline_max_slope_nW_per_year", -1.0))
    if not np.isfinite(slope):
        return 0
    if slope > strong:
        return 3
    if slope >= moderate:
        return 2
    if slope >= -stable:
        return 1
    if slope < decline:
        return 4
    return 1


def _trend_products(yearly: dict[int, Path], config: dict[str, Any], progress=None) -> dict[str, Any]:
    years = sorted(yearly)
    minimum_years = int(_cfg(config, "min_years", 2))
    cell_values: dict[int, dict[int, tuple[float, int, int]]] = defaultdict(dict)
    for year in years:
        data = _load_npz(yearly[year])
        for cell, value, count, source in zip(data["cell_id"], data["radiance_nW"], data["valid_nights"], data["source"]):
            cell_values[int(cell)][year] = (float(value), int(count), int(source))
    cells = np.array(sorted(cell_values), dtype=np.int64)
    slope = np.full(cells.shape, np.nan, dtype=np.float32)
    pct_change = np.full(cells.shape, np.nan, dtype=np.float32)
    yoy = np.full(cells.shape, np.nan, dtype=np.float32)
    growth_class = np.zeros(cells.shape, dtype=np.uint8)
    transition_up = np.zeros(cells.shape, dtype=np.uint8)
    valid_years = np.zeros(cells.shape, dtype=np.uint16)
    latest_count = np.zeros(cells.shape, dtype=np.uint16)
    latest_source = np.zeros(cells.shape, dtype=np.uint8)
    for pos, cell in enumerate(cells):
        observations = cell_values[int(cell)]
        ordered = [(year, observations[year][0]) for year in years if year in observations and np.isfinite(observations[year][0])]
        valid_years[pos] = len(ordered)
        if not ordered:
            continue
        latest_year, latest_value = ordered[-1]
        latest_count[pos] = observations[latest_year][1]
        latest_source[pos] = observations[latest_year][2]
        if len(ordered) >= 2:
            x = np.asarray([item[0] for item in ordered], dtype=np.float64)
            y = np.asarray([item[1] for item in ordered], dtype=np.float64)
            slope[pos] = np.polyfit(x, y, 1)[0]
            yoy[pos] = y[-1] - y[-2]
            pct_change[pos] = np.nan if y[-2] == 0 else ((y[-1] - y[-2]) / abs(y[-2])) * 100.0
            growth_class[pos] = _growth_class(float(slope[pos]), config) if len(ordered) >= minimum_years else 0
            first_class = _classify(np.array([y[0]], dtype=np.float32), np.array([max(observations[ordered[0][0]][1], _class_cfg(config)["min_nights"])], dtype=np.uint16), config)[0]
            last_class = _classify(np.array([y[-1]], dtype=np.float32), np.array([max(observations[latest_year][1], _class_cfg(config)["min_nights"])], dtype=np.uint16), config)[0]
            transition_up[pos] = int(last_class > first_class)
    directory = _growth_root(config) / "trend"
    records = {"cell_id": cells, "slope_nW_per_year": slope, "yoy_difference_nW": yoy, "pct_change": pct_change, "growth_class": growth_class, "transition_up": transition_up, "valid_years": valid_years, "latest_valid_nights": latest_count, "latest_source": latest_source}
    _save_npz(directory / "trend.npz", records)
    _write_raster(directory / "slope_nW_per_year.tif", cells, slope, config, "float32", np.nan)
    _write_raster(directory / "yoy_difference_nW.tif", cells, yoy, config, "float32", np.nan)
    _write_raster(directory / "pct_change.tif", cells, pct_change, config, "float32", np.nan)
    _write_raster(directory / "growth_class.tif", cells, growth_class, config, "uint8", 0)
    _write_raster(directory / "transition_up.tif", cells, transition_up, config, "uint8", 0)
    if progress:
        progress(f"Growth trend generated for {len(cells)} cells across {len(years)} years")
    return {"years": years, "records": records, "path": str(directory / "trend.npz")}


def _threshold_validation(yearly: dict[int, Path], config: dict[str, Any]) -> dict[str, Any]:
    if not yearly:
        return {"status": "NO_DATA"}
    latest_year = max(yearly)
    data = _load_npz(yearly[latest_year])
    values = data["radiance_nW"]
    counts = data["valid_nights"]
    valid = np.isfinite(values) & (values >= float(_class_cfg(config)["noise_min_nW"])) & (counts >= int(_class_cfg(config)["min_nights"]))
    values = values[valid]
    if not values.size:
        return {"status": "NO_VALID_PIXELS", "latest_year": latest_year}
    percentiles = {str(level): float(np.percentile(values, level)) for level in (50, 75, 90, 95, 99)}
    classes = _classify(values, np.full(values.shape, int(_class_cfg(config)["min_nights"]), dtype=np.uint16), config)
    shares = {str(index): float(np.mean(classes == index)) for index in (1, 2, 3, 4)}
    result = {"status": "COMPLETE", "latest_year": latest_year, "valid_pixels": int(values.size), "percentiles_nW": percentiles, "class_share": shares, "warning": "High/very-high classes exceed 40%; consider raising fixed thresholds." if shares["3"] + shares["4"] > 0.4 else ""}
    return result


def run_growth_pipeline(root: Path, config: dict[str, Any], progress=None) -> dict[str, Any]:
    """Build resumable dual-satellite monthly, yearly, and trend products."""
    growth_root = _growth_root(config)
    growth_root.mkdir(parents=True, exist_ok=True)
    monthly = _aggregate_monthly(config, progress=progress)
    calibration = _fit_calibration(monthly, config)
    merged = _merge_monthly(monthly, calibration, config, progress=progress)
    yearly = _yearly_merged(merged, config, progress=progress)
    trend = _trend_products(yearly, config, progress=progress)
    validation = _threshold_validation(yearly, config)
    calibration_path = growth_root / "calibration_report.json"
    validation_path = growth_root / "threshold_validation.json"
    calibration_path.write_text(json.dumps(calibration, indent=2) + "\n", encoding="utf-8")
    validation_path.write_text(json.dumps(validation, indent=2) + "\n", encoding="utf-8")
    manifest = {
        "status": "COMPLETE",
        "satellites": sorted(monthly),
        "monthly_products": {satellite: sorted(values) for satellite, values in monthly.items()},
        "merged_months": sorted(merged),
        "years": sorted(yearly),
        "calibration_report": str(calibration_path),
        "threshold_validation": str(validation_path),
        "trend": {"path": trend["path"], "years": trend["years"]},
        "fixed_thresholds": _class_cfg(config),
        "growth_thresholds": {
            "strong_min_slope_nW_per_year": float(_cfg(config, "strong_min_slope_nW_per_year", 5.0)),
            "moderate_min_slope_nW_per_year": float(_cfg(config, "moderate_min_slope_nW_per_year", 1.0)),
            "stable_abs_max_slope_nW_per_year": float(_cfg(config, "stable_abs_max_slope_nW_per_year", 1.0)),
            "decline_max_slope_nW_per_year": float(_cfg(config, "decline_max_slope_nW_per_year", -1.0)),
        },
        "created_utc": datetime.now(timezone.utc).isoformat(),
    }
    (growth_root / "growth_manifest.json").write_text(json.dumps(manifest, indent=2, default=str) + "\n", encoding="utf-8")
    if validation.get("warning") and progress:
        progress("WARNING: " + validation["warning"])
    return manifest


def load_growth_records(config: dict[str, Any]) -> dict[str, np.ndarray]:
    path = _growth_root(config) / "trend/trend.npz"
    if not path.is_file():
        raise GrowthError("Growth trend has not been generated yet")
    return _load_npz(path)
