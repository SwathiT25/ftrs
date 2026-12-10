"""Geographic inspection layers, kept separate from accepted light detections."""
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

from .observation_quality import QUALITY_VERSION, REJECTION_FLAGS as FLAGS
from .preprocess import _get_variable
from .storage import output_root

LAYER_VERSION = "geographic-masks-v1"
RESOLUTION = 0.02
CLOUD_BITS = FLAGS["cloud_or_uncertain"] | FLAGS["cloud_unknown_or_unmatched"]
LEGEND = [
    {"label": "Cloud / uncertain clear", "color": "#c084fc", "layer": "cloud"},
    {"label": "Cloud coverage unknown", "color": "#94a3b8", "layer": "cloud"},
    {"label": "Bright moon", "color": "#f59e0b", "layer": "noise"},
    {"label": "Daylight", "color": "#fb7185", "layer": "noise"},
    {"label": "Invalid / unmatched QA", "color": "#94a3b8", "layer": "noise"},
    {"label": "Below noise floor", "color": "#22d3ee", "layer": "noise"},
]


def accumulate_flags(grid, longitude, latitude, flags, bounds, resolution=RESOLUTION):
    """OR every native observation into its geographic display cell, without sampling."""
    west, south, east, north = bounds
    valid = np.isfinite(longitude) & np.isfinite(latitude)
    valid &= (longitude >= west) & (longitude < east) & (latitude > south) & (latitude <= north)
    valid &= (flags != 0) & ((flags & FLAGS["outside_region"]) == 0)
    rows = np.floor((north - latitude[valid]) / resolution).astype(np.int32)
    cols = np.floor((longitude[valid] - west) / resolution).astype(np.int32)
    np.bitwise_or.at(grid, (rows, cols), flags[valid])


def rgba_masks(rejections, cloud):
    """Categorical colors; clear/unobserved pixels stay transparent, never smoothed."""
    cloud_rgba = np.zeros((*cloud.shape, 4), np.uint8)
    cloud_rgba[(cloud & FLAGS["cloud_unknown_or_unmatched"]) != 0] = [148,163,184,150]
    cloud_rgba[(cloud & FLAGS["cloud_or_uncertain"]) != 0] = [192,132,252,180]
    noise_rgba = np.zeros((*rejections.shape, 4), np.uint8)
    noise_rgba[(rejections & FLAGS["below_noise_floor"]) != 0] = [34,211,238,155]
    other = sum(FLAGS[name] for name in ("invalid_radiance", "bad_dnb_quality", "view_angle", "moon_metadata_unknown", "invalid_geolocation"))
    noise_rgba[(rejections & other) != 0] = [148,163,184,170]
    noise_rgba[(rejections & FLAGS["not_night"]) != 0] = [251,113,133,170]
    noise_rgba[(rejections & FLAGS["bright_moon"]) != 0] = [245,158,11,180]
    return cloud_rgba, noise_rgba


def _write_layers(folder, night, bounds, rejected, cloud, counts, signature):
    folder.mkdir(parents=True, exist_ok=True)
    height, width = rejected.shape
    west, south, east, north = bounds
    source_transform = from_origin(west, north, RESOLUTION, RESOLUTION)
    actual_bounds = array_bounds(height, width, source_transform)
    transform, projected_width, projected_height = calculate_default_transform(
        "EPSG:4326", "EPSG:3857", width, height, *actual_bounds, resolution=2226.4)
    bands = []
    for source in (rejected, cloud):
        destination = np.zeros((projected_height, projected_width), np.uint16)
        reproject(source, destination, src_transform=source_transform, src_crs="EPSG:4326",
                  dst_transform=transform, dst_crs="EPSG:3857", resampling=Resampling.nearest)
        bands.append(destination)
    with rasterio.open(folder/"quality_flags.tif", "w", driver="GTiff", height=projected_height,
                       width=projected_width, count=2, dtype="uint16", crs="EPSG:3857", transform=transform,
                       compress="deflate") as ds:
        ds.write(np.stack(bands))
        ds.set_band_description(1, "Rejection flags on DNB observations")
        ds.set_band_description(2, "Independent native cloud-mask flags")
        ds.update_tags(flag_meanings=json.dumps(FLAGS), quality_version=QUALITY_VERSION)
    for name, pixels in zip(("cloud_mask.png", "noise_mask.png"), rgba_masks(*bands)):
        Image.fromarray(pixels).save(folder/name)
    # Retain geographic grids for an exact OR composite of all dates.
    np.savez_compressed(folder/"geographic_flags.npz", rejected=rejected, cloud=cloud)
    geographic_bounds = transform_bounds("EPSG:3857", "EPSG:4326", *array_bounds(projected_height, projected_width, transform))
    metadata = {"night_id":night, "bounds":geographic_bounds, "projection_version":LAYER_VERSION,
                "quality_version":QUALITY_VERSION, "build_signature":signature, "legend":LEGEND,
                "rejected_by_reason":counts, "rejection_flags":FLAGS,
                "note":"Masks show presence of flagged source observations per 0.02° cell. Reasons and observations can overlap. Cloud mask is evaluated independently, including moon-rejected dates; unknown coverage is not clear sky. Raw radiance is inspection context; detections use quality-accepted observations."}
    temporary = folder/"metadata.json.tmp"
    temporary.write_text(json.dumps(metadata,indent=2))
    temporary.replace(folder/"metadata.json")
    return metadata


def build_quality_layers(config, report, progress=print):
    target = Path(config.get("quality_display_root") or output_root(config)/"data/quality_v2")
    root = target/"data/quality_layers"
    bounds = config.get("supporting_reference_bbox") or config["region_bbox"]
    west, south, east, north = bounds
    shape = (math.ceil((north-south)/RESOLUTION), math.ceil((east-west)/RESOLUTION))
    with (target/"manifests/pairing_manifest.csv").open() as handle:
        pairs = {(r["satellite"],r["night_id"],r["match_key"]):r for r in csv.DictReader(handle)}
    nights = sorted({record["night_id"] for record in report["granules"]})
    range_rejected, range_cloud = np.zeros(shape,np.uint16), np.zeros(shape,np.uint16)
    range_counts = {name:0 for name in FLAGS}
    for night in nights:
        records = [r for r in report["granules"] if r["night_id"] == night]
        folder = root/"daily"/night
        fingerprint = [LAYER_VERSION, bounds]
        for record in records:
            if not record.get("rejection_mask"): continue
            mask_path = Path(record["rejection_mask"])
            pair = pairs[(record["satellite"],night,record["match_key"])]
            for path in (mask_path,Path(pair["geo_resolved_path"]),Path(pair["cloud_mask_resolved_path"])):
                stat = path.stat()
                fingerprint.append((str(path),stat.st_mtime_ns,stat.st_size))
        signature = hashlib.sha256(json.dumps(fingerprint).encode()).hexdigest()
        cached = json.loads((folder/"metadata.json").read_text()) if (folder/"metadata.json").is_file() else {}
        if cached.get("build_signature") == signature and all((folder/name).is_file() for name in ("geographic_flags.npz","quality_flags.tif","cloud_mask.png","noise_mask.png")):
            with np.load(folder/"geographic_flags.npz") as data:
                rejected, cloud = data["rejected"], data["cloud"]
            counts = cached["rejected_by_reason"]
        else:
            rejected, cloud = np.zeros(shape,np.uint16), np.zeros(shape,np.uint16)
            counts = {name:sum(r.get("rejected_by_reason",{}).get(name,0) for r in records) for name in FLAGS}
            for record in records:
                if not record.get("rejection_mask"): continue
                pair = pairs[(record["satellite"],night,record["match_key"])]
                with Dataset(record["rejection_mask"]) as mask, Dataset(pair["geo_resolved_path"]) as geo:
                    variable = mask.variables["rejection_flags"]
                    r0,c0 = int(mask.row_offset), int(mask.col_offset)
                    for start in range(0,variable.shape[0],256):
                        stop = min(start+256,variable.shape[0])
                        selection = (slice(r0+start,r0+stop),slice(c0,c0+variable.shape[1]))
                        lat = np.ma.filled(geo.groups["geolocation_data"].variables["latitude"][selection],np.nan)
                        lon = np.ma.filled(geo.groups["geolocation_data"].variables["longitude"][selection],np.nan)
                        accumulate_flags(rejected,lon,lat,np.asarray(variable[start:stop,:],np.uint16),bounds)
                # Cloud context uses its own native geolocation, even when DNB
                # was already rejected for moon/daylight/noise. No pixel stretching.
                with Dataset(pair["cloud_mask_resolved_path"]) as ds:
                    variable = _get_variable(ds,"geophysical_data/Integer_Cloud_Mask")
                    if variable is None: variable = _get_variable(ds,"geophysical_data_hires/Integer_Cloud_Mask")
                    if variable is None: raise ValueError("Cloud confidence variable is missing")
                    for start in range(0,variable.shape[0],256):
                        selection = (slice(start,start+256),slice(None))
                        lat = np.ma.filled(ds.groups["geolocation_data"].variables["latitude"][selection],np.nan)
                        lon = np.ma.filled(ds.groups["geolocation_data"].variables["longitude"][selection],np.nan)
                        values = np.ma.filled(variable[selection],-1)
                        flags = np.zeros(values.shape,np.uint16)
                        flags[(values>=0)&(values<3)] = FLAGS["cloud_or_uncertain"]
                        flags[(values<0)|(values>3)] = FLAGS["cloud_unknown_or_unmatched"]
                        accumulate_flags(cloud,lon,lat,flags,bounds)
            _write_layers(folder,night,bounds,rejected,cloud,counts,signature)
        range_rejected |= rejected
        range_cloud |= cloud
        for name in FLAGS: range_counts[name] += counts[name]
        progress(f"INSPECTION MASK {night}: ready",flush=True) if progress is print else progress(f"INSPECTION MASK {night}: ready")
    _write_layers(root/"range","range",bounds,range_rejected,range_cloud,range_counts,LAYER_VERSION)
    (root/"index.json").write_text(json.dumps({"version":LAYER_VERSION,"dates":nights}))
    return nights
