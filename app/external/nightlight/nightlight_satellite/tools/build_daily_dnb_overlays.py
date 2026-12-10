"""Build one NOAA-21 DNB night-light basemap for each source date."""

from __future__ import annotations

import json
import math
import re
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import numpy as np
import rasterio
from netCDF4 import Dataset
from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from tools.build_original_dnb_overlay import (  # noqa: E402
    DISPLAY_MAX_NW,
    DISPLAY_MIN_NW,
    DISPLAY_SMOOTHING_MIN_WEIGHT,
    DISPLAY_SMOOTHING_SIGMA_CELLS,
    NIGHTLIGHT_COLORMAP,
    OVERLAY_RESOLUTION_DEG,
    PIXEL_STRIDE,
    matching_geo_file,
    project_mosaic_to_web_mercator,
    read_config,
    smooth_display_mosaic,
    source_pairs,
    source_coverage,
)


SATELLITE_PRODUCTS = {
    "NOAA20": ("VJ102DNB", "VJ103DNB"),
    "NOAA21": ("VJ202DNB", "VJ203DNB"),
}


def source_date(path: Path) -> str:
    """Convert a source folder such as 2026-232 to an ISO calendar date."""
    year, day_of_year = path.name.split("-", 1)
    return datetime.strptime(f"{year}-{day_of_year}", "%Y-%j").date().isoformat()


def clip_bounds(
    source_bounds: tuple[float, float, float, float],
    display_bounds: tuple[float, float, float, float],
) -> tuple[float, float, float, float] | None:
    """Keep daily rasters inside the India/economic study extent.

    Some geolocation swaths contain a broad edge extent. Rendering that full
    extent creates unnecessarily huge PNGs even though the UI only displays
    the configured India project areas.
    """
    west, south, east, north = source_bounds
    display_west, display_south, display_east, display_north = display_bounds
    clipped = (
        max(west, display_west),
        max(south, display_south),
        min(east, display_east),
        min(north, display_north),
    )
    return clipped if clipped[0] < clipped[2] and clipped[1] < clipped[3] else None


def build_mosaic(
    pairs: list[tuple[Path, Path, str]],
    bounds: tuple[float, float, float, float],
    label: str,
):
    west, south, east, north = bounds
    width = int(math.ceil((east - west) / OVERLAY_RESOLUTION_DEG))
    height = int(math.ceil((north - south) / OVERLAY_RESOLUTION_DEG))
    mosaic = np.zeros((height, width), dtype=np.float32)
    hits = np.zeros((height, width), dtype=np.uint16)
    sources: list[str] = []

    satellites: set[str] = set()
    for index, (dnb_path, geo_path, satellite) in enumerate(pairs, start=1):
        satellites.add(satellite)
        with Dataset(str(dnb_path), "r") as dnb_dataset, Dataset(str(geo_path), "r") as geo_dataset:
            radiance = np.asarray(
                np.ma.filled(
                    dnb_dataset.groups["observation_data"].variables["DNB_observations"][::PIXEL_STRIDE, ::PIXEL_STRIDE],
                    np.nan,
                ),
                dtype=np.float32,
            )
            latitude = np.asarray(
                np.ma.filled(
                    geo_dataset.groups["geolocation_data"].variables["latitude"][::PIXEL_STRIDE, ::PIXEL_STRIDE],
                    np.nan,
                ),
                dtype=np.float32,
            )
            longitude = np.asarray(
                np.ma.filled(
                    geo_dataset.groups["geolocation_data"].variables["longitude"][::PIXEL_STRIDE, ::PIXEL_STRIDE],
                    np.nan,
                ),
                dtype=np.float32,
            )

        rows = min(radiance.shape[0], latitude.shape[0], longitude.shape[0])
        columns = min(radiance.shape[1], latitude.shape[1], longitude.shape[1])
        radiance, latitude, longitude = radiance[:rows, :columns], latitude[:rows, :columns], longitude[:rows, :columns]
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
        if np.any(valid):
            grid_rows = ((north - latitude[valid]) / OVERLAY_RESOLUTION_DEG).astype(np.int32)
            grid_columns = ((longitude[valid] - west) / OVERLAY_RESOLUTION_DEG).astype(np.int32)
            inside = (
                (grid_rows >= 0) & (grid_rows < height)
                & (grid_columns >= 0) & (grid_columns < width)
            )
            grid_rows, grid_columns = grid_rows[inside], grid_columns[inside]
            values = radiance[valid][inside]
            np.maximum.at(mosaic, (grid_rows, grid_columns), values)
            np.add.at(hits, (grid_rows, grid_columns), 1)
            sources.extend([dnb_path.name, geo_path.name])
        print(f"{label}: processed {index}/{len(pairs)} source DNB files", flush=True)

    if not np.any(mosaic > 0):
        raise RuntimeError(f"No original DNB pixels found for {label}")
    return mosaic, hits, sources, width, height, sorted(satellites)


def write_daily_output(
    output_root: Path,
    night_id: str,
    bounds: tuple[float, float, float, float],
    mosaic: np.ndarray,
    hits: np.ndarray,
    sources: list[str],
    configured_bounds: list[float],
    satellites: list[str],
    quality_metadata: dict | None = None,
) -> dict:
    target = output_root / "daily" / night_id
    target.mkdir(parents=True, exist_ok=True)
    west, south, east, north = bounds
    projected_mosaic, projected_transform, projected_bounds = project_mosaic_to_web_mercator(
        mosaic,
        bounds,
    )
    height, width = projected_mosaic.shape

    display_mosaic = projected_mosaic if quality_metadata else smooth_display_mosaic(projected_mosaic)
    display_max = float(quality_metadata.get("high_min_nW", 30.0)) if quality_metadata else DISPLAY_MAX_NW
    radiance_nw = np.maximum(display_mosaic, 0) * 1e9
    normalized = np.clip(
        (radiance_nw - DISPLAY_MIN_NW) / max(display_max - DISPLAY_MIN_NW, 1e-9),
        0,
        1,
    )
    normalized[display_mosaic <= 0] = 0
    rgba = (NIGHTLIGHT_COLORMAP(normalized) * 255).astype(np.uint8)
    rgba[..., 3] = np.where(display_mosaic > 0, (70 + normalized * 185).astype(np.uint8), 0)
    basemap_rgba = rgba.copy()
    basemap_rgba[..., 3] = 255
    if quality_metadata:
        basemap_rgba[..., 3] = np.where(projected_mosaic > 0, 255, 0)

    basemap_path = target / "night_light_basemap.png"
    overlay_path = target / "original_dnb_range.png"
    geotiff_path = target / "original_dnb_range.tif"
    metadata_path = target / "night_light_basemap.json"
    Image.fromarray(rgba, mode="RGBA").save(overlay_path, optimize=True)
    Image.fromarray(basemap_rgba, mode="RGBA").save(basemap_path, optimize=True)
    with rasterio.open(
        geotiff_path,
        "w",
        driver="GTiff",
        height=height,
        width=width,
        count=1,
        dtype="float32",
        transform=projected_transform,
        crs="EPSG:3857",
        nodata=0.0,
        compress="deflate",
        tiled=True,
        blockxsize=256,
        blockysize=256,
    ) as raster:
        raster.write(projected_mosaic, 1)
        raster.set_band_description(1, "Quality-accepted DNB radiance, W/cm²/sr" if quality_metadata else "Original NOAA-21 DNB radiance, W/cm²/sr")
        if quality_metadata:
            raster.update_tags(quality_filtered="true", quality_version=quality_metadata["quality_version"])

    satellite_label = "+".join(satellites) if satellites else "unknown"
    product_labels = [SATELLITE_PRODUCTS[satellite][0] for satellite in satellites if satellite in SATELLITE_PRODUCTS]
    geo_product_labels = [SATELLITE_PRODUCTS[satellite][1] for satellite in satellites if satellite in SATELLITE_PRODUCTS]
    metadata = {
        "name": f"{satellite_label} DNB radiance night-light basemap · {night_id}",
        "night_id": night_id,
        "image": basemap_path.name,
        "overlay_image": overlay_path.name,
        "geotiff": geotiff_path.name,
        "bounds": [west, south, east, north],
        "crs": "EPSG:3857",
        "source_crs": "EPSG:4326",
        "bounds_crs": "EPSG:4326",
        "width": width,
        "height": height,
        "grid_resolution_degrees": OVERLAY_RESOLUTION_DEG,
        "web_resolution_m": OVERLAY_RESOLUTION_DEG * 111320.0,
        "projected_bounds_m": list(projected_bounds),
        "satellites": satellites,
        "source_product": "+".join(product_labels),
        "source_geolocation_product": "+".join(geo_product_labels),
        "source_pixel_stride": PIXEL_STRIDE,
        "source_granule_count": len(sources) // 2,
        "source_granules": sources,
        "configured_region_bbox": configured_bounds,
        "source_coverage_bounds": [west, south, east, north],
        "covered_cells": int(np.count_nonzero(hits)),
        "stretch": {
            "method": "linear fixed min/max display stretch (QGIS-style)",
            "display_min_nW_cm2_sr": DISPLAY_MIN_NW,
            "display_max_nW_cm2_sr": display_max,
            "raw_units": "W/cm²/sr",
            "display_units": "nW/cm²/sr",
            "smoothing": "normalized Gaussian display smoothing",
            "smoothing_sigma_cells": DISPLAY_SMOOTHING_SIGMA_CELLS,
            "smoothing_min_weight": DISPLAY_SMOOTHING_MIN_WEIGHT,
            "palette": "dark navy / blue-violet / warm white",
        },
        "basemap_note": f"Daily {satellite_label} DNB radiance from matched source files ({', '.join(product_labels)}/{', '.join(geo_product_labels)}). The radiance is max-composited on a WGS84 grid, then warped to EPSG:3857 before the GeoTIFF and visual PNG are written. The raw GeoTIFF is unsmoothed; smoothing is applied only to the visual PNG.",
    }
    if quality_metadata:
        metadata.update(quality_metadata)
        metadata["source_pixel_stride"] = 1
        metadata["stretch"]["smoothing"] = "none; rejected and unobserved cells remain transparent"
        metadata["stretch"]["smoothing_sigma_cells"] = 0
        metadata["basemap_note"] = "Quality-accepted observations only. Native grid medians are aggregated by median to the display grid. Rejected/cloud/moon-contaminated cells are not interpolated or filled."
    metadata_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    return metadata


def main() -> None:
    config = read_config()
    output_root = Path(config["nas_output_root"]) / "data/overlays"
    configured_bounds = [float(value) for value in config["region_bbox"]]
    display_bounds_values = config.get("supporting_reference_bbox") or configured_bounds
    display_bounds = tuple(float(value) for value in display_bounds_values)
    requested_years = {value for value in sys.argv[1:] if re.fullmatch(r"\d{4}", value)}
    configured_roots = config.get("nas_input_roots") or {}
    fallback_root = Path(config["nas_input_root"])
    grouped: dict[str, list[tuple[Path, Path, str]]] = defaultdict(list)
    for satellite, (dnb_product, geo_product) in SATELLITE_PRODUCTS.items():
        root_value = configured_roots.get(satellite) if isinstance(configured_roots, dict) else None
        input_root = Path(root_value or fallback_root)
        if not input_root.is_dir():
            continue
        for dnb_path in sorted(input_root.rglob(f"{dnb_product}*.nc")):
            if not re.fullmatch(r"\d{4}-\d{3}", dnb_path.parent.name):
                continue
            parts = dnb_path.name.split(".")
            if len(parts) < 3:
                continue
            geo_matches = sorted(dnb_path.parent.glob(f"{geo_product}.{parts[1]}.{parts[2]}*.nc"))
            if geo_matches:
                grouped[source_date(dnb_path.parent)].append((dnb_path, geo_matches[0], satellite))

    if not grouped:
        raise RuntimeError("No matched NOAA-20/NOAA-21 DNB/geolocation source pairs were found")

    manifest = []
    for night_id, day_pairs in sorted(grouped.items()):
        if requested_years and night_id[:4] not in requested_years:
            continue
        existing = output_root / "daily" / night_id
        if "--missing-only" in sys.argv and all((existing / name).is_file() for name in (
            "night_light_basemap.json", "night_light_basemap.png", "original_dnb_range.tif",
        )):
            metadata = json.loads((existing / "night_light_basemap.json").read_text())
            manifest.append({key: metadata.get(key) for key in (
                "night_id", "satellites", "source_granule_count", "covered_cells", "bounds",
            )})
            print(f"{night_id}: daily DNB layer already available", flush=True)
            continue
        source_bounds = source_coverage([(dnb_path, geo_path) for dnb_path, geo_path, _ in day_pairs])
        bounds = clip_bounds(source_bounds, display_bounds)
        if bounds is None:
            print(f"{night_id}: no source coverage in the configured display extent", flush=True)
            continue
        try:
            mosaic, hits, sources, _, _, satellites = build_mosaic(day_pairs, bounds, night_id)
        except RuntimeError as exc:
            print(f"{night_id}: {exc}; skipping empty daily overlay", flush=True)
            continue
        metadata = write_daily_output(output_root, night_id, bounds, mosaic, hits, sources, configured_bounds, satellites)
        manifest.append({
            "night_id": night_id,
            "satellites": satellites,
            "source_granule_count": metadata["source_granule_count"],
            "covered_cells": metadata["covered_cells"],
            "bounds": metadata["bounds"],
        })

    daily_root = output_root / "daily"
    (daily_root / "manifest.json").write_text(json.dumps({"nights": manifest}, indent=2), encoding="utf-8")
    print(f"Saved {len(manifest)} daily DNB basemaps under {daily_root}")


if __name__ == "__main__":
    main()
