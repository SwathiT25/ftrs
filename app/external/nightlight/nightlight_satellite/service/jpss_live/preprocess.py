"""Phase 5 NOAA-21 preprocessing to sparse, aligned night grids."""

from __future__ import annotations

import csv
import json
import math
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
from netCDF4 import Dataset

from .config import satellite_names
from .storage import output_root
from .observation_quality import QUALITY_VERSION, REJECTION_FLAGS, moon_fraction, base_rejection_flags, cloud_at_locations, apply_cloud_flags


class PreprocessError(RuntimeError):
    pass


def _get_variable(dataset: Dataset, path: str):
    node: Any = dataset
    parts = path.split("/")
    for index, part in enumerate(parts):
        if index == len(parts) - 1:
            return node.variables.get(part)
        node = node.groups.get(part)
        if node is None:
            return None
    return None


def _read(dataset: Dataset, path: str) -> tuple[np.ndarray, dict[str, Any]]:
    variable = _get_variable(dataset, path)
    if variable is None:
        raise PreprocessError(f"Missing required variable {path} in {dataset.filepath()}")
    raw = variable[:]
    masked = np.ma.isMaskedArray(raw)
    if masked:
        mask = np.ma.getmaskarray(raw)
        values = np.array(raw.data, dtype=np.float64, copy=True)
    else:
        mask = np.zeros(np.shape(raw), dtype=bool)
        values = np.array(raw, dtype=np.float64, copy=True)
    fill = getattr(variable, "_FillValue", None)
    if fill is not None:
        mask |= values == float(fill)
    values[mask] = np.nan
    return values, {name: getattr(variable, name) for name in variable.ncattrs()}


def _read_first(dataset: Dataset, paths: tuple[str, ...]) -> tuple[np.ndarray, dict[str, Any]]:
    """Read the first available path shared by NOAA-20/NOAA-21 variants."""
    for path in paths:
        if _get_variable(dataset, path) is not None:
            return _read(dataset, path)
    raise PreprocessError(f"Missing required variable; tried {', '.join(paths)} in {dataset.filepath()}")


def _read_int(dataset: Dataset, path: str) -> np.ndarray:
    variable = _get_variable(dataset, path)
    if variable is None:
        raise PreprocessError(f"Missing required variable {path} in {dataset.filepath()}")
    raw = variable[:]
    if np.ma.isMaskedArray(raw):
        return np.asarray(np.ma.filled(raw, -1), dtype=np.int16)
    return np.asarray(raw, dtype=np.int16)


def _analysis_satellites(config: dict[str, Any]) -> list[str]:
    if config.get("analysis_satellites"):
        return [str(value) for value in config["analysis_satellites"]]
    return satellite_names(config)


def _cloud_clear_minimum(config: dict[str, Any]) -> int:
    """Return the minimum VIIRS cloud-mask confidence accepted as clear."""
    configured = str(config.get("clear_confidence_required", "confident_clear")).strip().lower()
    levels = {
        "confident_clear": 3,
        "probably_clear": 2,
        "probably_cloudy": 1,
        "valid": 0,
    }
    return levels.get(configured, 3)


def _load_pairs(path: Path, config: dict[str, Any]) -> list[dict[str, str]]:
    if not path.is_file():
        raise PreprocessError(f"Pairing manifest is missing: {path}")
    satellites = set(_analysis_satellites(config))
    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    selected = [
        row for row in rows
        if row.get("satellite") in satellites
        and row.get("match_status") == "paired"
        and row.get("cloud_mask_match_status") == "matched_exact"
        and (not config.get("preprocess_night_ids") or row.get("night_id") in config["preprocess_night_ids"])
    ]
    if not selected:
        raise PreprocessError("No fully paired analysis granules are available")
    return selected


def _resample_index(source_size: int, target_size: int) -> np.ndarray:
    if source_size == target_size:
        return np.arange(target_size, dtype=np.int64)
    return np.rint(np.linspace(0, source_size - 1, target_size)).astype(np.int64)


def _align_to_shape(values: np.ndarray, target_shape: tuple[int, int]) -> tuple[np.ndarray, str]:
    """Nearest-neighbour align a native two-dimensional swath to a paired grid.

    NOAA21 L1B DNB granules can contain one more 16-line scan than their
    paired GEO granule (for example 3232 versus 3216 rows). The alignment is
    performed from native scan/pixel extents and recorded in the manifest;
    no array broadcasting or blind slicing is used.
    """
    if values.shape == target_shape:
        return values, "native shape"
    if values.ndim != 2:
        raise PreprocessError(f"Cannot align non-2D array with shape {values.shape} to {target_shape}")
    row_index = _resample_index(values.shape[0], target_shape[0])
    col_index = _resample_index(values.shape[1], target_shape[1])
    return values[np.ix_(row_index, col_index)], "nearest-neighbour normalized native row/column extents"


def _aggregate(cell_ids: np.ndarray, values: dict[str, np.ndarray], edge: np.ndarray) -> dict[str, np.ndarray]:
    if cell_ids.size == 0:
        return {"cell_id": np.array([], dtype=np.int64), "n_obs": np.array([], dtype=np.int32)}
    order = np.argsort(cell_ids, kind="stable")
    sorted_ids = cell_ids[order]
    starts = np.r_[0, np.flatnonzero(np.diff(sorted_ids)) + 1]
    ends = np.r_[starts[1:], sorted_ids.size]
    result: dict[str, np.ndarray] = {
        "cell_id": sorted_ids[starts].astype(np.int64),
        "n_obs": (ends - starts).astype(np.int32),
        "edge_flag": np.maximum.reduceat(edge[order].astype(np.uint8), starts),
    }
    for name, array in values.items():
        sorted_values = array[order]
        sums = np.add.reduceat(sorted_values, starts)
        result[name] = (sums / (ends - starts)).astype(np.float32)
    return result


def _aggregate_night(rows: list[dict[str, np.ndarray]], noise_floor: float) -> dict[str, np.ndarray]:
    if not rows:
        # Preserve a zero-observation nightly grid when every paired swath was
        # rejected by the filters. This keeps the date in the timeline and
        # lets downstream tables report a real zero instead of treating the
        # date as missing.
        return {
            "cell_id": np.array([], dtype=np.int64),
            "rad_nW": np.array([], dtype=np.float32),
            "n_obs": np.array([], dtype=np.int32),
            "n_sources": np.array([], dtype=np.int16),
            "moon_illum": np.array([], dtype=np.float32),
            "lunar_zenith": np.array([], dtype=np.float32),
            "solar_zenith": np.array([], dtype=np.float32),
            "view_zenith": np.array([], dtype=np.float32),
            "cloud_clear_frac": np.array([], dtype=np.float32),
            "land_water_mask": np.array([], dtype=np.float32),
            "below_noise_floor": np.array([], dtype=np.uint8),
            "edge_flag": np.array([], dtype=np.uint8),
            "quality_flag": np.array([], dtype=np.uint8),
        }
    keys = ("cell_id", "rad_nW", "n_obs", "moon_illum", "lunar_zenith", "solar_zenith", "view_zenith", "cloud_clear_frac", "land_water_mask", "edge_flag")
    ids = np.concatenate([row["cell_id"] for row in rows])
    order = np.argsort(ids, kind="stable")
    ids = ids[order]
    starts = np.r_[0, np.flatnonzero(np.diff(ids)) + 1]
    ends = np.r_[starts[1:], ids.size]
    output: dict[str, np.ndarray] = {"cell_id": ids[starts].astype(np.int64)}
    rad_values = np.concatenate([row["rad_nW"] for row in rows])[order]
    # Keep the requested median merge for radiance. Most sparse cells have one
    # source; copy those directly and calculate medians only for overlaps.
    group_sizes = ends - starts
    sorted_radiance = rad_values[np.lexsort((rad_values, ids))]
    lower = starts + (group_sizes - 1) // 2
    upper = starts + group_sizes // 2
    radiance_median = ((sorted_radiance[lower] + sorted_radiance[upper]) / 2).astype(np.float32)
    output["rad_nW"] = radiance_median
    n_obs_values = np.concatenate([row["n_obs"] for row in rows])[order]
    output["n_obs"] = np.add.reduceat(n_obs_values, starts).astype(np.int32)
    for name in ("moon_illum", "lunar_zenith", "solar_zenith", "view_zenith", "cloud_clear_frac", "land_water_mask"):
        values = np.concatenate([row[name] for row in rows])[order]
        finite = np.isfinite(values)
        sums = np.add.reduceat(np.where(finite, values, 0.0), starts)
        counts = np.add.reduceat(finite.astype(np.int32), starts)
        grouped_mean = np.full(len(starts), np.nan, dtype=np.float32)
        np.divide(sums, counts, out=grouped_mean, where=counts > 0)
        output[name] = grouped_mean
    edge_values = np.concatenate([row["edge_flag"] for row in rows])[order]
    output["edge_flag"] = np.maximum.reduceat(edge_values, starts).astype(np.uint8)
    output["n_sources"] = (ends - starts).astype(np.int16)
    output["below_noise_floor"] = (output["rad_nW"] <= noise_floor).astype(np.uint8)
    output["quality_flag"] = ((output["n_obs"] >= 1) & (output["below_noise_floor"] == 0)).astype(np.uint8)
    return output


def _write_sparse_netcdf(path: Path, night: str, satellite: str, data: dict[str, np.ndarray], config: dict[str, Any], noise: dict[str, float], source_count: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    grid = config["grid"]
    res = float(grid["res_deg"])
    origin_lon = float(grid["origin_lon"])
    origin_lat = float(grid["origin_lat"])
    cell_id = data["cell_id"]
    width = int(math.ceil((float(config["region_bbox"][2]) - origin_lon) / res))
    row = cell_id // width
    col = cell_id % width
    with Dataset(str(path), "w", format="NETCDF4") as dataset:
        dataset.createDimension("cell", len(cell_id))
        dataset.setncattr("title", f"{satellite} VIIRS night-light sparse night grid")
        dataset.setncattr("satellite", satellite)
        dataset.setncattr("night_id", night)
        dataset.setncattr("crs", grid["crs"])
        dataset.setncattr("grid_resolution_deg", res)
        dataset.setncattr("grid_origin_lon", origin_lon)
        dataset.setncattr("grid_origin_lat", origin_lat)
        dataset.setncattr("sparse_representation", "cell dimension; unobserved cells are absent/NaN")
        dataset.setncattr("radiance_units", "nW/cm^2/sr")
        dataset.setncattr("quality_version", QUALITY_VERSION)
        dataset.setncattr("moon_illum_units", "fraction")
        dataset.setncattr("noise_floor_median_nW", noise["median_nW"])
        dataset.setncattr("noise_floor_mad_nW", noise["mad_nW"])
        dataset.setncattr("noise_floor_nW", float(config.get("noise_min_nW", 0.5)))
        dataset.setncattr("background_median_plus_3mad_nW", noise["noise_floor_nW"])
        dataset.setncattr("source_granules", source_count)
        variables = {
            "cell_id": ("i8", cell_id),
            "row": ("i4", row.astype(np.int32)),
            "col": ("i4", col.astype(np.int32)),
            "lon": ("f4", origin_lon + (col + 0.5) * res),
            "lat": ("f4", origin_lat - (row + 0.5) * res),
            "rad_nW": ("f4", data["rad_nW"]),
            "n_obs": ("i4", data["n_obs"]),
            "n_sources": ("i2", data["n_sources"]),
            "moon_illum": ("f4", data["moon_illum"]),
            "lunar_zenith": ("f4", data["lunar_zenith"]),
            "solar_zenith": ("f4", data["solar_zenith"]),
            "view_zenith": ("f4", data["view_zenith"]),
            "cloud_clear_frac": ("f4", data["cloud_clear_frac"]),
            "land_water_mask": ("f4", data["land_water_mask"]),
            "below_noise_floor": ("u1", data["below_noise_floor"]),
            "edge_flag": ("u1", data["edge_flag"]),
            "quality_flag": ("u1", data["quality_flag"]),
        }
        for name, (dtype, values) in variables.items():
            variable = dataset.createVariable(name, dtype, ("cell",), zlib=True)
            variable[:] = values
        dataset.sync()


def _inventory_file(path: Path) -> dict[str, Any]:
    with Dataset(str(path), "r") as dataset:
        variables: dict[str, Any] = {}
        def visit(group: Any, prefix: str = "") -> None:
            for name, variable in group.variables.items():
                attrs: dict[str, Any] = {}
                for attr in variable.ncattrs():
                    if attr == "_FillValue" or attr in {"scale_factor", "scale_factors", "add_offset", "units", "valid_min", "valid_max", "flag_masks", "flag_values", "flag_meanings", "long_name", "DataDescription"}:
                        value = getattr(variable, attr)
                        attrs[attr] = value.tolist() if hasattr(value, "tolist") else str(value)
                variables[prefix + name] = {"shape": list(variable.shape), "dtype": str(variable.dtype), "attrs": attrs}
            for name, child in group.groups.items():
                visit(child, prefix + name + "/")
        visit(dataset)
        global_attrs = {name: str(getattr(dataset, name)) for name in ("ShortName", "platform", "processing_level", "time_coverage_start", "time_coverage_end", "product_version") if hasattr(dataset, name)}
        return {"path": str(path), "global": global_attrs, "variables": variables}


def _write_rejections(processed_root, pair, flags, inside):
    """Keep source-pixel rejection reasons, including observations absent from the clean grid."""
    rows, cols = np.nonzero(inside)
    counts = {name: int(np.count_nonzero(inside & ((flags & bit) != 0))) for name, bit in REJECTION_FLAGS.items()}
    record = {"night_id": pair["night_id"], "satellite": pair["satellite"], "match_key": pair["match_key"],
              "pixels_in_region": int(rows.size), "accepted": int(np.count_nonzero(inside & (flags == 0))), "rejected_by_reason": counts}
    if rows.size:
        r0, r1, c0, c1 = int(rows.min()), int(rows.max()) + 1, int(cols.min()), int(cols.max()) + 1
        path = processed_root / "quality_rejections" / pair["satellite"] / pair["night_id"] / f"{pair['match_key']}.nc"
        path.parent.mkdir(parents=True, exist_ok=True)
        with Dataset(path, "w") as ds:
            ds.createDimension("row", r1-r0)
            ds.createDimension("col", c1-c0)
            variable = ds.createVariable("rejection_flags", "u2", ("row", "col"), zlib=True, complevel=2)
            variable[:] = flags[r0:r1, c0:c1]
            variable.flag_masks = np.array(list(REJECTION_FLAGS.values()), dtype=np.uint16)
            variable.flag_meanings = " ".join(REJECTION_FLAGS)
            ds.row_offset, ds.col_offset = r0, c0
            ds.source_geo = pair["geo_resolved_path"]
            ds.source_dnb = pair["dnb_resolved_path"]
            ds.quality_version = QUALITY_VERSION
            ds.cloud_evaluation = "Cloud tested only for observations passing preceding quality/geometry/moon/noise checks. Zero flags means accepted."
        record["rejection_mask"] = str(path)
    return record


def run_preprocess(root: Path, config: dict[str, Any], progress=None) -> dict[str, Any]:
    data_root = output_root(config)
    pairs = _load_pairs(data_root / "manifests/pairing_manifest.csv", config)
    processed_root = data_root / "data/processed"
    processed_root.mkdir(parents=True, exist_ok=True)
    all_nights = sorted({(str(pair["satellite"]), str(pair["night_id"])) for pair in pairs})
    cloud_clear_minimum = _cloud_clear_minimum(config)
    inventory: list[dict[str, Any]] = []
    per_satellite_night: dict[str, dict[str, list[dict[str, np.ndarray]]]] = defaultdict(lambda: defaultdict(list))
    noise_samples: dict[tuple[str, str], list[np.ndarray]] = defaultdict(list)
    alignment_records: list[dict[str, Any]] = []
    quality_records: list[dict[str, Any]] = []
    for index, pair in enumerate(pairs, start=1):
        dnb_path = Path(pair["dnb_resolved_path"])
        geo_path = Path(pair["geo_resolved_path"])
        cloud_path = Path(pair["cloud_mask_resolved_path"])
        inventory.extend(_inventory_file(path) for path in (dnb_path, geo_path, cloud_path))
        with Dataset(str(geo_path), "r") as geo_ds:
            latitude, _ = _read(geo_ds, "geolocation_data/latitude")
            longitude, _ = _read(geo_ds, "geolocation_data/longitude")
            solar, _ = _read(geo_ds, "geolocation_data/solar_zenith")
            west, south, east, north = [float(value) for value in config["region_bbox"]]
            inside = np.isfinite(latitude) & np.isfinite(longitude) & (longitude >= west) & (longitude <= east) & (latitude >= south) & (latitude <= north)
            if not np.any(inside):
                quality_records.append({"night_id": pair["night_id"], "satellite": pair["satellite"], "match_key": pair["match_key"], "pixels_in_region": 0, "accepted": 0, "status": "outside_region"})
                if progress: progress(f"{index}/{len(pairs)} {pair['match_key']}: outside display region")
                continue
            night = np.isfinite(solar) & (solar >= float(config["solar_zenith_min_deg"]))
            if not np.any(inside & night):
                flags = np.full(latitude.shape, REJECTION_FLAGS["outside_region"], dtype=np.uint16)
                flags[inside] = REJECTION_FLAGS["not_night"]
                quality_records.append(_write_rejections(processed_root, pair, flags, inside))
                if progress: progress(f"{index}/{len(pairs)} {pair['match_key']}: daytime observations rejected")
                continue
            view, _ = _read(geo_ds, "geolocation_data/sensor_zenith")
            lunar, _ = _read(geo_ds, "geolocation_data/lunar_zenith")
            moon, moon_attrs = _read(geo_ds, "geolocation_data/moon_illumination_fraction")
            moon = moon_fraction(moon, str(moon_attrs.get("units", "")))
            land_water = _read_int(geo_ds, "geolocation_data/land_water_mask")
        with Dataset(str(dnb_path), "r") as dnb_ds:
            radiance, rad_attrs = _read(dnb_ds, "observation_data/DNB_observations")
            dnb_flags = _read_int(dnb_ds, "observation_data/DNB_quality_flags")
        if radiance.shape != latitude.shape or dnb_flags.shape != latitude.shape:
            # Do not stretch scans into different geolocations. An unmatched
            # scan requires a validated scan-time mapping before acceptance.
            flags = np.full(latitude.shape, REJECTION_FLAGS["outside_region"], dtype=np.uint16)
            flags[inside] = REJECTION_FLAGS["invalid_geolocation"]
            quality_records.append(_write_rejections(processed_root, pair, flags, inside))
            if progress: progress(f"{index}/{len(pairs)} {pair['match_key']}: unmatched DNB/GEO scan shapes rejected")
            continue
        flags, inside = base_rejection_flags(radiance, dnb_flags, latitude, longitude, solar, view, moon, lunar, rad_attrs, config)
        candidates = flags == 0
        aligned_cloud = np.full(latitude.shape, -1, dtype=np.int16)
        if np.any(candidates):
            with Dataset(str(cloud_path), "r") as cloud_ds:
                cloud_mask, _ = _read_first(cloud_ds, ("geophysical_data/Integer_Cloud_Mask", "geophysical_data_hires/Integer_Cloud_Mask"))
                cloud_mask = np.where(np.isfinite(cloud_mask), np.rint(cloud_mask), -1).astype(np.int16)
                cloud_lat, _ = _read(cloud_ds, "geolocation_data/latitude")
                cloud_lon, _ = _read(cloud_ds, "geolocation_data/longitude")
            aligned_cloud = cloud_at_locations(cloud_mask, cloud_lat, cloud_lon, latitude, longitude, candidates,
                                               float(config.get("cloud_match_max_km", 2.0)))
            del cloud_mask, cloud_lat, cloud_lon
        apply_cloud_flags(flags, aligned_cloud, cloud_clear_minimum)
        quality_records.append(_write_rejections(processed_root, pair, flags, inside))
        alignment_records.append({"match_key": pair["match_key"], "dnb_shape": list(radiance.shape), "geo_shape": list(latitude.shape),
                                  "dnb_to_geo_method": "identical native scan/pixel shape", "cloud_to_geo_method": "nearest geolocation on sphere within configured distance"})
        radiance_nw = radiance * 1e9
        valid = flags == 0
        clear = (aligned_cloud >= cloud_clear_minimum) & (aligned_cloud <= 3)
        cloud_valid = (aligned_cloud >= 0) & (aligned_cloud <= 3)
        water = np.isin(land_water, [0, 3, 4, 5, 6, 7])
        dark_land = np.isin(land_water, [1, 2]) & (radiance_nw <= 1.0)
        noise_values = radiance_nw[valid & (water | dark_land)]
        if noise_values.size:
            step = max(1, noise_values.size // 5000)
            noise_samples[(pair["satellite"], pair["night_id"])].append(noise_values[::step][:5000])
        if not np.any(valid):
            if progress:
                progress(f"{index}/{len(pairs)} {pair['match_key']}: no valid pixels in bbox")
            continue
        resolution = float(config["grid"]["res_deg"])
        origin_lon = float(config["grid"]["origin_lon"])
        origin_lat = float(config["grid"]["origin_lat"])
        width = int(math.ceil((east - origin_lon) / resolution))
        rows = np.floor((origin_lat - latitude[valid]) / resolution).astype(np.int64)
        cols = np.floor((longitude[valid] - origin_lon) / resolution).astype(np.int64)
        cell_ids = rows * width + cols
        border = np.zeros(valid.shape, dtype=bool)
        border[0, :] = True
        border[-1, :] = True
        border[:, 0] = True
        border[:, -1] = True
        rad_values = radiance_nw[valid]
        clear_values = clear[valid].astype(np.float64)
        cloud_valid_values = cloud_valid[valid].astype(np.float64)
        values = {
            "rad_nW": rad_values,
            "moon_illum": moon[valid],
            "lunar_zenith": lunar[valid],
            "solar_zenith": solar[valid],
            "view_zenith": view[valid],
            "cloud_clear_frac": clear_values / np.maximum(cloud_valid_values, 1.0),
            "land_water_mask": land_water[valid].astype(np.float64),
        }
        aggregate = _aggregate(cell_ids, values, border[valid])
        per_satellite_night[pair["satellite"]][pair["night_id"]].append(aggregate)
        if progress and (index == 1 or index % 5 == 0 or index == len(pairs)):
            progress(f"{index}/{len(pairs)} {pair['match_key']}: {len(aggregate['cell_id'])} grid cells")

    suffix = f"_{config['preprocess_night_ids'][0]}" if len(config.get("preprocess_night_ids", [])) == 1 else ""
    inventory_path = processed_root / f"file_inventory{suffix}.json"
    inventory_path.write_text(json.dumps(inventory, indent=2, default=str) + "\n", encoding="utf-8")
    noise_metadata: dict[str, Any] = {}
    night_outputs: list[dict[str, Any]] = []
    # Write one nightly grid for every paired source date, including an empty
    # grid when the quality filters found no valid cells. This keeps the full
    # timeline visible and distinguishes "processed with zero valid pixels"
    # from "date was never processed".
    for satellite, night in all_nights:
        rows = per_satellite_night.get(satellite, {}).get(night, [])
        samples_for_night = noise_samples.get((satellite, night), [])
        samples = np.concatenate(samples_for_night) if samples_for_night else np.array([], dtype=np.float64)
        if samples.size:
            median = float(np.median(samples))
            mad = float(np.median(np.abs(samples - median)))
        else:
            median = float("nan")
            mad = float("nan")
        floor = median + 3.0 * mad if np.isfinite(median) and np.isfinite(mad) else float("nan")
        noise_metadata[f"{satellite}:{night}"] = {"median_nW": median, "mad_nW": mad, "noise_floor_nW": floor, "sample_count": int(samples.size)}
        fixed_noise_min = float(config.get("noise_min_nW", config.get("intensity_classes", {}).get("noise_min_nW", 0.5)))
        merged = _aggregate_night(rows, fixed_noise_min)
        output_path = processed_root / f"{satellite}_{night}.nc"
        _write_sparse_netcdf(output_path, night, satellite, merged, config, noise_metadata[f"{satellite}:{night}"], len(rows))
        night_outputs.append({"night_id": night, "satellite": satellite, "path": str(output_path), "cells": int(len(merged["cell_id"])), "sources": len(rows), "noise": noise_metadata[f"{satellite}:{night}"]})
    manifest = {
        "status": "COMPLETE",
        "satellites": _analysis_satellites(config),
        "input_pairs": len(pairs),
        "pairs_with_valid_pixels": sum(item["sources"] for item in night_outputs),
        "nights": night_outputs,
        "alignment": alignment_records,
        "cloud_mask_clear_value": cloud_clear_minimum,
        "cloud_mask_clear_confidence": str(config.get("clear_confidence_required", "confident_clear")),
        "cloud_mask_alignment": "Nearest geolocated cloud pixel on sphere, maximum separation in cloud_match_max_km; unmatched pixels rejected.",
        "quality_version": QUALITY_VERSION,
        "moon_illum_units": "fraction",
        "quality_records": quality_records,
        "rejection_flags": REJECTION_FLAGS,
        "radiance_conversion": {"source_units": "Watts/cm^2/steradian", "target_units": "nW/cm^2/sr", "factor": 1000000000},
        "created_utc": datetime.now(timezone.utc).isoformat(),
    }
    (processed_root / f"preprocess_manifest{suffix}.json").write_text(json.dumps(manifest, indent=2, default=str) + "\n", encoding="utf-8")
    return manifest
