"""Build map-ready rasters directly from NOAA-21 VJ202DNB radiance files."""

from __future__ import annotations

import json
import math
from pathlib import Path

import matplotlib
import numpy as np
import rasterio
import yaml
from netCDF4 import Dataset
from PIL import Image
from matplotlib.colors import LinearSegmentedColormap
from rasterio.transform import array_bounds, from_origin
from rasterio.warp import calculate_default_transform, reproject
from rasterio.enums import Resampling
from scipy.ndimage import gaussian_filter


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = PROJECT_ROOT / "service/config/config.yaml"
PIXEL_STRIDE = 8
OVERLAY_RESOLUTION_DEG = 0.02
WEB_CRS = "EPSG:3857"
SOURCE_CRS = "EPSG:4326"
# Keep the display density close to the source 0.02-degree grid while making
# the PNG pixels uniform in Web-Mercator metres. Leaflet image overlays place
# image pixels in the map's projected coordinate space; a geographic PNG
# therefore becomes visibly displaced/distorted against OSM/imagery at this
# extent unless it is warped first.
WEB_RESOLUTION_M = OVERLAY_RESOLUTION_DEG * 111320.0
# QGIS-style fixed linear display stretch. The source GeoTIFF is stored in
# W/cm²/sr, while the DNB values are rendered in nW/cm²/sr for readability.
DISPLAY_MIN_NW = 0.0
DISPLAY_MAX_NW = 10.0
DISPLAY_SMOOTHING_SIGMA_CELLS = 1.0
DISPLAY_SMOOTHING_MIN_WEIGHT = 0.05
NIGHTLIGHT_COLORMAP = LinearSegmentedColormap.from_list(
    "nightlight_blue_white",
    [
        (0.00, "#02040d"),
        (0.16, "#07132d"),
        (0.34, "#172b59"),
        (0.52, "#40366d"),
        (0.68, "#765578"),
        (0.82, "#bd827f"),
        (0.93, "#edc38b"),
        (1.00, "#fff8d9"),
    ],
)


def read_config() -> dict:
    return yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}


def matching_geo_file(dnb_path: Path) -> Path | None:
    parts = dnb_path.name.split(".")
    if len(parts) < 3:
        return None
    matches = sorted(dnb_path.parent.glob(f"VJ203DNB.{parts[1]}.{parts[2]}*.nc"))
    return matches[0] if matches else None


def read_variable(dataset: Dataset, group_name: str, variable_name: str) -> np.ndarray:
    raw = dataset.groups[group_name].variables[variable_name][::PIXEL_STRIDE, ::PIXEL_STRIDE]
    return np.asarray(np.ma.filled(raw, np.nan), dtype=np.float32)


def source_pairs(input_root: Path) -> list[tuple[Path, Path]]:
    pairs: list[tuple[Path, Path]] = []
    for dnb_path in sorted(input_root.glob("2026-*/VJ202DNB*.nc")):
        geo_path = matching_geo_file(dnb_path)
        if geo_path is not None:
            pairs.append((dnb_path, geo_path))
    return pairs


def source_coverage(pairs: list[tuple[Path, Path]]) -> tuple[float, float, float, float]:
    west, south = float("inf"), float("inf")
    east, north = float("-inf"), float("-inf")
    for _, geo_path in pairs:
        with Dataset(str(geo_path), "r") as geo_dataset:
            latitude = read_variable(geo_dataset, "geolocation_data", "latitude")
            longitude = read_variable(geo_dataset, "geolocation_data", "longitude")
        valid = np.isfinite(latitude) & np.isfinite(longitude)
        if np.any(valid):
            west = min(west, float(np.min(longitude[valid])))
            south = min(south, float(np.min(latitude[valid])))
            east = max(east, float(np.max(longitude[valid])))
            north = max(north, float(np.max(latitude[valid])))
    if not np.isfinite(west + south + east + north):
        raise RuntimeError("No geolocated VJ202DNB coverage was found")
    # Round outwards so the image bounds contain every source pixel.
    west = math.floor(west / OVERLAY_RESOLUTION_DEG) * OVERLAY_RESOLUTION_DEG
    south = math.floor(south / OVERLAY_RESOLUTION_DEG) * OVERLAY_RESOLUTION_DEG
    east = math.ceil(east / OVERLAY_RESOLUTION_DEG) * OVERLAY_RESOLUTION_DEG
    north = math.ceil(north / OVERLAY_RESOLUTION_DEG) * OVERLAY_RESOLUTION_DEG
    return west, south, east, north


def smooth_display_mosaic(mosaic: np.ndarray) -> np.ndarray:
    """Fill the sparse sampling texture for the visual PNG only.

    The raw GeoTIFF remains the max-composited mosaic. A normalized Gaussian
    average makes the browser basemap look like a continuous raster instead
    of exposing every skipped detector/grid cell as a dot.
    """
    valid = mosaic > 0
    weighted = gaussian_filter(
        np.where(valid, mosaic, 0).astype(np.float32),
        sigma=DISPLAY_SMOOTHING_SIGMA_CELLS,
    )
    weights = gaussian_filter(
        valid.astype(np.float32),
        sigma=DISPLAY_SMOOTHING_SIGMA_CELLS,
    )
    display = np.zeros_like(mosaic, dtype=np.float32)
    np.divide(weighted, weights, out=display, where=weights >= DISPLAY_SMOOTHING_MIN_WEIGHT)
    return display


def project_mosaic_to_web_mercator(
    mosaic: np.ndarray,
    bounds: tuple[float, float, float, float],
) -> tuple[np.ndarray, rasterio.Affine, tuple[float, float, float, float]]:
    """Warp the geographic mosaic into the projection used by web maps.

    ``bounds`` remain geographic WGS84 coordinates for Leaflet's
    ``imageOverlay`` API, while the returned pixels are evenly spaced in
    EPSG:3857. This makes the image's internal pixel geometry agree with the
    OSM/imagery layers instead of treating latitude as a linear screen axis.
    """
    west, south, east, north = bounds
    source_transform = from_origin(
        west,
        north,
        (east - west) / mosaic.shape[1],
        (north - south) / mosaic.shape[0],
    )
    destination_transform, destination_width, destination_height = calculate_default_transform(
        SOURCE_CRS,
        WEB_CRS,
        mosaic.shape[1],
        mosaic.shape[0],
        left=west,
        bottom=south,
        right=east,
        top=north,
        resolution=(WEB_RESOLUTION_M, WEB_RESOLUTION_M),
    )
    projected = np.zeros((destination_height, destination_width), dtype=np.float32)
    reproject(
        source=mosaic.astype(np.float32, copy=False),
        destination=projected,
        src_transform=source_transform,
        src_crs=SOURCE_CRS,
        src_nodata=0.0,
        dst_transform=destination_transform,
        dst_crs=WEB_CRS,
        dst_nodata=0.0,
        resampling=Resampling.nearest,
        num_threads=2,
    )
    projected_bounds = array_bounds(destination_height, destination_width, destination_transform)
    return projected, destination_transform, projected_bounds


def main() -> None:
    config = read_config()
    input_root = Path(config["nas_input_root"])
    output_root = Path(config["nas_output_root"]) / "data/overlays"
    output_root.mkdir(parents=True, exist_ok=True)

    pairs = source_pairs(input_root)
    if not pairs:
        raise RuntimeError("No matched VJ202DNB/VJ203DNB source pairs were found")
    configured_bounds = [float(value) for value in config["region_bbox"]]
    west, south, east, north = source_coverage(pairs)
    width = int(math.ceil((east - west) / OVERLAY_RESOLUTION_DEG))
    height = int(math.ceil((north - south) / OVERLAY_RESOLUTION_DEG))
    mosaic = np.zeros((height, width), dtype=np.float32)
    hits = np.zeros((height, width), dtype=np.uint16)
    sources: list[str] = []

    for index, (dnb_path, geo_path) in enumerate(pairs, start=1):
        with Dataset(str(dnb_path), "r") as dnb_dataset, Dataset(str(geo_path), "r") as geo_dataset:
            radiance = read_variable(dnb_dataset, "observation_data", "DNB_observations")
            latitude = read_variable(geo_dataset, "geolocation_data", "latitude")
            longitude = read_variable(geo_dataset, "geolocation_data", "longitude")

        rows = min(radiance.shape[0], latitude.shape[0], longitude.shape[0])
        columns = min(radiance.shape[1], latitude.shape[1], longitude.shape[1])
        radiance = radiance[:rows, :columns]
        latitude = latitude[:rows, :columns]
        longitude = longitude[:rows, :columns]
        valid = (
            np.isfinite(radiance)
            & (radiance > 0)
            & np.isfinite(latitude)
            & np.isfinite(longitude)
            & (latitude >= south)
            & (latitude <= north)
            & (longitude >= west)
            & (longitude <= east)
        )
        if not np.any(valid):
            continue

        grid_rows = ((north - latitude[valid]) / OVERLAY_RESOLUTION_DEG).astype(np.int32)
        grid_columns = ((longitude[valid] - west) / OVERLAY_RESOLUTION_DEG).astype(np.int32)
        inside = (
            (grid_rows >= 0) & (grid_rows < height)
            & (grid_columns >= 0) & (grid_columns < width)
        )
        grid_rows = grid_rows[inside]
        grid_columns = grid_columns[inside]
        values = radiance[valid][inside]
        np.maximum.at(mosaic, (grid_rows, grid_columns), values)
        np.add.at(hits, (grid_rows, grid_columns), 1)
        sources.extend([dnb_path.name, geo_path.name])
        print(f"Processed {index}/{len(pairs)} source DNB files", flush=True)

    valid_values = mosaic[mosaic > 0]
    if valid_values.size == 0:
        raise RuntimeError("No original DNB pixels intersected the configured region")

    # Warp before rendering. The raw GeoTIFF and the visual PNG now share the
    # same Web-Mercator pixel geometry used by the browser basemap.
    projected_mosaic, projected_transform, projected_bounds = project_mosaic_to_web_mercator(
        mosaic,
        (west, south, east, north),
    )

    # Match the QGIS renderer: fixed Min = 0 and Max = 10 nW/cm²/sr.
    # Values above 10 are intentionally clipped to the brightest colour.
    display_mosaic = smooth_display_mosaic(projected_mosaic)
    radiance_nw = np.maximum(display_mosaic, 0) * 1e9
    normalized = np.clip(
        (radiance_nw - DISPLAY_MIN_NW) / max(DISPLAY_MAX_NW - DISPLAY_MIN_NW, 1e-9),
        0,
        1,
    )
    normalized[display_mosaic <= 0] = 0

    rgba = (NIGHTLIGHT_COLORMAP(normalized) * 255).astype(np.uint8)
    display_mask = display_mosaic > 0
    rgba[..., 3] = np.where(display_mask, (70 + normalized * 185).astype(np.uint8), 0)

    png_path = output_root / "original_dnb_range.png"
    tif_path = output_root / "original_dnb_range.tif"
    metadata_path = output_root / "original_dnb_range.json"
    Image.fromarray(rgba, mode="RGBA").save(png_path, optimize=True)

    # This is the same VJ202DNB radiance mosaic rendered as an opaque map
    # background.  The transparent version above remains useful as an
    # optional overlay; this version can be selected as the Leaflet base map.
    basemap_rgba = rgba.copy()
    basemap_rgba[..., 3] = 255
    basemap_png_path = output_root / "night_light_basemap.png"
    Image.fromarray(basemap_rgba, mode="RGBA").save(basemap_png_path, optimize=True)
    with rasterio.open(
        tif_path,
        "w",
        driver="GTiff",
        height=projected_mosaic.shape[0],
        width=projected_mosaic.shape[1],
        count=1,
        dtype="float32",
        crs=WEB_CRS,
        transform=projected_transform,
        nodata=0.0,
        compress="deflate",
        tiled=True,
        blockxsize=256,
        blockysize=256,
    ) as raster:
        raster.write(projected_mosaic, 1)
        raster.set_band_description(1, "Original NOAA-21 DNB radiance, W/cm²/sr")

    metadata = {
        "name": "Original NOAA-21 DNB range overlay",
        "image": png_path.name,
        "geotiff": tif_path.name,
        "bounds": [west, south, east, north],
        "crs": WEB_CRS,
        "source_crs": SOURCE_CRS,
        "bounds_crs": SOURCE_CRS,
        "width": int(projected_mosaic.shape[1]),
        "height": int(projected_mosaic.shape[0]),
        "grid_resolution_degrees": OVERLAY_RESOLUTION_DEG,
        "web_resolution_m": WEB_RESOLUTION_M,
        "projected_bounds_m": list(projected_bounds),
        "source_pixel_stride": PIXEL_STRIDE,
        "source_granule_count": len(sources) // 2,
        "source_granules": sources,
        "configured_region_bbox": configured_bounds,
        "source_coverage_bounds": [west, south, east, north],
        "stretch": {
            "method": "linear fixed min/max display stretch (QGIS-style)",
            "display_min_nW_cm2_sr": DISPLAY_MIN_NW,
            "display_max_nW_cm2_sr": DISPLAY_MAX_NW,
            "raw_units": "W/cm²/sr",
            "display_units": "nW/cm²/sr",
            "smoothing": "normalized Gaussian display smoothing",
            "smoothing_sigma_cells": DISPLAY_SMOOTHING_SIGMA_CELLS,
            "palette": "dark navy / blue-violet / warm white",
        },
        "overlay_note": "Original DNB radiance pixels were geolocated with the matching VJ203DNB files and max-composited into the configured region. Gaussian smoothing is applied only to the visual PNG; the GeoTIFF remains the unsmoothed radiance mosaic.",
    }
    metadata_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    basemap_metadata = {
        "name": "NOAA-21 DNB radiance night-light basemap",
        "image": basemap_png_path.name,
        "geotiff": tif_path.name,
        "bounds": [west, south, east, north],
        "crs": WEB_CRS,
        "source_crs": SOURCE_CRS,
        "bounds_crs": SOURCE_CRS,
        "width": int(projected_mosaic.shape[1]),
        "height": int(projected_mosaic.shape[0]),
        "grid_resolution_degrees": OVERLAY_RESOLUTION_DEG,
        "web_resolution_m": WEB_RESOLUTION_M,
        "projected_bounds_m": list(projected_bounds),
        "source_product": "VJ202DNB",
        "source_geolocation_product": "VJ203DNB",
        "source_pixel_stride": PIXEL_STRIDE,
        "source_granule_count": len(sources) // 2,
        "source_granules": sources,
        "stretch": metadata["stretch"],
        "basemap_note": "Rendered directly from every matched VJ202DNB DNB_observations swath after geolocation with matching VJ203DNB latitude/longitude. Radiance is max-composited on a 0.02-degree WGS84 grid, then warped to EPSG:3857 before both the GeoTIFF and visual PNG are written. The PNG is therefore suitable for Leaflet imageOverlay alignment with OSM/imagery; the GeoTIFF stores the unsmoothed radiance mosaic in W/cm²/sr.",
    }
    (output_root / "night_light_basemap.json").write_text(json.dumps(basemap_metadata, indent=2), encoding="utf-8")
    print(f"Saved PNG: {png_path}")
    print(f"Saved basemap PNG: {basemap_png_path}")
    print(f"Saved GeoTIFF: {tif_path}")
    print(f"Saved metadata: {metadata_path}")
    print(f"Stretch nW/cm²/sr range: {DISPLAY_MIN_NW:.1f} to {DISPLAY_MAX_NW:.1f}; covered cells: {int(np.count_nonzero(hits))}")


if __name__ == "__main__":
    main()
