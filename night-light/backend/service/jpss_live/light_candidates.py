"""Unverified bright DNB observations, isolated from accepted intensity products.

Keep native measurements and provenance before atmospheric exclusions. Cloudy
brightness is a candidate signal, not a confirmed ground source or a corrected
ground intensity. Map summaries carry the flags of their actual peak observation.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
from pathlib import Path

import numpy as np
import polars as pl
from netCDF4 import Dataset

from .observation_quality import (
    REJECTION_FLAGS as F, base_rejection_flags, cloud_at_locations, moon_fraction,
)
from .preprocess import _get_variable
from .storage import output_root

VERSION = "native-light-candidates-v1"
RESOLUTION = 0.05
STATUSES = {0: "quality_accepted", 1: "cloud_affected", 2: "cloud_unknown", 3: "other_qa"}
CLOUD_CONFIDENCE = {-1: "Unknown / unmatched", 0: "Cloudy", 1: "Probably cloudy", 2: "Probably clear", 3: "Confident clear"}
# These conditions still permit inspection, but never bypass the strict pipeline.
ADVISORY_DNB_BITS = 1 | 8 | 16  # substitute calibration, temperature, stray light
NOTE = ("Unverified bright nighttime DNB observations. Cloud, moonlight and other "
        "effects can alter radiance or create bright signals. Observed radiance is "
        "not corrected ground-light intensity. Trends use the separate accepted products.")


def candidate_root(config):
    quality = Path(config.get("quality_display_root") or output_root(config) / "data/quality_v2")
    return quality / "data/light_candidates"


def read_values(ds, path, selection):
    variable = _get_variable(ds, path)
    if variable is None:
        raise ValueError(f"Missing {path} in {ds.filepath()}")
    return np.asarray(np.ma.filled(variable[selection].astype(np.float64), np.nan))


def candidate_flags(radiance, qa, lat, lon, solar, view, moon, lunar, cloud, attrs, config):
    """Preserve advisory exclusions; reject invalid sensor values and daylight."""
    flags, inside = base_rejection_flags(radiance, qa, lat, lon, solar, view, moon, lunar, attrs, config)
    known = (cloud >= 0) & (cloud <= 3)
    # Evaluate cloud independently even when moon/view/instrument advisories exist.
    flags[~known] |= F["cloud_unknown_or_unmatched"]
    flags[known & (cloud < 3)] |= F["cloud_or_uncertain"]
    hard = F["invalid_radiance"] | F["invalid_geolocation"] | F["outside_region"] | F["not_night"] | F["below_noise_floor"]
    qa_valid = np.isfinite(qa) & (qa >= 0) & (qa <= 65535)
    qa_bits = np.where(qa_valid, qa, 65535).astype(np.uint16)
    selected = inside & ((flags & hard) == 0) & qa_valid & ((qa_bits & (65535 ^ ADVISORY_DNB_BITS)) == 0)
    status = np.where(~known, 2, np.where(cloud < 3, 1, np.where(flags == 0, 0, 3))).astype(np.uint8)
    return selected, flags, status


def summarize(frame, bounds):
    """One peak per display cell/confidence/status/class, retaining exact provenance."""
    if frame.is_empty():
        return frame.with_columns(pl.lit(0, dtype=pl.Int64).alias("display_cell"), pl.lit(0, dtype=pl.UInt64).alias("observations"))
    west, south, east, north = bounds
    width = math.ceil((east - west) / RESOLUTION)
    frame = frame.with_columns(
        (((pl.lit(north) - pl.col("lat")) / RESOLUTION).floor().cast(pl.Int64) * width
         + ((pl.col("lon") - west) / RESOLUTION).floor().cast(pl.Int64)).alias("display_cell")
    )
    keys = ["display_cell", "status", "cloud_confidence", "brightness"]
    if "observations" not in frame.columns:
        frame = frame.with_columns(pl.lit(1, dtype=pl.UInt64).alias("observations"))
    return frame.sort("rad_nW", descending=True).group_by(keys).agg(
        pl.col("observations").sum(),
        pl.exclude(*keys, "observations").first(),
    )


def _write_parquet(frame, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".parquet.tmp")
    frame.write_parquet(temporary, compression="zstd")
    temporary.replace(path)


def build_granule(pair, config, folder, bounds):
    """Read native scan blocks; never stretch different DNB/GEO scan shapes."""
    result = {"night_id": pair["night_id"], "satellite": pair["satellite"], "match_key": pair["match_key"], "observations": 0}
    pieces = []
    with Dataset(pair["dnb_resolved_path"]) as dnb, Dataset(pair["geo_resolved_path"]) as geo:
        radvar = _get_variable(dnb, "observation_data/DNB_observations")
        qavar = _get_variable(dnb, "observation_data/DNB_quality_flags")
        latvar = _get_variable(geo, "geolocation_data/latitude")
        if radvar.shape != latvar.shape or qavar.shape != latvar.shape:
            return dict(result, excluded="unmatched_native_scan_shapes")
        attrs = {name: getattr(radvar, name) for name in radvar.ncattrs()}
        # Both supported NASA DNB sensor families use W cm^-2 sr^-1.
        units = str(attrs.get("units", "")).lower().replace(" ", "")
        if units and units not in {"watts/cm^2/steradian", "w/cm2/sr", "w/cm^2/sr", "watts/cm2/steradian"}:
            raise ValueError(f"Unsupported radiance units: {attrs['units']}")
        # Find the regional row/column window using geolocation, before reading
        # radiance, lunar fields, or building the cloud nearest-neighbor tree.
        windows = []
        west, south, east, north = bounds
        for start in range(0, latvar.shape[0], 256):
            selection = (slice(start, start + 256), slice(None))
            lat = read_values(geo, "geolocation_data/latitude", selection)
            lon = read_values(geo, "geolocation_data/longitude", selection)
            inside = np.isfinite(lat) & np.isfinite(lon) & (lat >= south) & (lat <= north) & (lon >= west) & (lon <= east)
            rows, cols = np.nonzero(inside)
            if rows.size:
                windows.append((slice(start + int(rows.min()), start + int(rows.max()) + 1), slice(int(cols.min()), int(cols.max()) + 1)))
        if not windows:
            return dict(result, excluded="outside_region")
        with Dataset(pair["cloud_mask_resolved_path"]) as ds:
            path = "geophysical_data/Integer_Cloud_Mask"
            if _get_variable(ds, path) is None:
                path = "geophysical_data_hires/Integer_Cloud_Mask"
            cloud = read_values(ds, path, np.s_[:, :])
            cloud = np.where(np.isfinite(cloud), cloud, -1).astype(np.int16)
            cloud_lat = read_values(ds, "geolocation_data/latitude", np.s_[:, :])
            cloud_lon = read_values(ds, "geolocation_data/longitude", np.s_[:, :])
        for selection in windows:
            lat = read_values(geo, "geolocation_data/latitude", selection)
            lon = read_values(geo, "geolocation_data/longitude", selection)
            rad = read_values(dnb, "observation_data/DNB_observations", selection)
            qa = read_values(dnb, "observation_data/DNB_quality_flags", selection)
            solar = read_values(geo, "geolocation_data/solar_zenith", selection)
            view = read_values(geo, "geolocation_data/sensor_zenith", selection)
            moonvar = _get_variable(geo, "geolocation_data/moon_illumination_fraction")
            moon = moon_fraction(read_values(geo, "geolocation_data/moon_illumination_fraction", selection), str(getattr(moonvar, "units", "")))
            lunar = read_values(geo, "geolocation_data/lunar_zenith", selection)
            unknown = np.full(lat.shape, -1, np.int16)
            selected, _, _ = candidate_flags(rad, qa, lat, lon, solar, view, moon, lunar, unknown, attrs, config)
            if not selected.any():
                continue
            aligned = cloud_at_locations(cloud, cloud_lat, cloud_lon, lat, lon, selected, 2.0)
            selected, flags, status = candidate_flags(rad, qa, lat, lon, solar, view, moon, lunar, aligned, attrs, config)
            rows, cols = np.nonzero(selected)
            values = rad[selected] * 1e9
            pieces.append(pl.DataFrame({
                "night_id": [pair["night_id"]] * rows.size, "satellite": [pair["satellite"]] * rows.size,
                "match_key": [pair["match_key"]] * rows.size,
                "source_row": (rows + selection[0].start).astype(np.int32),
                "source_col": (cols + selection[1].start).astype(np.int32),
                "lon": lon[selected], "lat": lat[selected], "rad_nW": values,
                "cloud_confidence": aligned[selected].astype(np.int8), "qa_flags": qa[selected].astype(np.uint16),
                "rejection_flags": flags[selected], "status": status[selected],
                "moon_illum": moon[selected].astype(np.float32), "lunar_zenith": lunar[selected].astype(np.float32),
                "view_zenith": view[selected].astype(np.float32), "solar_zenith": solar[selected].astype(np.float32),
                "brightness": np.where(values >= config.get("intensity_classes", {}).get("average_max_nW", 30), "high",
                                       np.where(values >= config.get("intensity_classes", {}).get("low_max_nW", 5), "average", "low")),
            }))
    if not pieces:
        return result
    frame = pl.concat(pieces)
    relative = f"observations/{pair['satellite']}/{pair['match_key']}.parquet"
    _write_parquet(frame, folder / relative)
    _write_parquet(summarize(frame, bounds), folder / relative.replace("observations/", "summaries/"))
    return dict(result, observations=frame.height, path=relative)


def build_candidates(config, nights=None, progress=print):
    """Resumable per-granule build, publishing each date after all its parts finish."""
    root = candidate_root(config)
    quality = root.parent.parent
    report = json.loads((quality / "quality_report.json").read_text())
    bounds = config.get("supporting_reference_bbox") or config["region_bbox"]
    cfg = dict(config, region_bbox=bounds)
    with (quality / "manifests/pairing_manifest.csv").open() as handle:
        pairs = {(p["satellite"], p["night_id"], p["match_key"]): p for p in csv.DictReader(handle)}
    # Include quality-rejected dates and granules, not just accepted sources.
    records = [r for r in report["granules"] if r.get("pixels_in_region", 0) and (not nights or r["night_id"] in nights)]
    dates = sorted({r["night_id"] for r in records}, key=lambda d: (d != "2025-05-27", d))
    root.mkdir(parents=True, exist_ok=True)
    for night in dates:
        folder = root / night
        folder.mkdir(exist_ok=True)
        manifest_path = folder / "manifest.json"
        checkpoint = folder / "checkpoint.json"
        resume = checkpoint if checkpoint.is_file() else manifest_path
        previous = json.loads(resume.read_text()) if resume.is_file() else {}
        cached = {r["match_key"] + r["satellite"]: r for r in previous.get("granules", [])}
        completed = []
        for record in (r for r in records if r["night_id"] == night):
            pair = pairs[(record["satellite"], night, record["match_key"])]
            stats = [(pair[k], Path(pair[k]).stat().st_mtime_ns, Path(pair[k]).stat().st_size) for k in ("dnb_resolved_path", "geo_resolved_path", "cloud_mask_resolved_path")]
            signature = hashlib.sha256(Path(__file__).read_bytes() + json.dumps([cfg, stats], sort_keys=True).encode()).hexdigest()
            old = cached.get(record["match_key"] + record["satellite"], {})
            if old.get("signature") == signature and (not old.get("path") or ((folder / old["path"]).is_file() and (folder / old["path"].replace("observations/", "summaries/")).is_file())):
                result = old
            else:
                result = dict(build_granule(pair, cfg, folder, bounds), signature=signature)
            completed.append(result)
            # Save progress separately; a partially built date is never served.
            checkpoint.write_text(json.dumps({"granules": completed}))
            progress(f"CANDIDATES {night} {record['match_key']}: {result['observations']:,} native observations", flush=True)
        summaries = [folder / r["path"].replace("observations/", "summaries/") for r in completed if r.get("path")]
        if summaries:
            summary = summarize(pl.read_parquet(summaries), bounds)
            _write_parquet(summary, folder / "map.parquet")
        else:
            (folder / "map.parquet").unlink(missing_ok=True)
        counts = {name: 0 for name in STATUSES.values()}
        if summaries:
            for row in summary.group_by("status").agg(pl.col("observations").sum()).iter_rows(named=True):
                counts[STATUSES[row["status"]]] = row["observations"]
        metadata = {"version": VERSION, "night_id": night, "bounds": bounds, "status": "COMPLETE",
                    "granules": completed, "observations": sum(r["observations"] for r in completed),
                    "counts": counts, "display_resolution_deg": RESOLUTION, "note": NOTE,
                    "threshold_nW": config.get("noise_min_nW", 0.5)}
        temporary = manifest_path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(metadata, indent=2)); temporary.replace(manifest_path)
        progress(f"CANDIDATES {night}: COMPLETE — {metadata['observations']:,} observations", flush=True)
    return dates
