"""Build smooth map-ready rasters for each date from processed NOAA-21 radiance files."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import rasterio
import yaml
from netCDF4 import Dataset
from PIL import Image
from matplotlib.colors import LinearSegmentedColormap
from rasterio.transform import from_origin
from rasterio.warp import calculate_default_transform, reproject
from rasterio.enums import Resampling
from scipy.ndimage import gaussian_filter


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = PROJECT_ROOT / "service/config/config.yaml"

# Configuration for the smooth layer
OVERLAY_RESOLUTION_DEG = 0.02
WEB_CRS = "EPSG:3857"
SOURCE_CRS = "EPSG:4326"
WEB_RESOLUTION_M = OVERLAY_RESOLUTION_DEG * 111320.0

# QGIS-style fixed linear display stretch.
DISPLAY_MIN_NW = 0.0
DISPLAY_MAX_NW = 10.0
DISPLAY_SMOOTHING_SIGMA_CELLS = 1.0
DISPLAY_SMOOTHING_MIN_WEIGHT = 0.05

# NEW COLORMAP: Black -> Orange -> Yellow
SMOOTH_COLORMAP = LinearSegmentedColormap.from_list(
    "smooth_dnb_orange_yellow",
    [
        (0.00, "#000000"), # Black
        (0.40, "#FF8C00"), # Dark Orange
        (0.70, "#FFA500"), # Orange
        (1.00, "#FFFF00"), # Yellow
    ],
)


def read_config() -> dict:
    return yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}


def smooth_display_mosaic(mosaic: np.ndarray) -> np.ndarray:
    valid = mosaic > 0
    weighted = gaussian_filter(np.where(valid, mosaic, 0).astype(np.float32), sigma=DISPLAY_SMOOTHING_SIGMA_CELLS)
    weights = gaussian_filter(valid.astype(np.float32), sigma=DISPLAY_SMOOTHING_SIGMA_CELLS)
    display = np.zeros_like(mosaic, dtype=np.float32)
    np.divide(weighted, weights, out=display, where=weights >= DISPLAY_SMOOTHING_MIN_WEIGHT)
    return display


def main() -> None:
    config = read_config()
    input_root = PROJECT_ROOT / "data/processed"
    output_root = PROJECT_ROOT / "data/overlays_smooth"
    output_root.mkdir(parents=True, exist_ok=True)

    nc_files = sorted(input_root.glob("NOAA21_*.nc"))
    if not nc_files:
        raise RuntimeError(f"No processed .nc files found in {input_root}")

    # Using the bbox from config: [lon_min, lat_min, lon_max, lat_max]
    west, south, east, north = config["region_bbox"]
    
    print(f"Found {len(nc_files)} files. Processing each date individually...")

    for nc_path in nc_files:
        # Extract date from filename (e.g., NOAA21_2026-08-20.nc -> 2026-08-20)
        date_str = nc_path.stem.split("_")[1]
        print(f"  -> Processing {date_str}...")

        with Dataset(str(nc_path), 'r') as ds:
            lat = ds.variables['lat'][:]
            lon = ds.variables['lon'][:]
            rad = ds.variables['rad_nW'][:]

        # 1. Create a regular grid for this file's coverage within the AOI
        grid_w = int(math.ceil((east - west) / OVERLAY_RESOLUTION_DEG))
        grid_h = int(math.ceil((north - south) / OVERLAY_RESOLUTION_DEG))
        mosaic = np.zeros((grid_h, grid_w), dtype=np.float32)

        # 2. Bin the data into the regular grid
        row_idx = ((north - lat) / OVERLAY_RESOLUTION_DEG).astype(int)
        col_idx = ((lon - west) / OVERLAY_RESOLUTION_DEG).astype(int)
        
        valid = (row_idx >= 0) & (row_idx < grid_h) & \
                (col_idx >= 0) & (col_idx < grid_w) & \
                (np.isfinite(rad))
        
        if np.any(valid):
            np.maximum.at(mosaic, (row_idx[valid], col_idx[valid]), rad[valid])

        if not np.any(mosaic > 0):
            print(f"     No data for {date_str} in AOI, skipping.")
            continue

        # 3. Project to Web Mercator
        source_transform = from_origin(west, north, (east - west) / grid_w, (north - south) / grid_h)
        
        dest_transform, dest_w, dest_h = calculate_default_transform(
            SOURCE_CRS, WEB_CRS, grid_w, grid_h,
            left=west, bottom=south, right=east, top=north,
            resolution=(WEB_RESOLUTION_M, WEB_RESOLUTION_M)
        )
        
        projected_mosaic = np.zeros((dest_h, dest_w), dtype=np.float32)
        reproject(
            source=mosaic,
            destination=projected_mosaic,
            src_transform=source_transform,
            src_crs=SOURCE_CRS,
            dst_transform=dest_transform,
            dst_crs=WEB_CRS,
            resampling=Resampling.bilinear,
            dst_nodata=0.0
        )

        # 4. Color mapping & Smoothing
        display_mosaic = smooth_display_mosaic(projected_mosaic)
        radiance_nw = np.maximum(display_mosaic, 0) * 1e9
        normalized = np.clip((radiance_nw - DISPLAY_MIN_NW) / max(DISPLAY_MAX_NW - DISPLAY_MIN_NW, 1e-9), 0, 1)
        normalized[display_mosaic <= 0] = 0

        rgba = (SMOOTH_COLORMAP(normalized) * 255).astype(np.uint8)
        display_mask = display_mosaic > 0
        # Smooth transparency ramp: 120-255 alpha
        rgba[..., 3] = np.where(display_mask, (120 + normalized * 135).astype(np.uint8), 0)

        # 5. Save Files
        png_name = f"smooth_dnb_{date_str}.png"
        tif_name = f"smooth_dnb_{date_str}.tif"
        json_name = f"smooth_dnb_{date_str}.json"
        
        Image.fromarray(rgba, mode="RGBA").save(output_root / png_name, optimize=True)
        
        with rasterio.open(
            output_root / tif_name, "w", driver="GTiff", height=dest_h, width=dest_w,
            count=1, dtype="float32", crs=WEB_CRS, transform=dest_transform,
            nodata=0.0, compress="deflate", tiled=True
        ) as raster:
            raster.write(projected_mosaic, 1)

        metadata = {
            "date": date_str,
            "name": "Smooth Orange-Yellow DNB range overlay",
            "image": png_name,
            "geotiff": tif_name,
            "bounds": [west, south, east, north],
            "crs": WEB_CRS,
            "stretch": {"min_nW": DISPLAY_MIN_NW, "max_nW": DISPLAY_MAX_NW, "palette": "Black -> Orange -> Yellow"}
        }
        (output_root / json_name).write_text(json.dumps(metadata, indent=2), encoding="utf-8")

    print(f"\nSUCCESS! All files saved to: {output_root}")


if __name__ == "__main__":
    main()
