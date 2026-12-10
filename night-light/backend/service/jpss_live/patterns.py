"""Phase 7 thresholded pattern finding and hotspot outputs."""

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
import polars as pl
import rasterio
from netCDF4 import Dataset
from rasterio.transform import from_origin
from scipy import ndimage

from .config import satellite_names
from .storage import output_root as nas_output_root


class PatternError(RuntimeError):
    pass


def _analysis_satellites(config: dict[str, Any]) -> list[str]:
    return [str(value) for value in config["analysis_satellites"]] if config.get("analysis_satellites") else satellite_names(config)


def _composite(root: Path, config: dict[str, Any]) -> dict[str, np.ndarray]:
    path = nas_output_root(config) / "data/tables/range_composite.parquet"
    if not path.is_file():
        raise PatternError(f"Range composite is missing: {path}")
    frame = pl.read_parquet(path)
    if frame.height == 0:
        raise PatternError("Range composite is empty")
    return {name: frame.get_column(name).to_numpy() for name in ("cell_id", "lon", "lat", "rad_nW", "log10_rad", "n_valid_nights")}


def _grid_window(data: dict[str, np.ndarray], config: dict[str, Any]) -> tuple[np.ndarray, int, int, int, int, int]:
    res = float(config["grid"]["res_deg"])
    origin_lon = float(config["grid"]["origin_lon"])
    origin_lat = float(config["grid"]["origin_lat"])
    east = float(config["region_bbox"][2])
    width = int(math.ceil((east - origin_lon) / res))
    rows = data["cell_id"].astype(np.int64) // width
    cols = data["cell_id"].astype(np.int64) % width
    min_row = int(rows.min())
    max_row = int(rows.max())
    min_col = int(cols.min())
    max_col = int(cols.max())
    grid = np.full((max_row - min_row + 1, max_col - min_col + 1), np.nan, dtype=np.float32)
    grid[rows - min_row, cols - min_col] = data["log10_rad"].astype(np.float32)
    return grid, min_row, min_col, width, rows, cols


def _hotspot(grid: np.ndarray) -> np.ndarray:
    valid = np.isfinite(grid)
    if not np.any(valid):
        return np.full(grid.shape, np.nan, dtype=np.float32)
    kernel = np.ones((3, 3), dtype=np.float32)
    filled = np.where(valid, grid, 0.0).astype(np.float32)
    count = ndimage.convolve(valid.astype(np.float32), kernel, mode="constant", cval=0.0)
    total = ndimage.convolve(filled, kernel, mode="constant", cval=0.0)
    total_sq = ndimage.convolve(filled * filled, kernel, mode="constant", cval=0.0)
    mean = np.divide(total, count, out=np.zeros_like(total), where=count > 0)
    variance = np.maximum(np.divide(total_sq, count, out=np.zeros_like(total_sq), where=count > 0) - mean * mean, 0.0)
    result = np.full(grid.shape, np.nan, dtype=np.float32)
    result[valid] = np.divide(grid[valid] - mean[valid], np.sqrt(variance[valid]), out=np.zeros(np.count_nonzero(valid), dtype=np.float32), where=variance[valid] > 1e-12)
    return result


def _morans_i(grid: np.ndarray) -> float:
    valid = np.isfinite(grid)
    if np.count_nonzero(valid) < 2:
        return float("nan")
    values = np.where(valid, grid, 0.0)
    mean = float(np.nanmean(grid))
    deviations = np.where(valid, grid - mean, 0.0)
    weights = np.ones((3, 3), dtype=np.float32)
    weights[1, 1] = 0.0
    neighbour = ndimage.convolve(deviations, weights, mode="constant", cval=0.0)
    valid_neighbour = ndimage.convolve(valid.astype(np.float32), weights, mode="constant", cval=0.0)
    numerator = float(np.sum(deviations * neighbour))
    denominator = float(np.sum(deviations * deviations))
    s0 = float(np.sum(valid_neighbour))
    n = float(np.count_nonzero(valid))
    return n / s0 * numerator / denominator if s0 and denominator else float("nan")


def _wkb_bbox(minx: float, miny: float, maxx: float, maxy: float) -> bytes:
    ring = [(minx, miny), (minx, maxy), (maxx, maxy), (maxx, miny), (minx, miny)]
    wkb = struct.pack("<BI", 1, 3) + struct.pack("<I", 1) + struct.pack("<I", len(ring))
    wkb += b"".join(struct.pack("<dd", x, y) for x, y in ring)
    envelope = struct.pack("<4d", minx, maxx, miny, maxy)
    header = b"GP" + struct.pack("<BBI", 0, 0x11, 4326) + envelope
    return header + wkb


def _create_gpkg(path: Path, patches: list[dict[str, Any]]) -> None:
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
            CREATE TABLE patches (fid INTEGER PRIMARY KEY AUTOINCREMENT, geom BLOB NOT NULL, threshold REAL, patch_id INTEGER, area_m2 REAL, perimeter_m REAL, shape_index REAL, compactness REAL, mean_log10 REAL, median_log10 REAL, p90_log10 REAL, max_log10 REAL, sum_rad_nW REAL, core_area_m2 REAL, periphery_area_m2 REAL, centre_lon REAL, centre_lat REAL, nearest_neighbour_m REAL, local_maxima_count INTEGER, largest_patch_index REAL, edge_density REAL, rank_size_slope REAL);
            INSERT INTO gpkg_contents VALUES ('patches','features','patches','Thresholded night-light patches',datetime('now'),NULL,NULL,NULL,NULL,4326);
            INSERT INTO gpkg_geometry_columns VALUES ('patches','geom','POLYGON',4326,0,0);
            """
        )
        for patch in patches:
            connection.execute(
                "INSERT INTO patches (geom,threshold,patch_id,area_m2,perimeter_m,shape_index,compactness,mean_log10,median_log10,p90_log10,max_log10,sum_rad_nW,core_area_m2,periphery_area_m2,centre_lon,centre_lat,nearest_neighbour_m,local_maxima_count,largest_patch_index,edge_density,rank_size_slope) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (patch.pop("_geom"), patch.get("threshold"), patch.get("patch_id"), patch.get("area_m2"), patch.get("perimeter_m"), patch.get("shape_index"), patch.get("compactness"), patch.get("mean_log10"), patch.get("median_log10"), patch.get("p90_log10"), patch.get("max_log10"), patch.get("sum_rad_nW"), patch.get("core_area_m2"), patch.get("periphery_area_m2"), patch.get("centre_lon"), patch.get("centre_lat"), patch.get("nearest_neighbour_m"), patch.get("local_maxima_count"), patch.get("largest_patch_index"), patch.get("edge_density"), patch.get("rank_size_slope")),
            )
        connection.commit()
    finally:
        connection.close()


def _write_hotspot(path: Path, hotspot: np.ndarray, min_row: int, min_col: int, config: dict[str, Any]) -> None:
    res = float(config["grid"]["res_deg"])
    origin_lon = float(config["grid"]["origin_lon"])
    origin_lat = float(config["grid"]["origin_lat"])
    transform = from_origin(origin_lon + min_col * res, origin_lat - min_row * res, res, res)
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(path, "w", driver="GTiff", height=hotspot.shape[0], width=hotspot.shape[1], count=1, dtype="float32", crs=config["grid"]["crs"], transform=transform, nodata=np.nan, compress="deflate", tiled=True, blockxsize=256, blockysize=256) as raster:
        raster.write(hotspot.astype(np.float32), 1)
        raster.update_tags(units="local hotspot z-score", processing_date=datetime.now(timezone.utc).isoformat(), source="NOAA21 range composite", note="Neighbourhood z-score fallback for unavailable libpysal/esda")


def _patch_metrics(label: int, labels: np.ndarray, grid: np.ndarray, rad_grid: np.ndarray, threshold: float, config: dict[str, Any], patch_count: int) -> dict[str, Any]:
    rows, cols = np.where(labels == label)
    values = grid[rows, cols]
    radiance = rad_grid[rows, cols]
    res = float(config["grid"]["res_deg"])
    lat = float(np.nanmean(config["region_bbox"][1:]))
    metres_y = 111320.0 * res
    metres_x = 111320.0 * math.cos(math.radians(lat)) * res
    area = float(rows.size * metres_x * metres_y)
    patch_mask = labels == label
    neighbours = ndimage.convolve((patch_mask).astype(np.int8), np.ones((3, 3), dtype=np.int8), mode="constant", cval=0)
    exposed_edges = int(np.sum((patch_mask) & (ndimage.convolve(patch_mask.astype(np.int8), np.array([[0,1,0],[1,0,1],[0,1,0]], dtype=np.int8), mode="constant") < 4)))
    perimeter = exposed_edges * (metres_x + metres_y) / 2.0
    shape_index = perimeter / (2.0 * math.sqrt(math.pi * area)) if area else float("nan")
    compactness = 4.0 * math.pi * area / (perimeter * perimeter) if perimeter else float("nan")
    core = values >= float(config.get("core_threshold_log10", 0.5))
    core_area = float(np.count_nonzero(core) * metres_x * metres_y)
    min_row, max_row = int(rows.min()), int(rows.max())
    min_col, max_col = int(cols.min()), int(cols.max())
    lon0 = float(config["grid"]["origin_lon"]) + min_col * res
    lon1 = float(config["grid"]["origin_lon"]) + (max_col + 1) * res
    lat1 = float(config["grid"]["origin_lat"]) - min_row * res
    lat0 = float(config["grid"]["origin_lat"]) - (max_row + 1) * res
    center_lon = float(np.mean([lon0, lon1]))
    center_lat = float(np.mean([lat0, lat1]))
    return {
        "_geom": _wkb_bbox(lon0, lat0, lon1, lat1),
        "threshold": threshold, "patch_id": label, "area_m2": area, "perimeter_m": perimeter, "shape_index": shape_index, "compactness": compactness,
        "mean_log10": float(np.mean(values)), "median_log10": float(np.median(values)), "p90_log10": float(np.percentile(values, 90)), "max_log10": float(np.max(values)), "sum_rad_nW": float(np.sum(radiance)),
        "core_area_m2": core_area, "periphery_area_m2": area - core_area, "centre_lon": center_lon, "centre_lat": center_lat,
        "nearest_neighbour_m": float("nan"), "local_maxima_count": int(np.count_nonzero(values == ndimage.maximum_filter(grid, size=3, mode="nearest")[rows, cols])),
        "largest_patch_index": area, "edge_density": perimeter / area if area else float("nan"), "rank_size_slope": float("nan"),
    }


def run_patterns(root: Path, config: dict[str, Any], thresholds: list[float] | None = None) -> dict[str, Any]:
    data = _composite(root, config)
    thresholds = list(config.get("thresholds_log10", [])) if thresholds is None else [float(value) for value in thresholds]
    grid, min_row, min_col, width, rows, cols = _grid_window(data, config)
    rad_grid = np.full(grid.shape, np.nan, dtype=np.float32)
    rad_grid[rows - min_row, cols - min_col] = data["rad_nW"].astype(np.float32)
    hotspot = _hotspot(grid)
    patterns_root = nas_output_root(config) / "data/patterns"
    patterns_root.mkdir(parents=True, exist_ok=True)
    _write_hotspot(patterns_root / "hotspots.tif", hotspot, min_row, min_col, config)
    all_patches: list[dict[str, Any]] = []
    metrics: list[dict[str, Any]] = []
    radial: list[dict[str, Any]] = []
    valid = np.isfinite(grid)
    for threshold in thresholds:
        lit = valid & (grid >= threshold)
        labels, count = ndimage.label(lit, structure=np.ones((3, 3), dtype=np.uint8))
        sizes = np.bincount(labels.ravel())
        keep = sizes >= int(config.get("min_patch_cells", 2))
        keep[0] = False
        filtered = keep[labels]
        labels = labels * filtered
        unique = [int(value) for value in np.unique(labels) if value]
        patches = [_patch_metrics(label, labels, grid, rad_grid, threshold, config, len(unique)) for label in unique]
        all_patches.extend(patches)
        areas = sorted((patch["area_m2"] for patch in patches), reverse=True)
        slope = float("nan")
        if len(areas) >= 2:
            slope = float(np.polyfit(np.log(np.arange(1, len(areas) + 1)), np.log(np.maximum(areas, 1e-12)), 1)[0])
        for patch in patches:
            patch["rank_size_slope"] = slope
        metrics.append({"threshold_log10": threshold, "patch_count": len(patches), "largest_patch_index_m2": areas[0] if areas else 0.0, "edge_density": float(np.nanmean([patch["edge_density"] for patch in patches])) if patches else float("nan"), "morans_i": _morans_i(np.where(filtered, grid, np.nan)), "valid_cells": int(np.count_nonzero(valid))})
        ring_m = float(config.get("radial_ring_m", 750))
        max_m = float(config.get("radial_max_m", 10000))
        for patch in patches:
            center_lon = patch["centre_lon"]
            center_lat = patch["centre_lat"]
            cell_rows, cell_cols = np.where(labels == patch["patch_id"])
            cell_lon = float(config["grid"]["origin_lon"]) + (cell_cols + min_col + 0.5) * float(config["grid"]["res_deg"])
            cell_lat = float(config["grid"]["origin_lat"]) - (cell_rows + min_row + 0.5) * float(config["grid"]["res_deg"])
            distance = np.sqrt(((cell_lon - center_lon) * 111320.0 * math.cos(math.radians(center_lat))) ** 2 + ((cell_lat - center_lat) * 111320.0) ** 2)
            for ring_start in np.arange(0.0, max_m, ring_m):
                selection = (distance >= ring_start) & (distance < ring_start + ring_m)
                radial.append({"threshold_log10": threshold, "patch_id": patch["patch_id"], "ring_start_m": ring_start, "ring_end_m": ring_start + ring_m, "cell_count": int(np.count_nonzero(selection)), "mean_log10": float(np.mean(grid[cell_rows[selection], cell_cols[selection]])) if np.any(selection) else float("nan")})
    _create_gpkg(patterns_root / "patches.gpkg", all_patches)
    with (patterns_root / "metrics_by_threshold.csv").open("w", newline="", encoding="utf-8") as handle:
        fields = ["threshold_log10", "patch_count", "largest_patch_index_m2", "edge_density", "morans_i", "valid_cells"]
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(metrics)
    with (patterns_root / "radial_profiles.csv").open("w", newline="", encoding="utf-8") as handle:
        fields = ["threshold_log10", "patch_id", "ring_start_m", "ring_end_m", "cell_count", "mean_log10"]
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(radial)
    manifest = {"status": "COMPLETE", "satellites": _analysis_satellites(config), "input": str(nas_output_root(config) / "data/tables/range_composite.parquet"), "thresholds_log10": thresholds, "patch_count": len(all_patches), "valid_cells": int(np.count_nonzero(valid)), "moran_i": _morans_i(grid), "hotspot_method": "3x3 neighbourhood z-score fallback; libpysal/esda unavailable", "created_utc": datetime.now(timezone.utc).isoformat()}
    (patterns_root / "pattern_manifest.json").write_text(json.dumps(manifest, indent=2, default=str) + "\n", encoding="utf-8")
    return manifest
