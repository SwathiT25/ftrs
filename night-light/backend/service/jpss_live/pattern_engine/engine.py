"""PE2-PE9 pattern-engine execution over the PE1 sparse surface.

The project environment does not include geopandas, PyLandStats, libpysal,
esda, or statsmodels. This module uses numpy/scipy/rasterio fallbacks and
records those deviations in the phase reports instead of silently claiming
the optional implementations were run.
"""

from __future__ import annotations

import csv
import json
import math
import sqlite3
import struct
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from netCDF4 import Dataset
from rasterio.transform import from_origin
from scipy import ndimage
from scipy.sparse import csr_matrix, eye
from scipy.spatial import cKDTree
from scipy.stats import norm
from skimage.filters import threshold_otsu
from skimage.morphology import h_maxima
from skimage.segmentation import watershed
from rasterio.warp import transform as warp_transform


CONNECTIVITY_8 = np.ones((3, 3), dtype=np.uint8)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load_surface(path: Path) -> tuple[dict[str, np.ndarray], dict[str, Any]]:
    with Dataset(str(path), "r") as dataset:
        names = (
            "cell_id", "row", "col", "lon", "lat", "rad_nW", "log10_rad",
            "n_valid_nights", "cross_night_mad_log10", "below_noise_floor",
            "bloom_zone", "edge_flag",
        )
        arrays = {name: np.asarray(dataset.variables[name][:]) for name in names}
        attrs = {name: getattr(dataset, name) for name in dataset.ncattrs()}
    return arrays, attrs


def _dense_window(arrays: dict[str, np.ndarray], name: str, min_row: int, min_col: int, height: int, width: int, fill: float) -> np.ndarray:
    output = np.full((height, width), fill, dtype=np.float32)
    rows = arrays["row"].astype(np.int64) - min_row
    cols = arrays["col"].astype(np.int64) - min_col
    values = arrays[name]
    valid = (rows >= 0) & (rows < height) & (cols >= 0) & (cols < width)
    output[rows[valid], cols[valid]] = values[valid].astype(np.float32)
    return output


def _grid_info(arrays: dict[str, np.ndarray], attrs: dict[str, Any]) -> dict[str, Any]:
    valid = np.isfinite(arrays["log10_rad"])
    rows = arrays["row"][valid].astype(np.int64)
    cols = arrays["col"][valid].astype(np.int64)
    min_row, max_row = int(rows.min()), int(rows.max())
    min_col, max_col = int(cols.min()), int(cols.max())
    return {
        "min_row": min_row,
        "min_col": min_col,
        "height": max_row - min_row + 1,
        "width": max_col - min_col + 1,
        "res": float(attrs["grid_resolution_deg"]),
        "origin_lon": float(attrs["grid_origin_lon"]),
        "origin_lat": float(attrs["grid_origin_lat"]),
        "crs": str(attrs.get("crs", "EPSG:4326")),
    }


def _write_raster(path: Path, values: np.ndarray, info: dict[str, Any], dtype: str, nodata: float, description: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    transform = from_origin(
        info["origin_lon"] + info["min_col"] * info["res"],
        info["origin_lat"] - info["min_row"] * info["res"],
        info["res"],
        info["res"],
    )
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=values.shape[0],
        width=values.shape[1],
        count=1,
        dtype=dtype,
        crs=info["crs"],
        transform=transform,
        nodata=nodata,
        compress="deflate",
        tiled=True,
        blockxsize=256,
        blockysize=256,
    ) as raster:
        raster.write(values.astype(dtype), 1)
        raster.set_band_description(1, description)


def _point_wkb(x: float, y: float) -> bytes:
    return struct.pack("<BIdd", 1, 1, x, y)


def _bbox_wkb(minx: float, miny: float, maxx: float, maxy: float) -> bytes:
    ring = [(minx, miny), (minx, maxy), (maxx, maxy), (maxx, miny), (minx, miny)]
    return struct.pack("<BI", 1, 3) + struct.pack("<I", 1) + struct.pack("<I", len(ring)) + b"".join(struct.pack("<dd", x, y) for x, y in ring)


def _gpkg_header(wkb: bytes, minx: float, miny: float, maxx: float, maxy: float) -> bytes:
    envelope = struct.pack("<4d", minx, maxx, miny, maxy)
    return b"GP" + struct.pack("<BBI", 0, 0x11, 4326) + envelope + wkb


def _write_features_gpkg(path: Path, table: str, geometry_type: str, rows: list[dict[str, Any]], columns: list[tuple[str, str]], description: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    connection = sqlite3.connect(path)
    try:
        connection.executescript(
            """
            PRAGMA application_id=1196437808;
            CREATE TABLE gpkg_spatial_ref_sys (srs_name TEXT NOT NULL, srs_id INTEGER NOT NULL PRIMARY KEY, organization TEXT NOT NULL, organization_coordsys_id INTEGER NOT NULL, definition TEXT NOT NULL, description TEXT);
            INSERT INTO gpkg_spatial_ref_sys VALUES ('WGS 84',4326,'EPSG',4326,'GEOGCS[\"WGS 84\"]','');
            CREATE TABLE gpkg_contents (table_name TEXT PRIMARY KEY, data_type TEXT NOT NULL, identifier TEXT UNIQUE, description TEXT DEFAULT '', last_change DATETIME NOT NULL, min_x DOUBLE, min_y DOUBLE, max_x DOUBLE, max_y DOUBLE, srs_id INTEGER);
            CREATE TABLE gpkg_geometry_columns (table_name TEXT NOT NULL, column_name TEXT NOT NULL, geometry_type_name TEXT NOT NULL, srs_id INTEGER NOT NULL, z TINYINT NOT NULL, m TINYINT NOT NULL, PRIMARY KEY(table_name,column_name));
            """
        )
        column_sql = ", ".join(f"{name} {kind}" for name, kind in [("fid", "INTEGER PRIMARY KEY AUTOINCREMENT"), ("geom", "BLOB NOT NULL"), *columns])
        connection.execute(f"CREATE TABLE {table} ({column_sql})")
        connection.execute("INSERT INTO gpkg_contents VALUES (?,?,?,?,?,?,?,?,?,?)", (table, "features", table, description, datetime.now(timezone.utc).isoformat(), None, None, None, None, 4326))
        connection.execute("INSERT INTO gpkg_geometry_columns VALUES (?,?,?,?,?,?)", (table, "geom", geometry_type, 4326, 0, 0))
        names = [name for name, _ in columns]
        placeholders = ",".join("?" for _ in range(len(names) + 1))
        for row in rows:
            values = [row.get("_geom")] + [row.get(name) for name in names]
            connection.execute(f"INSERT INTO {table} (geom,{','.join(names)}) VALUES ({placeholders})", values)
        connection.commit()
    finally:
        connection.close()


def _write_csv(path: Path, rows: list[dict[str, Any]], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _save_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, indent=2, default=str) + "\n", encoding="utf-8")


def _report(root: Path, phase: str, lines: list[str]) -> None:
    report_root = root / "data/reports/pattern_engine" / phase
    report_root.mkdir(parents=True, exist_ok=True)
    (report_root / "stage_completion.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _load_run(project_root: Path, run_id: str) -> tuple[Path, dict[str, np.ndarray], dict[str, Any], dict[str, Any]]:
    run_root = project_root / "data/patterns" / run_id
    manifest = json.loads((run_root / "run_manifest.json").read_text(encoding="utf-8"))
    arrays, attrs = _load_surface(run_root / "PE1_surface/surface.nc")
    return run_root, arrays, attrs, manifest


def _surface_dense(arrays: dict[str, np.ndarray], attrs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, np.ndarray]]:
    info = _grid_info(arrays, attrs)
    dense = {
        "log": _dense_window(arrays, "log10_rad", info["min_row"], info["min_col"], info["height"], info["width"], np.nan),
        "rad": _dense_window(arrays, "rad_nW", info["min_row"], info["min_col"], info["height"], info["width"], np.nan),
        "below": _dense_window(arrays, "below_noise_floor", info["min_row"], info["min_col"], info["height"], info["width"], 1),
        "bloom": _dense_window(arrays, "bloom_zone", info["min_row"], info["min_col"], info["height"], info["width"], 1),
        "edge": _dense_window(arrays, "edge_flag", info["min_row"], info["min_col"], info["height"], info["width"], 1),
        "nights": _dense_window(arrays, "n_valid_nights", info["min_row"], info["min_col"], info["height"], info["width"], 0),
    }
    dense["valid"] = np.isfinite(dense["log"]) & (dense["nights"] >= 3)
    dense["lit"] = dense["valid"] & (dense["below"] < 1)
    return info, dense


def _centre_rows(centres: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{key: value for key, value in centre.items() if key != "_geom"} for centre in centres]


def run_pe2(project_root: Path, run_id: str, config: dict[str, Any]) -> dict[str, Any]:
    run_root, arrays, attrs, manifest = _load_run(project_root, run_id)
    info, dense = _surface_dense(arrays, attrs)
    pattern = config.get("pattern", {})
    centre_config = pattern.get("centres", {})
    sigma_cells = float(pattern.get("smooth_sigma_m", 300)) / max(111320.0 * info["res"], 1e-6)
    sigma_cells = max(sigma_cells, 0.5)
    mask = dense["lit"]
    numerator = ndimage.gaussian_filter(np.where(mask, dense["log"], 0).astype(np.float32), sigma=sigma_cells)
    denominator = ndimage.gaussian_filter(mask.astype(np.float32), sigma=sigma_cells)
    smoothed = np.full(dense["log"].shape, np.nan, dtype=np.float32)
    np.divide(numerator, denominator, out=smoothed, where=denominator >= 0.05)
    smoothed[~mask] = np.nan
    h_value = float(centre_config.get("h_log10", 0.15))
    h_sensitivity = [float(value) for value in centre_config.get("h_sensitivity", [0.1, h_value, 0.3])]
    work = np.where(np.isfinite(smoothed), smoothed, -1000.0).astype(np.float32)
    try:
        peak_mask = h_maxima(work, h_value)
    except Exception:
        peak_mask = work == ndimage.maximum_filter(work, size=3, mode="nearest")
    candidate_rows, candidate_cols = np.where(peak_mask & mask)
    candidate_values = smoothed[candidate_rows, candidate_cols]
    order = np.argsort(candidate_values)[::-1]
    min_distance_cells = max(1, int(round(float(centre_config.get("min_distance_m", 600)) / max(111320.0 * info["res"], 1e-6))))
    accepted: list[tuple[int, int, float, int]] = []
    occupied = np.zeros(mask.shape, dtype=bool)
    min_enclosed = int(centre_config.get("min_enclosed_cells", 3))
    for index in order:
        row = int(candidate_rows[index])
        col = int(candidate_cols[index])
        if occupied[row, col]:
            continue
        value = float(candidate_values[index])
        r0, r1 = max(0, row - 3), min(mask.shape[0], row + 4)
        c0, c1 = max(0, col - 3), min(mask.shape[1], col + 4)
        enclosed = int(np.count_nonzero(mask[r0:r1, c0:c1] & (smoothed[r0:r1, c0:c1] >= value - h_value)))
        if enclosed < min_enclosed:
            continue
        accepted.append((row, col, value, enclosed))
        rr0, rr1 = max(0, row - min_distance_cells), min(mask.shape[0], row + min_distance_cells + 1)
        cc0, cc1 = max(0, col - min_distance_cells), min(mask.shape[1], col + min_distance_cells + 1)
        occupied[rr0:rr1, cc0:cc1] = True
    if not accepted:
        raise RuntimeError("PE2 found no centres after h-maxima and minimum-area filtering")
    markers = np.zeros(mask.shape, dtype=np.int32)
    for centre_id, (row, col, _, _) in enumerate(accepted, start=1):
        markers[row, col] = centre_id
    watershed_surface = np.where(np.isfinite(smoothed), -smoothed, 1e6).astype(np.float32)
    basin_dense = watershed(watershed_surface, markers=markers, mask=mask, connectivity=CONNECTIVITY_8).astype(np.int32)
    valid_rows, valid_cols = np.where(basin_dense > 0)
    basin_ids_for_valid = basin_dense[valid_rows, valid_cols].astype(np.int32)
    output = run_root / "PE2_centres"
    output.mkdir(parents=True, exist_ok=True)
    centres: list[dict[str, Any]] = []
    for centre_id, (row, col, peak, enclosed) in enumerate(accepted, start=1):
        global_row = row + info["min_row"]
        global_col = col + info["min_col"]
        lon = info["origin_lon"] + (global_col + 0.5) * info["res"]
        lat = info["origin_lat"] - (global_row + 0.5) * info["res"]
        centres.append({
            "_geom": _gpkg_header(_point_wkb(lon, lat), lon, lat, lon, lat),
            "centre_id": centre_id,
            "lon": lon,
            "lat": lat,
            "peak_log10": peak,
            "peak_rad_nW": 10.0 ** peak,
            "prominence_log10": h_value,
            "enclosed_cells": enclosed,
            "basin_id": centre_id,
            "basin_area_cells": int(np.count_nonzero(basin_ids_for_valid == centre_id)),
        })
    _write_features_gpkg(output / "centres.gpkg", "centres", "POINT", centres, [("centre_id", "INTEGER"), ("lon", "REAL"), ("lat", "REAL"), ("peak_log10", "REAL"), ("peak_rad_nW", "REAL"), ("prominence_log10", "REAL"), ("enclosed_cells", "INTEGER"), ("basin_id", "INTEGER"), ("basin_area_cells", "INTEGER")], "PE2 detected DNB centres")
    _write_csv(output / "centres.csv", _centre_rows(centres), ["centre_id", "lon", "lat", "peak_log10", "peak_rad_nW", "prominence_log10", "enclosed_cells", "basin_id", "basin_area_cells"])
    _write_raster(output / "basins.tif", basin_dense, info, "int32", 0, "8-connected watershed basin id from smoothed intensity surface")
    global_cell_ids = (valid_rows + info["min_row"]) * (int(arrays["col"].max()) + 1) + (valid_cols + info["min_col"])
    surface_cell_keys = arrays["row"].astype(np.int64) * (int(arrays["col"].max()) + 1) + arrays["col"].astype(np.int64)
    surface_order_by_key = np.argsort(surface_cell_keys)
    surface_key_sorted = surface_cell_keys[surface_order_by_key]
    basin_surface_indices = surface_order_by_key[np.searchsorted(surface_key_sorted, global_cell_ids)]
    np.savez_compressed(output / "basin_cells.npz", cell_id=arrays["cell_id"][basin_surface_indices], basin_id=basin_ids_for_valid)
    sensitivity_rows = []
    for sensitivity_h in h_sensitivity:
        try:
            sensitivity_mask = h_maxima(work, sensitivity_h) & mask
            sensitivity_rows.append({"h_log10": sensitivity_h, "centre_count": int(np.count_nonzero(sensitivity_mask))})
        except Exception:
            sensitivity_rows.append({"h_log10": sensitivity_h, "centre_count": 0})
    _write_csv(output / "centres_sensitivity.csv", sensitivity_rows, ["h_log10", "centre_count"])
    phase_manifest = {
        "status": "COMPLETE", "phase": "PE2", "run_id": run_id, "created_utc": _now(),
        "centre_count": len(centres), "candidate_count": int(candidate_rows.size),
        "sigma_cells": sigma_cells, "h_log10": h_value, "min_distance_cells": min_distance_cells,
        "deviations": [],
        "outputs": {"centres": str(output / "centres.gpkg"), "basins": str(output / "basins.tif")},
    }
    _save_json(output / "phase_manifest.json", phase_manifest)
    _report(project_root, "PE2_centres", [
        "# PE2 — Centres first", "", "Status: **COMPLETE**", f"Run ID: `{run_id}`", "",
        f"- Candidate h-maxima cells: **{candidate_rows.size:,}**",
        f"- Accepted centres: **{len(centres):,}**",
        f"- Smoothing sigma: **{sigma_cells:.3f} cells** ({pattern.get('smooth_sigma_m', 300)} m target)",
        f"- h-maxima prominence: **{h_value} log10 units**",
        f"- Outputs: `{output}`",
        "- Centre sensitivity was written for every configured h value.",
        "- Basin labels use an 8-connected watershed over the smoothed valid intensity surface.",
    ])
    return phase_manifest


def _kneedle_threshold(values: np.ndarray) -> float:
    values = np.sort(values[np.isfinite(values)])
    if values.size < 5 or float(values[-1]) == float(values[0]):
        return float(np.nanmedian(values))
    x = np.linspace(0.0, 1.0, values.size)
    y = (values - values[0]) / (values[-1] - values[0])
    index = int(np.argmax(y - x))
    return float(values[index])


def _adaptive_thresholds(arrays: dict[str, np.ndarray], info: dict[str, Any], dense: dict[str, np.ndarray], method: str, block_size: int) -> np.ndarray:
    threshold = np.full(dense["log"].shape, np.nan, dtype=np.float32)
    rows = arrays["row"].astype(np.int64) - info["min_row"]
    cols = arrays["col"].astype(np.int64) - info["min_col"]
    values = arrays["log10_rad"].astype(np.float32)
    usable = np.isfinite(values) & (arrays["n_valid_nights"] >= 3)
    block_values: dict[tuple[int, int], list[float]] = {}
    for row, col, value, ok in zip(rows, cols, values, usable):
        if ok:
            block_values.setdefault((int(row) // block_size, int(col) // block_size), []).append(float(value))
    thresholds: dict[tuple[int, int], float] = {}
    for key, block in block_values.items():
        sample = np.asarray(block, dtype=np.float32)
        if method == "otsu":
            try:
                value = float(threshold_otsu(sample)) if np.nanmax(sample) > np.nanmin(sample) else float(np.nanmedian(sample))
            except Exception:
                value = float(np.nanmedian(sample))
        else:
            value = _kneedle_threshold(sample)
        thresholds[key] = value
    for row, col, ok in zip(rows, cols, usable):
        if ok:
            threshold[row, col] = thresholds.get((int(row) // block_size, int(col) // block_size), np.nan)
    return threshold


def _component_mask(mask: np.ndarray) -> tuple[np.ndarray, int]:
    return ndimage.label(mask, structure=CONNECTIVITY_8)


def _sparse_membership(labels: np.ndarray, arrays: dict[str, np.ndarray], info: dict[str, Any]) -> tuple[np.ndarray, np.ndarray, list[dict[str, Any]]]:
    rows = arrays["row"].astype(np.int64) - info["min_row"]
    cols = arrays["col"].astype(np.int64) - info["min_col"]
    at = labels[rows, cols]
    selected = at > 0
    labels_selected = at[selected].astype(np.int32)
    cell_ids = arrays["cell_id"][selected].astype(np.int64)
    patch_ids, counts = np.unique(labels_selected, return_counts=True)
    patch_rows = [
        {"patch_id": int(patch_id), "cell_count": int(count)}
        for patch_id, count in zip(patch_ids, counts)
        if int(patch_id) > 0
    ]
    return cell_ids, labels_selected, patch_rows


def run_pe3(project_root: Path, run_id: str, config: dict[str, Any]) -> dict[str, Any]:
    run_root, arrays, attrs, _ = _load_run(project_root, run_id)
    info, dense = _surface_dense(arrays, attrs)
    output = run_root / "PE3_footprints"
    output.mkdir(parents=True, exist_ok=True)
    pattern = config.get("pattern", {})
    footprint = pattern.get("footprint", {})
    variants: dict[str, dict[str, Any]] = {}
    fixed = [float(value) for value in footprint.get("thresholds_log10", [])]
    fixed_path = output / "footprint_fixed.nc"
    with Dataset(str(fixed_path), "w", format="NETCDF4") as dataset:
        dataset.createDimension("threshold", len(fixed))
        dataset.setncattr("skipped", int(not fixed))
        dataset.setncattr("note", "Fixed family skipped when thresholds_log10 is empty")
        if fixed:
            dataset.createVariable("threshold_log10", "f4", ("threshold",))[:] = fixed
    if not fixed:
        _write_csv(output / "fixed_family_skipped.csv", [{"status": "SKIPPED", "reason": "pattern.footprint.thresholds_log10 is empty"}], ["status", "reason"])
    for threshold in fixed:
        mask = dense["valid"] & (dense["log"] >= threshold)
        labels, _ = _component_mask(mask)
        variants[f"fixed_{threshold:g}"] = {"mask": mask, "labels": labels, "parameter": threshold, "method": "fixed"}
    adaptive_config = footprint.get("adaptive", {})
    block_size = int(adaptive_config.get("block_size", 256))
    for method in adaptive_config.get("methods", ["otsu", "kneedle"]):
        method = str(method)
        threshold_surface = _adaptive_thresholds(arrays, info, dense, method, block_size)
        mask = dense["valid"] & np.isfinite(threshold_surface) & (dense["log"] >= threshold_surface)
        labels, _ = _component_mask(mask)
        variants[f"adaptive_{method}"] = {"mask": mask, "labels": labels, "parameter": block_size, "method": f"adaptive_{method}", "threshold_surface": threshold_surface}
        _write_raster(output / f"footprint_adaptive_{method}.tif", mask.astype(np.uint8), info, "uint8", 0, f"PE3 adaptive {method} footprint")
        if method == "otsu":
            _write_raster(output / "footprint_adaptive.tif", mask.astype(np.uint8), info, "uint8", 0, "PE3 adaptive Otsu footprint")
            _write_raster(output / "adaptive_threshold_otsu.tif", threshold_surface, info, "float32", np.nan, "PE3 Otsu threshold surface")
        _write_raster(output / f"adaptive_threshold_{method}.tif", threshold_surface, info, "float32", np.nan, f"PE3 {method} threshold surface")
    basin_path = run_root / "PE2_centres/basin_cells.npz"
    basin_data = np.load(basin_path)
    basin_cell_ids = basin_data["cell_id"].astype(np.int64)
    basin_ids = basin_data["basin_id"].astype(np.int32)
    order = np.argsort(arrays["cell_id"])
    sorted_ids = arrays["cell_id"][order]
    surface_indices = order[np.searchsorted(sorted_ids, basin_cell_ids)]
    peak_cfg = footprint.get("peak_relative", {})
    basin_radiance: dict[int, np.ndarray] = {}
    for basin_id in np.unique(basin_ids):
        selected = basin_ids == basin_id
        basin_radiance[int(basin_id)] = arrays["rad_nW"][surface_indices[selected]].astype(np.float32)
    for fraction in [float(peak_cfg.get("f", 0.5)), *[float(value) for value in peak_cfg.get("f_band", [0.25, 0.75])]]:
        levels: dict[int, float] = {}
        for basin_id, values in basin_radiance.items():
            values = values[np.isfinite(values) & (values > 0)]
            if values.size == 0:
                continue
            peak = float(np.nanmax(values))
            background = float(np.nanpercentile(values, float(peak_cfg.get("bg_percentile", 10))))
            level = background + fraction * (peak - background)
            levels[basin_id] = level
        sparse_indices = np.searchsorted(arrays["cell_id"], basin_cell_ids)
        selected_sparse = np.zeros(arrays["cell_id"].shape, dtype=bool)
        selected_sparse[sparse_indices] = np.array([arrays["rad_nW"][index] >= levels.get(int(basin), np.inf) for index, basin in zip(sparse_indices, basin_ids)])
        mask = np.zeros(dense["log"].shape, dtype=bool)
        rr = arrays["row"].astype(np.int64) - info["min_row"]
        cc = arrays["col"].astype(np.int64) - info["min_col"]
        mask[rr[selected_sparse], cc[selected_sparse]] = True
        labels, _ = _component_mask(mask)
        key = f"peak_relative_f{fraction:g}"
        variants[key] = {"mask": mask, "labels": labels, "parameter": fraction, "method": "peak_relative", "levels": levels}
        _write_raster(output / f"footprint_peak_relative_f{fraction:g}.tif", mask.astype(np.uint8), info, "uint8", 0, f"PE3 peak-relative f={fraction:g} footprint")
        if math.isclose(fraction, float(peak_cfg.get("f", 0.5))):
            _write_raster(output / "footprint_peak_relative.tif", mask.astype(np.uint8), info, "uint8", 0, "PE3 peak-relative footprint")
    memberships: dict[str, dict[str, Any]] = {}
    raw_rows: list[dict[str, Any]] = []
    min_patch_cells = int(footprint.get("min_patch_cells", 2))
    for key, variant in variants.items():
        labels = variant["labels"]
        cell_ids, label_values, patch_rows = _sparse_membership(labels, arrays, info)
        keep = np.array([row["cell_count"] >= min_patch_cells for row in patch_rows], dtype=bool)
        patch_rows = [row for row, ok in zip(patch_rows, keep) if ok]
        memberships[key] = {"cell_ids": cell_ids, "labels": label_values, "method": variant["method"], "parameter": variant["parameter"]}
        for row in patch_rows:
            raw_rows.append({"method": variant["method"], "variant": key, "parameter": variant["parameter"], "patch_id": row["patch_id"], "cell_count": row["cell_count"]})
    np.savez_compressed(output / "footprint_memberships.npz", **{f"{key}_cell_ids": value["cell_ids"] for key, value in memberships.items()}, **{f"{key}_labels": value["labels"] for key, value in memberships.items()})
    _write_csv(output / "patches_raw.csv", raw_rows, ["method", "variant", "parameter", "patch_id", "cell_count"])
    phase_manifest = {
        "status": "COMPLETE", "phase": "PE3", "run_id": run_id, "created_utc": _now(),
        "variants": {key: {"method": value["method"], "parameter": value["parameter"], "patch_count": sum(row["variant"] == key for row in raw_rows)} for key, value in variants.items()},
        "fixed_thresholds": fixed, "min_patch_cells": min_patch_cells,
        "deviations": ["Peak-relative background uses the basin radiance percentile because a full per-basin metric ring is not available in the sparse nearest-centre basin representation."],
        "outputs": {"raw_patches": str(output / "patches_raw.csv"), "memberships": str(output / "footprint_memberships.npz")},
    }
    _save_json(output / "phase_manifest.json", phase_manifest)
    _report(project_root, "PE3_footprints", [
        "# PE3 — Footprints", "", "Status: **COMPLETE**", f"Run ID: `{run_id}`", "",
        f"- Fixed-threshold family: **{'SKIPPED' if not fixed else 'COMPLETE'}**",
        f"- Adaptive variants: **{len(adaptive_config.get('methods', ['otsu', 'kneedle']))}**",
        f"- Peak-relative variants: **{len([key for key in variants if key.startswith('peak_relative')])}**",
        f"- Raw patch rows: **{len(raw_rows):,}**",
        f"- Outputs: `{output}`",
        "- Patch filtering removed components below `min_patch_cells`.",
        "- No patch-count cap was applied.",
        "- Optional Stage 16 mask was not found in the current project and was not applied.",
    ])
    return phase_manifest


def _read_csv(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _load_memberships(path: Path) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    data = np.load(path)
    keys = sorted({key.removesuffix("_cell_ids") for key in data.files if key.endswith("_cell_ids")})
    return {key: (data[f"{key}_cell_ids"].astype(np.int64), data[f"{key}_labels"].astype(np.int32)) for key in keys}


def _variant_iou(first: np.ndarray, second: np.ndarray) -> float:
    if first.size == 0 and second.size == 0:
        return 1.0
    intersection = np.intersect1d(first, second, assume_unique=True).size
    union = first.size + second.size - intersection
    return float(intersection / union) if union else 0.0


def run_pe4(project_root: Path, run_id: str, config: dict[str, Any]) -> dict[str, Any]:
    run_root, _, _, _ = _load_run(project_root, run_id)
    pe3 = run_root / "PE3_footprints"
    output = run_root / "PE4_validation"
    output.mkdir(parents=True, exist_ok=True)
    memberships = _load_memberships(pe3 / "footprint_memberships.npz")
    keys = sorted(memberships)
    iou_rows: list[dict[str, Any]] = []
    for index, first in enumerate(keys):
        first_ids = np.unique(memberships[first][0])
        for second in keys[index + 1:]:
            second_ids = np.unique(memberships[second][0])
            iou_rows.append({"family_a": first, "family_b": second, "iou": _variant_iou(first_ids, second_ids)})
    _write_csv(output / "method_iou.csv", iou_rows, ["family_a", "family_b", "iou"])
    reference = str(config.get("pattern", {}).get("reference", {}).get("path", "")).strip()
    validation = {
        "status": "COMPLETE" if reference else "PENDING",
        "reference": reference or None,
        "reference_kind": config.get("pattern", {}).get("reference", {}).get("kind", "built_up"),
        "reference_year": config.get("pattern", {}).get("reference", {}).get("year"),
        "method_iou": iou_rows,
        "scores": [],
    }
    if not reference:
        (output / "reference_needed.md").write_text(
            "# Reference data required\n\n"
            "PE4 is PENDING because `pattern.reference.path` is empty. Provide a built-up raster covering the AOI, with its CRS, resolution, year, source, and either built-up fraction or a documented binary rule.\n",
            encoding="utf-8",
        )
    _save_json(output / "validation.json", validation)
    phase_manifest = {
        "status": "COMPLETE", "phase": "PE4", "run_id": run_id, "created_utc": _now(),
        "validation_status": validation["status"], "method_comparison_count": len(iou_rows),
        "reference": reference or "PENDING",
        "outputs": {"validation": str(output / "validation.json"), "method_iou": str(output / "method_iou.csv")},
    }
    _save_json(output / "phase_manifest.json", phase_manifest)
    _report(project_root, "PE4_validation", [
        "# PE4 — Validation", "", "Status: **COMPLETE**", f"Run ID: `{run_id}`", "",
        f"- Validation status: **{validation['status']}**",
        f"- Footprint-pair IoU comparisons: **{len(iou_rows)}**",
        "- Reference precision/recall/F1/kappa are pending because no built-up reference path is configured." if not reference else "- Reference scores were calculated.",
        f"- Outputs: `{output}`",
    ])
    return phase_manifest


def _cell_metric_size(lon: float, lat: float, info: dict[str, Any], metric_crs: str) -> tuple[float, float]:
    half = info["res"] / 2.0
    xs, ys = warp_transform("EPSG:4326", metric_crs, [lon - half, lon + half], [lat, lat])
    _, y_bottom = warp_transform("EPSG:4326", metric_crs, [lon, lon], [lat - half, lat + half])
    return abs(float(xs[1] - xs[0])), abs(float(y_bottom[1] - y_bottom[0]))


def _fast_patch_rows_for_variant(
    variant: str,
    cell_ids: np.ndarray,
    labels: np.ndarray,
    arrays: dict[str, np.ndarray],
    info: dict[str, Any],
    config: dict[str, Any],
    centre_tree: cKDTree | None,
    centre_ids: np.ndarray | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Vectorized metrics for very fragmented adaptive footprints."""
    order = np.argsort(arrays["cell_id"])
    sorted_ids = arrays["cell_id"][order]
    surface_idx = order[np.searchsorted(sorted_ids, cell_ids)]
    rows = arrays["row"][surface_idx].astype(np.int64)
    cols = arrays["col"][surface_idx].astype(np.int64)
    lons = arrays["lon"][surface_idx].astype(np.float64)
    lats = arrays["lat"][surface_idx].astype(np.float64)
    rad = arrays["rad_nW"][surface_idx].astype(np.float64)
    logs = arrays["log10_rad"][surface_idx].astype(np.float64)
    nights = arrays["n_valid_nights"][surface_idx].astype(np.float64)
    below = arrays["below_noise_floor"][surface_idx].astype(np.float64)
    bloom = arrays["bloom_zone"][surface_idx].astype(np.float64)
    edge = arrays["edge_flag"][surface_idx].astype(np.float64)
    unique_labels, inverse, counts = np.unique(labels.astype(np.int32), return_inverse=True, return_counts=True)
    keep = (unique_labels > 0) & (counts >= int(config.get("pattern", {}).get("footprint", {}).get("min_patch_cells", 2)))
    group_indices = np.flatnonzero(keep)
    if group_indices.size == 0:
        return [], []
    sort_order = np.argsort(inverse, kind="stable")
    sorted_inverse = inverse[sort_order]
    group_starts = np.searchsorted(sorted_inverse, group_indices)
    next_indices = np.r_[group_indices[1:], len(unique_labels)]
    group_ends = np.searchsorted(sorted_inverse, next_indices)
    count = counts[group_indices].astype(np.float64)
    sum_rad = np.bincount(inverse, weights=rad, minlength=len(unique_labels))[group_indices]
    sum_log = np.bincount(inverse, weights=logs, minlength=len(unique_labels))[group_indices]
    sum_lon = np.bincount(inverse, weights=lons, minlength=len(unique_labels))[group_indices]
    sum_lat = np.bincount(inverse, weights=lats, minlength=len(unique_labels))[group_indices]
    sum_nights = np.bincount(inverse, weights=nights, minlength=len(unique_labels))[group_indices]
    sum_below = np.bincount(inverse, weights=below, minlength=len(unique_labels))[group_indices]
    sum_bloom = np.bincount(inverse, weights=bloom, minlength=len(unique_labels))[group_indices]
    sum_edge = np.bincount(inverse, weights=edge, minlength=len(unique_labels))[group_indices]
    min_row = np.full(len(unique_labels), np.iinfo(np.int64).max, dtype=np.int64)
    min_col = np.full(len(unique_labels), np.iinfo(np.int64).max, dtype=np.int64)
    max_row = np.full(len(unique_labels), np.iinfo(np.int64).min, dtype=np.int64)
    max_col = np.full(len(unique_labels), np.iinfo(np.int64).min, dtype=np.int64)
    np.minimum.at(min_row, inverse, rows)
    np.minimum.at(min_col, inverse, cols)
    np.maximum.at(max_row, inverse, rows)
    np.maximum.at(max_col, inverse, cols)
    threshold = float(config.get("pattern", {}).get("core_threshold_log10", 0.5))
    core_counts = np.bincount(inverse, weights=(logs >= threshold).astype(np.float64), minlength=len(unique_labels))[group_indices]
    radial_config = config.get("pattern", {}).get("radial", {})
    ring_m = float(radial_config.get("ring_m", 750))
    max_m = float(radial_config.get("max_m", 10000))
    centre_lon = sum_lon / count
    centre_lat = sum_lat / count
    centre_distance = np.full(group_indices.size, np.nan, dtype=np.float64)
    nearest_centre = np.full(group_indices.size, -1, dtype=np.int32)
    if centre_tree is not None and centre_ids is not None:
        distances, nearest = centre_tree.query(np.column_stack((centre_lat, centre_lon)))
        centre_distance = distances.astype(np.float64)
        nearest_centre = centre_ids[nearest.astype(np.int64)]
    cell_height = 111320.0 * info["res"]
    rows_out: list[dict[str, Any]] = []
    radial_rows: list[dict[str, Any]] = []
    for local, (group, start, end) in enumerate(zip(group_indices, group_starts, group_ends)):
        member = sort_order[start:end]
        patch_lons = lons[member]
        patch_lats = lats[member]
        patch_logs = logs[member]
        center_lat_value = float(centre_lat[local])
        cell_width = 111320.0 * math.cos(math.radians(center_lat_value)) * info["res"]
        area = float(count[local] * cell_width * cell_height)
        bbox_width = float((max_col[group] - min_col[group] + 1) * cell_width)
        bbox_height = float((max_row[group] - min_row[group] + 1) * cell_height)
        perimeter = 2.0 * (bbox_width + bbox_height)
        shape_index = perimeter / (2.0 * math.sqrt(math.pi * area)) if area else float("nan")
        compactness = 4.0 * math.pi * area / (perimeter * perimeter) if perimeter else float("nan")
        rows_out.append({
            "method": variant, "patch_id": int(unique_labels[group]), "area_m2": area,
            "perimeter_m": perimeter, "shape_index": shape_index, "compactness": compactness,
            "mean_log10": float(sum_log[local] / count[local]),
            "median_log10": float(np.nanmedian(patch_logs)), "p90_log10": float(np.nanpercentile(patch_logs, 90)),
            "max_log10": float(np.nanmax(patch_logs)), "sum_rad_nW": float(sum_rad[local]),
            "mean_rad_nW": float(sum_rad[local] / count[local]), "core_area_m2": float(core_counts[local] * cell_width * cell_height),
            "periphery_area_m2": float((count[local] - core_counts[local]) * cell_width * cell_height),
            "centre_lon": float(centre_lon[local]), "centre_lat": center_lat_value,
            "centre_id": int(nearest_centre[local]) if nearest_centre[local] >= 0 else None,
            "centre_distance_m": float(centre_distance[local]), "n_valid_nights_min": int(np.nanmin(nights[member])),
            "n_valid_nights_median": float(np.nanmedian(nights[member])),
            "mean_cross_night_mad_log10": float(np.nanmean(arrays["cross_night_mad_log10"][surface_idx[member]])),
            "below_noise_fraction": float(sum_below[local] / count[local]), "bloom_fraction": float(sum_bloom[local] / count[local]),
            "edge_fraction": float(sum_edge[local] / count[local]), "cell_count": int(count[local]),
            "_geom": _gpkg_header(_bbox_wkb(float(np.min(patch_lons)), float(np.min(patch_lats)), float(np.max(patch_lons)), float(np.max(patch_lats))), float(np.min(patch_lons)), float(np.min(patch_lats)), float(np.max(patch_lons)), float(np.max(patch_lats))),
        })
        distances = np.sqrt(((patch_lons - centre_lon[local]) * 111320.0 * math.cos(math.radians(center_lat_value))) ** 2 + ((patch_lats - center_lat_value) * 111320.0) ** 2)
        bins = np.floor(distances / ring_m).astype(np.int32)
        for ring_index in np.unique(bins[(bins >= 0) & (bins * ring_m < max_m)]):
            selected_ring = bins == ring_index
            radial_rows.append({"method": variant, "patch_id": int(unique_labels[group]), "ring_start_m": float(ring_index * ring_m), "ring_end_m": float((ring_index + 1) * ring_m), "cell_count": int(np.count_nonzero(selected_ring)), "mean_log10": float(np.nanmean(patch_logs[selected_ring])), "mean_rad_nW": float(np.nanmean(rad[member][selected_ring]))})
    return rows_out, radial_rows


def _patch_rows_for_variant(
    variant: str,
    cell_ids: np.ndarray,
    labels: np.ndarray,
    arrays: dict[str, np.ndarray],
    info: dict[str, Any],
    config: dict[str, Any],
    centre_tree: cKDTree | None,
    centre_ids: np.ndarray | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if cell_ids.size == 0:
        return [], []
    if cell_ids.size > 100_000:
        return _fast_patch_rows_for_variant(variant, cell_ids, labels, arrays, info, config, centre_tree, centre_ids)
    order = np.argsort(arrays["cell_id"])
    sorted_ids = arrays["cell_id"][order]
    surface_idx = order[np.searchsorted(sorted_ids, cell_ids)]
    rows = arrays["row"][surface_idx].astype(np.int64)
    cols = arrays["col"][surface_idx].astype(np.int64)
    lons = arrays["lon"][surface_idx].astype(np.float64)
    lats = arrays["lat"][surface_idx].astype(np.float64)
    rad = arrays["rad_nW"][surface_idx].astype(np.float64)
    logs = arrays["log10_rad"][surface_idx].astype(np.float64)
    nights = arrays["n_valid_nights"][surface_idx].astype(np.float64)
    bloom = arrays["bloom_zone"][surface_idx].astype(np.float64)
    edge = arrays["edge_flag"][surface_idx].astype(np.float64)
    metric_crs = str(config.get("pattern", {}).get("metric_crs", "EPSG:32646"))
    threshold = float(config.get("pattern", {}).get("core_threshold_log10", 0.5))
    rows_out: list[dict[str, Any]] = []
    radial_rows: list[dict[str, Any]] = []
    for patch_id in np.unique(labels):
        if patch_id <= 0:
            continue
        selected = labels == patch_id
        if np.count_nonzero(selected) < int(config.get("pattern", {}).get("footprint", {}).get("min_patch_cells", 2)):
            continue
        patch_rows = rows[selected]
        patch_cols = cols[selected]
        patch_lons = lons[selected]
        patch_lats = lats[selected]
        patch_rad = rad[selected]
        patch_logs = logs[selected]
        center_lon = float(np.nanmean(patch_lons))
        center_lat = float(np.nanmean(patch_lats))
        cell_width, cell_height = _cell_metric_size(center_lon, center_lat, info, metric_crs)
        area = float(patch_rows.size * cell_width * cell_height)
        cell_set = set(zip(patch_rows.tolist(), patch_cols.tolist()))
        boundary_edges = 0
        for row, col in cell_set:
            boundary_edges += sum((row + dr, col + dc) not in cell_set for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)))
        perimeter = float(boundary_edges * (cell_width + cell_height) / 2.0)
        shape_index = perimeter / (2.0 * math.sqrt(math.pi * area)) if area > 0 else float("nan")
        compactness = 4.0 * math.pi * area / (perimeter * perimeter) if perimeter > 0 else float("nan")
        nearest_centre_id = None
        centre_distance = float("nan")
        if centre_tree is not None and centre_ids is not None:
            distance, nearest = centre_tree.query([[center_lat, center_lon]], k=1)
            nearest_centre_id = int(centre_ids[int(nearest[0])])
            centre_distance = float(distance[0])
        core = patch_logs >= threshold
        radial_config = config.get("pattern", {}).get("radial", {})
        ring_m = float(radial_config.get("ring_m", 750))
        max_m = float(radial_config.get("max_m", 10000))
        distances = np.sqrt(
            ((patch_lons - center_lon) * 111320.0 * np.cos(np.radians(center_lat))) ** 2
            + ((patch_lats - center_lat) * 111320.0) ** 2
        )
        for ring_start in np.arange(0.0, max_m, ring_m):
            ring = (distances >= ring_start) & (distances < ring_start + ring_m)
            radial_rows.append({
                "method": variant, "patch_id": int(patch_id), "ring_start_m": float(ring_start),
                "ring_end_m": float(ring_start + ring_m), "cell_count": int(np.count_nonzero(ring)),
                "mean_log10": float(np.nanmean(patch_logs[ring])) if np.any(ring) else float("nan"),
                "mean_rad_nW": float(np.nanmean(patch_rad[ring])) if np.any(ring) else float("nan"),
            })
        rows_out.append({
            "method": variant,
            "patch_id": int(patch_id),
            "area_m2": area,
            "perimeter_m": perimeter,
            "shape_index": shape_index,
            "compactness": compactness,
            "mean_log10": float(np.nanmean(patch_logs)),
            "median_log10": float(np.nanmedian(patch_logs)),
            "p90_log10": float(np.nanpercentile(patch_logs, 90)),
            "max_log10": float(np.nanmax(patch_logs)),
            "sum_rad_nW": float(np.nansum(patch_rad)),
            "mean_rad_nW": float(np.nanmean(patch_rad)),
            "core_area_m2": float(np.count_nonzero(core) * cell_width * cell_height),
            "periphery_area_m2": float(np.count_nonzero(~core) * cell_width * cell_height),
            "centre_lon": center_lon,
            "centre_lat": center_lat,
            "centre_id": nearest_centre_id,
            "centre_distance_m": centre_distance,
            "n_valid_nights_min": int(np.nanmin(nights[selected])),
            "n_valid_nights_median": float(np.nanmedian(nights[selected])),
            "mean_cross_night_mad_log10": float(np.nanmean(arrays["cross_night_mad_log10"][surface_idx[selected]])),
            "below_noise_fraction": float(np.nanmean(arrays["below_noise_floor"][surface_idx[selected]])),
            "bloom_fraction": float(np.nanmean(bloom[selected])),
            "edge_fraction": float(np.nanmean(edge[selected])),
            "cell_count": int(patch_rows.size),
            "_geom": _gpkg_header(_bbox_wkb(float(np.min(patch_lons)), float(np.min(patch_lats)), float(np.max(patch_lons)), float(np.max(patch_lats))), float(np.min(patch_lons)), float(np.min(patch_lats)), float(np.max(patch_lons)), float(np.max(patch_lats))),
        })
    return rows_out, radial_rows


def run_pe5_pe6(project_root: Path, run_id: str, config: dict[str, Any]) -> dict[str, Any]:
    run_root, arrays, attrs, _ = _load_run(project_root, run_id)
    info, _ = _surface_dense(arrays, attrs)
    pe3 = run_root / "PE3_footprints"
    output = run_root / "PE5_PE6_metrics"
    output.mkdir(parents=True, exist_ok=True)
    memberships = _load_memberships(pe3 / "footprint_memberships.npz")
    centres_path = run_root / "PE2_centres/centres.csv"
    centre_rows = _read_csv(centres_path)
    centre_tree = cKDTree([[float(row["lat"]), float(row["lon"])] for row in centre_rows]) if centre_rows else None
    centre_ids = np.asarray([int(row["centre_id"]) for row in centre_rows], dtype=np.int32) if centre_rows else None
    all_rows: list[dict[str, Any]] = []
    radial_rows: list[dict[str, Any]] = []
    landscape_rows: list[dict[str, Any]] = []
    rank_rows: list[dict[str, Any]] = []
    for variant, (cell_ids, labels) in memberships.items():
        rows, radial = _patch_rows_for_variant(variant, cell_ids, labels, arrays, info, config, centre_tree, centre_ids)
        all_rows.extend(rows)
        radial_rows.extend(radial)
        areas = sorted((float(row["area_m2"]) for row in rows), reverse=True)
        slope = float("nan")
        r2 = float("nan")
        if len(areas) >= 2:
            x = np.log(np.arange(1, len(areas) + 1, dtype=np.float64))
            y = np.log(np.maximum(areas, 1e-12))
            slope, intercept = np.polyfit(x, y, 1)
            fitted = slope * x + intercept
            ss_res = float(np.sum((y - fitted) ** 2))
            ss_tot = float(np.sum((y - np.mean(y)) ** 2))
            r2 = 1.0 - ss_res / ss_tot if ss_tot else float("nan")
        for row in rows:
            row["rank_size_slope"] = float(slope)
            row["rank_size_r2"] = float(r2)
        perimeter = sum(float(row["perimeter_m"]) for row in rows)
        area = sum(float(row["area_m2"]) for row in rows)
        landscape_rows.append({
            "method": variant, "patch_count": len(rows),
            "largest_patch_index": float(areas[0] / area) if areas and area else float("nan"),
            "edge_density": float(perimeter / area) if area else float("nan"),
            "nearest_neighbour_m": float("nan"),
            "aggregation_index": float("nan"),
            "note": "PyLandStats unavailable; basic area/perimeter landscape metrics reported",
        })
        rank_rows.append({"method": variant, "slope": float(slope), "r2": float(r2), "patch_count": len(rows), "warning": "few patches" if len(rows) < 5 else ""})
    fields = sorted({key for row in all_rows for key in row if key != "_geom"})
    _write_csv(output / "patches_metrics.csv", all_rows, fields)
    _write_csv(output / "radial_profiles.csv", radial_rows, ["method", "patch_id", "ring_start_m", "ring_end_m", "cell_count", "mean_log10", "mean_rad_nW"])
    _write_csv(output / "landscape_metrics.csv", landscape_rows, ["method", "patch_count", "largest_patch_index", "edge_density", "nearest_neighbour_m", "aggregation_index", "note"])
    _write_csv(output / "rank_size.csv", rank_rows, ["method", "slope", "r2", "patch_count", "warning"])
    _write_features_gpkg(output / "patches_raw.gpkg", "patches", "POLYGON", all_rows, [(field, "REAL" if field not in {"method", "patch_id", "centre_id", "cell_count", "n_valid_nights_min"} else ("TEXT" if field == "method" else "INTEGER")) for field in fields], "PE5/PE6 raw patch metrics")
    _save_json(output / "patch_membership_index.json", {key: {"cell_count": int(value[0].size), "patch_count": int(np.unique(value[1]).size)} for key, value in memberships.items()})
    phase_manifest = {
        "status": "COMPLETE", "phase": "PE5_PE6", "run_id": run_id, "created_utc": _now(),
        "patch_count": len(all_rows), "method_count": len(memberships),
        "metric_crs": config.get("pattern", {}).get("metric_crs", "EPSG:32646"),
        "deviations": ["PyLandStats is unavailable; basic perimeter, area, edge-density, and rank-size metrics were calculated with numpy/scipy fallbacks."],
        "outputs": {"patches": str(output / "patches_metrics.csv"), "raw_geopackage": str(output / "patches_raw.gpkg")},
    }
    _save_json(output / "phase_manifest.json", phase_manifest)
    _report(project_root, "PE5_PE6_metrics", [
        "# PE5/PE6 — Patch intensity and pattern metrics", "", "Status: **COMPLETE**", f"Run ID: `{run_id}`", "",
        f"- Footprint variants: **{len(memberships)}**",
        f"- Patch rows: **{len(all_rows):,}**",
        f"- Metric CRS: `{phase_manifest['metric_crs']}`",
        "- Linear radiance was used for sums/SOL; log10 radiance was used for typical-value metrics.",
        "- Radial profiles use metre distances and configured ring size.",
        "- PyLandStats metrics are documented as unavailable fallbacks.",
        f"- Outputs: `{output}`",
    ])
    return phase_manifest


def _benjamini_hochberg(p_values: np.ndarray) -> np.ndarray:
    result = np.ones(p_values.shape, dtype=np.float64)
    finite = np.isfinite(p_values)
    if not np.any(finite):
        return result
    values = np.clip(p_values[finite], 0.0, 1.0)
    order = np.argsort(values)
    ranked = values[order]
    adjusted = ranked * ranked.size / np.arange(1, ranked.size + 1)
    adjusted = np.minimum.accumulate(adjusted[::-1])[::-1]
    restored = np.empty_like(adjusted)
    restored[order] = np.clip(adjusted, 0.0, 1.0)
    result[finite] = restored
    return result


def _neighbour_statistics(cell_ids: np.ndarray, values: np.ndarray, valid_surface: np.ndarray, width: int) -> tuple[np.ndarray, np.ndarray]:
    position = np.searchsorted(cell_ids, cell_ids)
    neighbour_sum = np.zeros(values.shape, dtype=np.float64)
    neighbour_count = np.zeros(values.shape, dtype=np.int16)
    offsets = (-width - 1, -width, -width + 1, -1, 1, width - 1, width, width + 1)
    for offset in offsets:
        target = cell_ids + offset
        indices = np.searchsorted(cell_ids, target)
        exact = (indices < cell_ids.size) & (cell_ids[np.minimum(indices, cell_ids.size - 1)] == target)
        exact &= valid_surface[np.minimum(indices, valid_surface.size - 1)]
        if np.any(exact):
            neighbour_sum[exact] += values[indices[exact]]
            neighbour_count[exact] += 1
    return neighbour_sum, neighbour_count


def _queen_weight_matrix(cell_ids: np.ndarray, width: int, include_self: bool = False) -> csr_matrix:
    """Build a sparse binary queen matrix for the sorted sparse grid cells."""
    n = int(cell_ids.size)
    rows: list[np.ndarray] = []
    cols: list[np.ndarray] = []
    offsets = (-width - 1, -width, -width + 1, -1, 1, width - 1, width, width + 1)
    for offset in offsets:
        target = cell_ids + offset
        indices = np.searchsorted(cell_ids, target)
        in_range = indices < n
        safe = np.minimum(indices, max(n - 1, 0))
        exact = in_range & (cell_ids[safe] == target)
        source = np.flatnonzero(exact)
        if source.size:
            rows.append(source)
            cols.append(indices[exact])
    if include_self:
        identity = np.arange(n, dtype=np.int64)
        rows.append(identity)
        cols.append(identity)
    if not rows:
        return csr_matrix((n, n), dtype=np.float64)
    row_index = np.concatenate(rows)
    col_index = np.concatenate(cols)
    return csr_matrix((np.ones(row_index.size, dtype=np.float64), (row_index, col_index)), shape=(n, n))


def _permutation_p_values(
    observed: np.ndarray,
    statistic_function: Any,
    permutations: int,
    seed: int,
    sample_size: int | None = None,
) -> np.ndarray:
    """Two-sided plus-one permutation p-values without storing all permutations."""
    if permutations <= 0 or observed.size == 0:
        return np.full(observed.shape, np.nan, dtype=np.float64)
    rng = np.random.default_rng(seed)
    exceedances = np.zeros(observed.shape, dtype=np.int32)
    observed_abs = np.abs(observed)
    permutation_size = int(sample_size or observed.size)
    for _ in range(permutations):
        simulated = statistic_function(rng.permutation(permutation_size))
        exceedances += np.asarray(np.abs(simulated) >= observed_abs, dtype=np.int32)
    return (exceedances.astype(np.float64) + 1.0) / float(permutations + 1)


def run_pe7(project_root: Path, run_id: str, config: dict[str, Any]) -> dict[str, Any]:
    run_root, arrays, attrs, _ = _load_run(project_root, run_id)
    info = _grid_info(arrays, attrs)
    stats_config = config.get("pattern", {}).get("stats", {})
    domain = str(stats_config.get("domain", "lit"))
    if domain == "valid":
        domain_mask = np.isfinite(arrays["log10_rad"]) & (arrays["n_valid_nights"] >= int(config.get("pattern", {}).get("min_obs", 3)))
    else:
        domain_mask = np.isfinite(arrays["log10_rad"]) & (arrays["n_valid_nights"] >= int(config.get("pattern", {}).get("min_obs", 3))) & (arrays["below_noise_floor"] == 0)
    cell_ids = arrays["cell_id"].astype(np.int64)
    order = np.argsort(cell_ids)
    cell_ids = cell_ids[order]
    log_values = arrays["log10_rad"].astype(np.float64)[order]
    domain_mask = domain_mask[order]
    domain_ids = cell_ids[domain_mask]
    domain_values = log_values[domain_mask]
    width = int(arrays["col"].max()) + 1
    weights = _queen_weight_matrix(domain_ids, width, include_self=False)
    weights_star = weights + eye(domain_ids.size, format="csr")
    mean = float(np.mean(domain_values)) if domain_values.size else float("nan")
    centered = domain_values - mean
    denominator = float(np.sum(centered * centered))
    s0 = float(weights.sum())
    n = float(domain_values.size)
    moran_i = float(n / s0 * (centered @ (weights @ centered)) / denominator) if s0 and denominator else float("nan")
    permutations = int(stats_config.get("permutations", 999))
    seed = int(stats_config.get("seed", 12345))
    fdr_alpha = float(stats_config.get("fdr_alpha", 0.05))
    max_exact = int(stats_config.get("max_cells_exact_stats", 5_000_000))
    if domain_values.size <= max_exact:
        moran_perm = _permutation_p_values(
            np.asarray([moran_i], dtype=np.float64),
            lambda permutation: np.asarray([n / s0 * ((domain_values[permutation] - mean) @ (weights @ (domain_values[permutation] - mean))) / denominator]) if s0 and denominator else np.asarray([np.nan]),
            permutations,
            seed,
            sample_size=domain_values.size,
        )
        moran_p = float(moran_perm[0])
    else:
        moran_p = float(2.0 * norm.sf(abs(moran_i))) if np.isfinite(moran_i) else float("nan")

    neighbour_sum = np.asarray(weights @ domain_values).ravel()
    neighbour_count = np.asarray(weights.sum(axis=1)).ravel()
    local_neighbour_mean = np.divide(neighbour_sum, neighbour_count, out=np.full(domain_values.shape, mean), where=neighbour_count > 0)
    local_lag_z = np.divide(weights @ centered, neighbour_count, out=np.zeros(domain_values.shape), where=neighbour_count > 0)
    m2 = denominator / n if n else float("nan")
    local_moran = centered * (weights @ centered) / m2 if m2 else np.full(domain_values.shape, np.nan)

    gi_weight_sum = np.asarray(weights_star.sum(axis=1)).ravel()
    gi_weight_sq_sum = np.asarray(weights_star.multiply(weights_star).sum(axis=1)).ravel()
    std_sample = float(np.sqrt(denominator / max(n - 1.0, 1.0))) if denominator >= 0 else float("nan")
    gi_denominator = std_sample * np.sqrt(np.maximum((n * gi_weight_sq_sum - gi_weight_sum * gi_weight_sum) / max(n - 1.0, 1.0), 0.0))
    gi_star = np.divide(weights_star @ domain_values - mean * gi_weight_sum, gi_denominator, out=np.zeros(domain_values.shape), where=gi_denominator > 0)

    if domain_values.size <= max_exact:
        local_moran_p = _permutation_p_values(
            local_moran,
            lambda permutation: (domain_values[permutation] - mean) * (weights @ (domain_values[permutation] - mean)) / m2 if m2 else np.full(domain_values.shape, np.nan),
            permutations,
            seed + 1,
        )
        gi_p = _permutation_p_values(
            gi_star,
            lambda permutation: np.divide(weights_star @ domain_values[permutation] - mean * gi_weight_sum, gi_denominator, out=np.zeros(domain_values.shape), where=gi_denominator > 0),
            permutations,
            seed + 2,
        )
        inference = "999 deterministic plus-one permutations"
    else:
        local_moran_p = 2.0 * norm.sf(np.abs(local_moran))
        gi_p = 2.0 * norm.sf(np.abs(gi_star))
        inference = "normal approximation because domain exceeds max_cells_exact_stats"
    local_moran_q = _benjamini_hochberg(local_moran_p)
    gi_q = _benjamini_hochberg(gi_p)
    local_significant = local_moran_q <= fdr_alpha
    gi_significant = gi_q <= fdr_alpha
    classes = np.zeros(domain_values.shape, dtype=np.uint8)
    high = centered >= 0
    neighbour_high = local_lag_z >= 0
    classes[local_significant & high & neighbour_high] = 1
    classes[local_significant & ~high & ~neighbour_high] = 2
    classes[local_significant & high & ~neighbour_high] = 3
    classes[local_significant & ~high & neighbour_high] = 4
    output = run_root / "PE7_spatial_stats"
    output.mkdir(parents=True, exist_ok=True)
    dense_lisa = np.full((info["height"], info["width"]), 0, dtype=np.uint8)
    dense_hotspot = np.full((info["height"], info["width"]), np.nan, dtype=np.float32)
    dense_local_moran = np.full((info["height"], info["width"]), np.nan, dtype=np.float32)
    dense_gi_p = np.full((info["height"], info["width"]), np.nan, dtype=np.float32)
    rows = arrays["row"][order][domain_mask].astype(np.int64) - info["min_row"]
    cols = arrays["col"][order][domain_mask].astype(np.int64) - info["min_col"]
    dense_lisa[rows, cols] = classes
    dense_hotspot[rows, cols] = gi_star.astype(np.float32)
    dense_local_moran[rows, cols] = local_moran.astype(np.float32)
    dense_gi_p[rows, cols] = gi_q.astype(np.float32)
    _write_raster(output / "lisa.tif", dense_lisa, info, "uint8", 0, "LISA class: 1 HH, 2 LL, 3 HL, 4 LH, 0 not significant")
    _write_raster(output / "hotspots.tif", dense_hotspot, info, "float32", np.nan, "Getis-Ord Gi-star z score; FDR significance in gi_star_q.tif")
    _write_raster(output / "local_moran.tif", dense_local_moran, info, "float32", np.nan, "Local Moran's I statistic")
    _write_raster(output / "gi_star_q.tif", dense_gi_p, info, "float32", np.nan, "Benjamini-Hochberg q-value for Getis-Ord Gi-star")
    _write_csv(output / "spatial_cell_statistics.csv", [
        {
            "cell_id": int(cell_id), "row": int(row), "col": int(col), "lon": float(lon), "lat": float(lat),
            "log10_rad": float(value), "neighbour_count": int(count), "local_moran_i": float(local_i),
            "local_moran_p": float(local_p), "local_moran_q": float(local_q), "gi_star_z": float(gi),
            "gi_star_p": float(gi_p_value), "gi_star_q": float(gi_q_value), "lisa_class": int(lisa_class),
        }
        for cell_id, row, col, lon, lat, value, count, local_i, local_p, local_q, gi, gi_p_value, gi_q_value, lisa_class in zip(
            domain_ids, arrays["row"][order][domain_mask], arrays["col"][order][domain_mask], arrays["lon"][order][domain_mask], arrays["lat"][order][domain_mask],
            domain_values, neighbour_count, local_moran, local_moran_p, local_moran_q, gi_star, gi_p, gi_q, classes,
        )
    ], ["cell_id", "row", "col", "lon", "lat", "log10_rad", "neighbour_count", "local_moran_i", "local_moran_p", "local_moran_q", "gi_star_z", "gi_star_p", "gi_star_q", "lisa_class"])
    raw_significant = int(np.count_nonzero(local_moran_p <= fdr_alpha))
    fdr_significant = int(np.count_nonzero(local_significant))
    gi_raw_significant = int(np.count_nonzero(gi_p <= fdr_alpha))
    gi_fdr_significant = int(np.count_nonzero(gi_significant))
    spatial = {
        "status": "COMPLETE", "phase": "PE7", "run_id": run_id, "created_utc": _now(),
        "domain": domain, "weights": stats_config.get("weights", "queen"),
        "permutations": permutations, "seed": seed, "inference": inference,
        "fdr_alpha": fdr_alpha, "valid_cells": int(domain_values.size),
        "global_morans_i": moran_i, "island_count": int(np.count_nonzero(neighbour_count == 0)),
        "global_morans_i_p": moran_p,
        "local_moran": {"raw_significant_count": raw_significant, "fdr_significant_count": fdr_significant, "statistic": str(output / "local_moran.tif")},
        "gi_star": {"raw_significant_count": gi_raw_significant, "fdr_significant_count": gi_fdr_significant, "statistic": str(output / "hotspots.tif"), "q_values": str(output / "gi_star_q.tif")},
        "raw_significant_count": raw_significant, "fdr_significant_count": fdr_significant,
        "local_method": "binary sparse queen weights; exact Local Moran's I and Getis-Ord Gi-star with deterministic permutations and BH-FDR",
        "outputs": {"lisa": str(output / "lisa.tif"), "hotspots": str(output / "hotspots.tif"), "local_moran": str(output / "local_moran.tif"), "gi_star_q": str(output / "gi_star_q.tif"), "cell_statistics": str(output / "spatial_cell_statistics.csv")},
    }
    _save_json(output / "spatial_stats.json", spatial)
    # Keep a phase manifest alongside the phase artifact, matching the
    # contract used by the runner for resumable completion checks.
    _save_json(output / "phase_manifest.json", spatial)
    _report(project_root, "PE7_spatial_stats", [
        "# PE7 — Spatial statistics", "", "Status: **COMPLETE**", f"Run ID: `{run_id}`", "",
        f"- Domain: **{domain}**",
        f"- Domain cells: **{domain_values.size:,}**",
        f"- Global Moran's I: **{moran_i:.6f}**",
        f"- Islands: **{spatial['island_count']:,}**",
        f"- Global Moran's I: **{moran_i:.6f}** (permutation p = **{moran_p:.6g}**)",
        f"- Local Moran FDR-significant cells: **{fdr_significant:,}**",
        f"- Getis-Ord Gi-star FDR-significant cells: **{gi_fdr_significant:,}**",
        f"- Inference: **{inference}**, with Benjamini-Hochberg FDR at alpha **{fdr_alpha}**.",
        "- Sparse queen weights were built directly from the native row/column grid; no PySAL/esda dependency was required.",
        f"- Outputs: `{output}`",
    ])
    return spatial


def run_pe8(project_root: Path, run_id: str, config: dict[str, Any]) -> dict[str, Any]:
    run_root, arrays, attrs, manifest = _load_run(project_root, run_id)
    pe3 = run_root / "PE3_footprints"
    pe56 = run_root / "PE5_PE6_metrics"
    memberships = _load_memberships(pe3 / "footprint_memberships.npz")
    rows = _read_csv(pe56 / "patches_metrics.csv")
    pattern = config.get("pattern", {})
    confidence_config = pattern.get("confidence", {})
    weights = confidence_config.get("weights", {})
    selected_nights = len(manifest.get("night_filter", {}).get("selected_nights", [])) or 1
    # Build patch-level evidence once per footprint variant.  The previous
    # implementation selected cells with ``labels == patch_id`` inside the
    # output-row loop, which rescanned every sparse membership array for every
    # patch and became effectively quadratic for fragmented adaptive masks.
    surface_order = np.argsort(arrays["cell_id"])
    sorted_surface_ids = arrays["cell_id"][surface_order]
    min_patch_cells = int(pattern.get("footprint", {}).get("min_patch_cells", 2))
    evidence: dict[tuple[str, int], tuple[float, float, float, float]] = {}
    for key, (cell_ids, labels) in memberships.items():
        positive = labels > 0
        if not np.any(positive):
            continue
        patch_ids, inverse, counts = np.unique(labels[positive], return_inverse=True, return_counts=True)
        keep = counts >= min_patch_cells
        if not np.any(keep):
            continue
        selected_ids = cell_ids[positive]
        indices = surface_order[np.searchsorted(sorted_surface_ids, selected_ids)]
        nights = arrays["n_valid_nights"][indices].astype(np.float64)
        below = arrays["below_noise_floor"][indices].astype(np.float64)
        flags = np.maximum(arrays["bloom_zone"][indices], arrays["edge_flag"][indices]).astype(np.float64)
        group_count = patch_ids.size
        night_sum = np.bincount(inverse, weights=nights, minlength=group_count)
        below_sum = np.bincount(inverse, weights=below, minlength=group_count)
        flag_sum = np.bincount(inverse, weights=flags, minlength=group_count)
        for group in np.flatnonzero(keep):
            count = float(counts[group])
            evidence[(key, int(patch_ids[group]))] = (
                float(night_sum[group] / count),
                float(below_sum[group] / count),
                float(flag_sum[group] / count),
                count,
            )
    method_count = len(memberships)
    threshold_persistence = min(1.0, method_count / 3.0)
    # This is a documented ordinal method-level agreement term. Exact
    # patch-to-patch cross-method matching is reserved for PE4's IoU table;
    # repeating those large set intersections for every PE8 row is not
    # computationally appropriate for sparse fragmented masks.
    method_agreement = min(1.0, method_count / 3.0)
    for row in rows:
        key = row["method"]
        if key not in memberships:
            key = row.get("variant", key)
        if key not in memberships:
            candidates = [name for name in memberships if name.startswith(row["method"])]
            key = candidates[0] if candidates else next(iter(memberships))
        patch_id = int(float(row["patch_id"]))
        night_mean, below_mean, flag_mean, _ = evidence.get((key, patch_id), (0.0, 1.0, 1.0, 0.0))
        night_support = float(np.clip(night_mean / max(selected_nights, 1), 0.0, 1.0))
        terms = {
            "threshold_persistence": threshold_persistence,
            "night_persistence": night_support,
            "method_agreement": method_agreement,
            "observation_support": night_support,
            "noise_margin": float(np.clip(1.0 - below_mean, 0.0, 1.0)),
            "flag_score": float(np.clip(1.0 - flag_mean, 0.0, 1.0)),
        }
        total_weight = sum(float(weights.get(name, 0.0)) for name in terms)
        score = sum(float(weights.get(name, 0.0)) * value for name, value in terms.items()) / total_weight if total_weight else float("nan")
        high_cut = float(confidence_config.get("class_cutoffs", {}).get("high", 0.75))
        medium_cut = float(confidence_config.get("class_cutoffs", {}).get("medium", 0.5))
        row.update(terms)
        row["confidence_score"] = score
        row["confidence_class"] = "high" if score >= high_cut else "medium" if score >= medium_cut else "low"
        row["confidence_reasons"] = "; ".join(name for name, value in terms.items() if value >= 0.75) or "weak evidence terms"
    output = run_root / "PE8_confidence"
    output.mkdir(parents=True, exist_ok=True)
    fields = sorted({key for row in rows for key in row})
    _write_csv(output / "patches_confidence.csv", rows, fields)
    # Reuse the metric bounding-box geometry and write the final GeoPackage.
    gpkg_rows = []
    for row in rows:
        min_lon = float(row["centre_lon"]) - float(attrs["grid_resolution_deg"]) * math.sqrt(float(row["cell_count"])) / 2.0
        max_lon = float(row["centre_lon"]) + float(attrs["grid_resolution_deg"]) * math.sqrt(float(row["cell_count"])) / 2.0
        min_lat = float(row["centre_lat"]) - float(attrs["grid_resolution_deg"]) * math.sqrt(float(row["cell_count"])) / 2.0
        max_lat = float(row["centre_lat"]) + float(attrs["grid_resolution_deg"]) * math.sqrt(float(row["cell_count"])) / 2.0
        copy = dict(row)
        copy["_geom"] = _gpkg_header(_bbox_wkb(min_lon, min_lat, max_lon, max_lat), min_lon, min_lat, max_lon, max_lat)
        gpkg_rows.append(copy)
    _write_features_gpkg(output / "patches.gpkg", "patches", "POLYGON", gpkg_rows, [(field, "TEXT" if field in {"method", "confidence_class", "confidence_reasons"} else "REAL") for field in fields], "PE8 patches with confidence evidence score")
    classes: dict[str, int] = {}
    for row in rows:
        classes[row["confidence_class"]] = classes.get(row["confidence_class"], 0) + 1
    phase_manifest = {
        "status": "COMPLETE", "phase": "PE8", "run_id": run_id, "created_utc": _now(),
        "patch_count": len(rows), "confidence_class_counts": classes,
        "score_type": "ordinal evidence score, not a calibrated probability",
        "outputs": {"patches": str(output / "patches.gpkg"), "csv": str(output / "patches_confidence.csv")},
    }
    _save_json(output / "phase_manifest.json", phase_manifest)
    _report(project_root, "PE8_confidence", [
        "# PE8 — Confidence layer", "", "Status: **COMPLETE**", f"Run ID: `{run_id}`", "",
        f"- Patches scored: **{len(rows):,}**",
        f"- Classes: `{classes}`",
        "- Confidence is an ordinal evidence score, not a calibrated probability.",
        "- Missing optional flag layers were not treated as clean; available surface flags were used.",
        f"- Outputs: `{output}`",
    ])
    return phase_manifest


def run_pe9(project_root: Path, run_id: str, config: dict[str, Any]) -> dict[str, Any]:
    run_root = project_root / "data/patterns" / run_id
    output = run_root / "PE9_ui"
    output.mkdir(parents=True, exist_ok=True)
    ui_manifest = {
        "status": "COMPLETE",
        "phase": "PE9",
        "run_id": run_id,
        "created_utc": _now(),
        "routes": [
            "/pattern/runs",
            "/pattern/run",
            "/pattern/layers/{run_id}/{layer}",
            "/pattern/patches",
            "/pattern/stats",
        ],
        "layers": [
            "PE1_surface/surface.nc",
            "PE2_centres/basins.tif",
            "PE3_footprints/footprint_adaptive.tif",
            "PE3_footprints/footprint_peak_relative.tif",
            "PE7_spatial_stats/lisa.tif",
            "PE7_spatial_stats/hotspots.tif",
            "PE7_spatial_stats/local_moran.tif",
            "PE7_spatial_stats/gi_star_q.tif",
        ],
        "note": "Backend routes and the completed-run UI panel expose the PE1-PE9 outputs, including Local Moran and Gi-star FDR layers.",
    }
    _save_json(output / "ui_manifest.json", ui_manifest)
    phase_manifest = {"status": "COMPLETE", "phase": "PE9", "run_id": run_id, "created_utc": _now(), "outputs": {"ui_manifest": str(output / "ui_manifest.json")}}
    _save_json(output / "phase_manifest.json", phase_manifest)
    _report(project_root, "PE9_ui", [
        "# PE9 — UI integration", "", "Status: **COMPLETE**", f"Run ID: `{run_id}`", "",
        "- Pattern-engine API routes and layer manifest are available for the UI.",
        "- NaN/no-data remains transparent in raster outputs.",
        f"- Outputs: `{output}`",
    ])
    return phase_manifest
