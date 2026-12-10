"""Native cloud-confidence classes and cloud screening for DNB candidates.

Confidence of clear sky is not a cloud optical-thickness measurement. Mixed
display cells are explicitly mixed; detection uses each DNB observation's own
geolocated cloud match, never the displayed cell's aggregate color.
"""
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

from .preprocess import _get_variable
from .storage import output_root

VERSION = "cloud-confidence-classes-v1"
RESOLUTION = 0.01
POLICIES = {"clear_or_probably_clear": [2, 3], "clear_only": [3], "probably_clear_only": [2]}
POLICY_NOTE = ("Candidate detection excludes cloudy, probably-cloudy and unknown cloud matches. "
               "Probably-clear observations remain unverified. Clear-sky confidence does not "
               "measure cloud thickness. Other QA advisories remain attached; accepted trends are separate.")
LEGEND = [
    {"value": 0, "label": "Cloudy · excluded", "color": "#ef4444"},
    {"value": 1, "label": "Probably cloudy · excluded", "color": "#f97316"},
    {"value": 2, "label": "Probably clear · candidate only", "color": "#facc15"},
    {"value": 3, "label": "Confident clear · cloud check passed", "color": "#2dd4bf"},
    {"value": -1, "label": "Unknown · excluded", "color": "#94a3b8"},
    {"value": "mixed", "label": "Mixed observations in display cell", "color": "#c084fc"},
]


def cloud_root(config):
    quality = Path(config.get("quality_display_root") or output_root(config) / "data/quality_v2")
    return quality / "data/cloud_confidence"


def accumulate_classes(grid, lon, lat, values, bounds, resolution=RESOLUTION):
    west, south, east, north = bounds
    valid = np.isfinite(lon) & np.isfinite(lat) & (lon >= west) & (lon < east) & (lat > south) & (lat <= north)
    known = np.isfinite(values) & (values >= 0) & (values <= 3) & (values == np.floor(values))
    bits = np.full(values.shape, 16, np.uint8)
    bits[known] = np.left_shift(1, values[known].astype(np.uint8))
    rows = np.floor((north - lat[valid]) / resolution).astype(int)
    cols = np.floor((lon[valid] - west) / resolution).astype(int)
    np.bitwise_or.at(grid, (rows, cols), bits[valid])
    return {str(code): int(np.count_nonzero(valid & (values == code))) for code in range(4)} | {"unknown": int(np.count_nonzero(valid & ~known))}


def class_colors(bits):
    rgba = np.zeros((*bits.shape, 4), np.uint8)
    for bit, color in ((1, [239, 68, 68, 175]), (2, [249, 115, 22, 155]),
                       (4, [250, 204, 21, 100]), (8, [45, 212, 191, 40]), (16, [148, 163, 184, 150])):
        rgba[bits == bit] = color
    mixed = (bits != 0) & ((bits & (bits - 1)) != 0)
    rgba[mixed] = [192, 132, 252, 110]
    return rgba


def publish(folder, night, grid, bounds, counts, signature):
    folder.mkdir(parents=True, exist_ok=True)
    west, south, east, north = bounds
    height, width = grid.shape
    source = from_origin(west, north, RESOLUTION, RESOLUTION)
    transform, pw, ph = calculate_default_transform("EPSG:4326", "EPSG:3857", width, height,
                                                   *array_bounds(height, width, source), resolution=1113.2)
    projected = np.zeros((ph, pw), np.uint8)
    reproject(grid, projected, src_transform=source, src_crs="EPSG:4326", dst_transform=transform,
              dst_crs="EPSG:3857", resampling=Resampling.nearest)
    temporary = folder / "cloud_classes.png.tmp"
    Image.fromarray(class_colors(projected)).save(temporary, format="PNG")
    temporary.replace(folder / "cloud_classes.png")
    temporary_tif = folder / "cloud_classes.tif.tmp"
    with rasterio.open(temporary_tif, "w", driver="GTiff", count=1, width=pw, height=ph,
                       dtype="uint8", crs="EPSG:3857", transform=transform, compress="deflate", nodata=0) as ds:
        ds.write(projected, 1)
        ds.update_tags(class_bits="1=cloudy 2=probably_cloudy 4=probably_clear 8=confident_clear 16=unknown; combined bits=mixed",
                       meaning="Clear-sky confidence, not optical thickness")
    temporary_tif.replace(folder / "cloud_classes.tif")
    np.savez_compressed(folder / "geographic_classes.npz", classes=grid)
    metadata = {"night_id": night, "projection_version": VERSION, "build_signature": signature,
                "bounds": transform_bounds("EPSG:3857", "EPSG:4326", *array_bounds(ph, pw, transform)),
                "legend": LEGEND, "native_class_counts": counts, "resolution_deg": RESOLUTION,
                "note": "Nighttime native cloud-confidence classes. Colors do not measure cloud thickness. Purple cells contain multiple classes/passes; transparent cells have no coverage. Detection screens each native DNB cloud match independently. Range combines all dates and is not a single weather snapshot."}
    temporary = folder / "metadata.json.tmp"
    temporary.write_text(json.dumps(metadata, indent=2)); temporary.replace(folder / "metadata.json")


def build_cloud_classes(config, nights=None, progress=print):
    root = cloud_root(config)
    quality = root.parent.parent
    report = json.loads((quality / "quality_report.json").read_text())
    bounds = config.get("supporting_reference_bbox") or config["region_bbox"]
    with (quality / "manifests/pairing_manifest.csv").open() as f:
        pairs = {(r["satellite"], r["night_id"], r["match_key"]): r for r in csv.DictReader(f)}
    records = [r for r in report["granules"] if r.get("pixels_in_region", 0) > 0]
    dates = sorted({r["night_id"] for r in records if not nights or r["night_id"] in nights})
    shape = (math.ceil((bounds[3] - bounds[1]) / RESOLUTION), math.ceil((bounds[2] - bounds[0]) / RESOLUTION))
    solar_min = config.get("solar_zenith_min_deg", 108)
    code_signature = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    for night in dates:
        sources = sorted({pairs[(r["satellite"], night, r["match_key"])]["cloud_mask_resolved_path"] for r in records if r["night_id"] == night})
        signature = hashlib.sha256(json.dumps([code_signature, bounds, solar_min,
                        [(p, Path(p).stat().st_mtime_ns, Path(p).stat().st_size) for p in sources]]).encode()).hexdigest()
        folder = root / "daily" / night
        metadata = json.loads((folder / "metadata.json").read_text()) if (folder / "metadata.json").is_file() else {}
        if metadata.get("build_signature") == signature and all((folder / name).is_file() for name in ("cloud_classes.png", "cloud_classes.tif", "geographic_classes.npz")):
            progress(f"CLOUD CLASSES {night}: cached", flush=True)
            continue
        grid = np.zeros(shape, np.uint8)
        counts = {**{str(i): 0 for i in range(4)}, "unknown": 0}
        for path in sources:
            with Dataset(path) as ds:
                var = _get_variable(ds, "geophysical_data/Integer_Cloud_Mask")
                if var is None: var = _get_variable(ds, "geophysical_data_hires/Integer_Cloud_Mask")
                geo = ds.groups["geolocation_data"].variables
                for start in range(0, var.shape[0], 256):
                    selection = np.s_[start:start + 256, :]
                    lat = np.asarray(np.ma.filled(geo["latitude"][selection], np.nan))
                    lon = np.asarray(np.ma.filled(geo["longitude"][selection], np.nan))
                    solar = np.asarray(np.ma.filled(geo["solar_zenith"][selection].astype(float), np.nan))
                    lat = np.where(np.isfinite(solar) & (solar >= solar_min), lat, np.nan)
                    values = np.asarray(np.ma.filled(var[selection], -1))
                    added = accumulate_classes(grid, lon, lat, values, bounds)
                    for k in counts: counts[k] += added[k]
            progress(f"CLOUD CLASSES {night}: {Path(path).name}", flush=True)
        publish(folder, night, grid, bounds, counts, signature)
        progress(f"CLOUD CLASSES {night}: COMPLETE", flush=True)
    # Rebuild the range from published dates, including dates built by earlier runs.
    all_metadata = sorted((root / "daily").glob("*/metadata.json"))
    combined = np.zeros(shape, np.uint8)
    counts = {**{str(i): 0 for i in range(4)}, "unknown": 0}
    for path in all_metadata:
        data = json.loads(path.read_text())
        if data.get("projection_version") != VERSION: continue
        with np.load(path.parent / "geographic_classes.npz") as stored: combined |= stored["classes"]
        for k in counts: counts[k] += data["native_class_counts"][k]
    if all_metadata:
        publish(root / "range", "range", combined, bounds, counts, VERSION)
    return dates
