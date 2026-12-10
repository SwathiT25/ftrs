"""QA inspection as observation fractions, separate from light acceptance rules."""
from __future__ import annotations

import csv
import hashlib
import json
import math
from pathlib import Path

import numpy as np
import rasterio
from netCDF4 import Dataset
from PIL import Image
from rasterio.transform import array_bounds, from_origin
from rasterio.warp import Resampling, calculate_default_transform, reproject, transform_bounds

from .observation_quality import REJECTION_FLAGS as F
from .storage import output_root

VERSION = "qa-observation-fractions-v1"
RESOLUTION = 0.02
CATEGORIES = {
    "instrument": {"label": "Instrument QA / invalid radiance", "color": "#f472b6",
                   "bits": F["bad_dnb_quality"] | F["invalid_radiance"]},
    "moon": {"label": "Bright-moon exclusion", "color": "#f59e0b", "bits": F["bright_moon"]},
    "geometry": {"label": "Daylight / viewing angle", "color": "#a78bfa",
                 "bits": F["not_night"] | F["view_angle"]},
    "threshold": {"label": "Below brightness threshold", "color": "#22d3ee", "bits": F["below_noise_floor"]},
    "metadata": {"label": "Missing moon metadata", "color": "#94a3b8", "bits": F["moon_metadata_unknown"]},
}
NOTE = ("Each cell shows affected observations / all geolocated source observations in that cell. "
        "Zero affected and no observations are both transparent. Categories can overlap and are viewed separately. "
        "The range view pools observation counts across dates; it does not mark every cell ever flagged. "
        "Moon, geometry and threshold exclusions do not establish sensor noise. These layers do not change light acceptance.")


def qa_root(config):
    return Path(config.get("quality_display_root") or output_root(config) / "data/quality_v2") / "data/qa_fractions"


def accumulate_counts(counts, lon, lat, flags, bounds):
    west, south, east, north = bounds
    valid = np.isfinite(lon) & np.isfinite(lat)
    valid &= (lon >= west) & (lon < east) & (lat > south) & (lat <= north)
    valid &= (flags & (F["outside_region"] | F["invalid_geolocation"])) == 0
    rows = np.floor((north - lat[valid]) / RESOLUTION).astype(int)
    cols = np.floor((lon[valid] - west) / RESOLUTION).astype(int)
    values = flags[valid]
    # Include flags == 0: accepted observations belong in the denominator.
    np.add.at(counts[0], (rows, cols), 1)
    for band, category in enumerate(CATEGORIES.values(), 1):
        affected = (values & category["bits"]) != 0
        np.add.at(counts[band], (rows[affected], cols[affected]), 1)


def fraction_rgba(affected, total, color):
    fraction = np.divide(affected, total, out=np.zeros(total.shape, dtype=float), where=total > 0)
    rgba = np.zeros((*total.shape, 4), np.uint8)
    rgba[..., :3] = [int(color[i:i+2], 16) for i in (1, 3, 5)]
    rgba[..., 3] = np.rint(np.clip(fraction, 0, 1) * 200).astype(np.uint8)
    return rgba


def _write(folder, night, bounds, counts, signature, dates):
    folder.mkdir(parents=True, exist_ok=True)
    height, width = counts.shape[1:]
    source_transform = from_origin(bounds[0], bounds[3], RESOLUTION, RESOLUTION)
    actual_bounds = array_bounds(height, width, source_transform)
    transform, out_width, out_height = calculate_default_transform(
        "EPSG:4326", "EPSG:3857", width, height, *actual_bounds, resolution=2226.4)
    projected = np.zeros((len(CATEGORIES) + 1, out_height, out_width), np.uint32)
    for source, destination in zip(counts, projected):
        reproject(source, destination, src_transform=source_transform, src_crs="EPSG:4326",
                  dst_transform=transform, dst_crs="EPSG:3857", resampling=Resampling.nearest)
    temporary = folder / "qa_counts.tmp.tif"
    with rasterio.open(temporary, "w", driver="GTiff", height=out_height, width=out_width,
                       count=len(projected), dtype="uint32", crs="EPSG:3857", transform=transform,
                       compress="deflate") as ds:
        ds.write(projected)
        for band, label in enumerate(["All geolocated source observations", *[c["label"] for c in CATEGORIES.values()]], 1):
            ds.set_band_description(band, label)
        ds.update_tags(version=VERSION, note=NOTE)
    temporary.replace(folder / "qa_counts.tif")
    denominator = int(counts[0].sum(dtype=np.uint64))
    categories = {}
    for band, (name, category) in enumerate(CATEGORIES.items(), 1):
        temporary = folder / f"qa_{name}.tmp.png"
        Image.fromarray(fraction_rgba(projected[band], projected[0], category["color"])).save(temporary)
        temporary.replace(folder / f"qa_{name}.png")
        affected = int(counts[band].sum(dtype=np.uint64))
        categories[name] = dict(category, affected_observations=affected,
                                affected_percent=100 * affected / denominator if denominator else None)
    temporary = folder / "geographic_counts.tmp.npz"
    np.savez_compressed(temporary, counts=counts)
    temporary.replace(folder / "geographic_counts.npz")
    metadata = dict(night_id=night, projection_version=VERSION, build_signature=signature,
                    bounds=transform_bounds("EPSG:3857", "EPSG:4326", *array_bounds(out_height, out_width, transform)),
                    geographic_bounds=list(actual_bounds), resolution_deg=RESOLUTION,
                    observations=denominator, categories=categories, dates=dates, note=NOTE)
    temporary = folder / "metadata.json.tmp"
    temporary.write_text(json.dumps(metadata, indent=2))
    temporary.replace(folder / "metadata.json")


def build_qa_fractions(config, report, progress=print):
    root = qa_root(config)
    quality = root.parent.parent
    bounds = config.get("supporting_reference_bbox") or config["region_bbox"]
    west, south, east, north = bounds
    shape = (len(CATEGORIES) + 1, math.ceil((north - south) / RESOLUTION), math.ceil((east - west) / RESOLUTION))
    with (quality / "manifests/pairing_manifest.csv").open() as handle:
        pairs = {(p["satellite"], p["night_id"], p["match_key"]): p for p in csv.DictReader(handle)}
    records = [r for r in report["granules"] if r.get("rejection_mask")]
    dates = sorted({r["night_id"] for r in records})
    combined = np.zeros(shape, np.uint32)
    signatures = []
    for night in dates:
        current = [r for r in records if r["night_id"] == night]
        fingerprint = [VERSION, hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), bounds]
        for record in current:
            pair = pairs[(record["satellite"], night, record["match_key"])]
            for path in (Path(record["rejection_mask"]), Path(pair["geo_resolved_path"])):
                stat = path.stat()
                fingerprint.append((str(path), stat.st_size, stat.st_mtime_ns))
        signature = hashlib.sha256(json.dumps(fingerprint).encode()).hexdigest()
        signatures.append(signature)
        folder = root / "daily" / night
        cached = json.loads((folder / "metadata.json").read_text()) if (folder / "metadata.json").is_file() else {}
        files = ["geographic_counts.npz", "qa_counts.tif", *[f"qa_{name}.png" for name in CATEGORIES]]
        if cached.get("build_signature") == signature and all((folder / name).is_file() for name in files):
            with np.load(folder / "geographic_counts.npz") as data:
                counts = data["counts"]
        else:
            counts = np.zeros(shape, np.uint32)
            for record in current:
                pair = pairs[(record["satellite"], night, record["match_key"])]
                with Dataset(record["rejection_mask"]) as mask, Dataset(pair["geo_resolved_path"]) as geo:
                    variable = mask.variables["rejection_flags"]
                    r0, c0 = int(mask.row_offset), int(mask.col_offset)
                    for start in range(0, variable.shape[0], 256):
                        stop = min(start + 256, variable.shape[0])
                        selection = (slice(r0 + start, r0 + stop), slice(c0, c0 + variable.shape[1]))
                        lat = np.ma.filled(geo.groups["geolocation_data"].variables["latitude"][selection], np.nan)
                        lon = np.ma.filled(geo.groups["geolocation_data"].variables["longitude"][selection], np.nan)
                        accumulate_counts(counts, lon, lat, np.asarray(variable[start:stop, :], np.uint16), bounds)
            _write(folder, night, bounds, counts, signature, [night])
        combined += counts
        progress(f"QA FRACTIONS {night}: {int(counts[0].sum()):,} observations", flush=True) if progress is print else progress(night)
    _write(root / "range", "range", bounds, combined,
           hashlib.sha256(json.dumps(signatures).encode()).hexdigest(), dates)
    return dates
