from pathlib import Path
import numpy as np
import rasterio
import rasterio.shutil
from rasterio.enums import Resampling
from rasterio.transform import from_bounds


def write_cog(
    array_2d: np.ndarray,
    lats: np.ndarray,
    lons: np.ndarray,
    out_path: Path,
    half_res: float = 0.125,
    overviews: list[int] | None = None,
):
    """Writes a 256x256 tiled, Deflate-compressed Cloud-Optimized GeoTIFF in EPSG:4326."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    height, width = array_2d.shape

    transform = from_bounds(
        west=float(lons[0]) - half_res,
        south=float(lats[-1]) - half_res,
        east=float(lons[-1]) + half_res,
        north=float(lats[0]) + half_res,
        width=width,
        height=height,
    )

    tmp_tif = out_path.with_suffix(".raw.tif")
    profile = {
        "driver": "GTiff",
        "height": height,
        "width": width,
        "count": 1,
        "dtype": "float32",
        "crs": "EPSG:4326",
        "transform": transform,
        "tiled": True,
        "blockxsize": 256,
        "blockysize": 256,
        "compress": "DEFLATE",
        "predictor": 3,
        "nodata": -9999.0,
    }

    clean = np.where(np.isfinite(array_2d), array_2d, -9999.0).astype(np.float32)

    # Multi-resolution pyramid: [2, 4, 8, 16] for planetary global rasters (width >= 1000)
    # to support lightning-fast zoom level 0-3 rendering from a single 256x256 block.
    if overviews is None:
        overviews = [2, 4, 8, 16] if width >= 1000 else [2, 4, 8]

    with rasterio.open(tmp_tif, "w", **profile) as dst:
        dst.write(clean, 1)
        dst.build_overviews(overviews, Resampling.average)
        dst.update_tags(ns="rio_overview", resampling="average")

    rasterio.shutil.copy(tmp_tif, out_path, driver="COG", blocksize=256, overview_resampling="average")

    tmp_tif.unlink(missing_ok=True)
