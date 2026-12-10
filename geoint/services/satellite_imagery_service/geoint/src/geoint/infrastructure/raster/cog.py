"""Rasterio and rio-cogeo Cloud Optimized GeoTIFF (COG) generation adapter."""

from __future__ import annotations

import logging
import os
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict

from ...platform.config import get_settings

logger = logging.getLogger(__name__)


def raster_import_error() -> str | None:
    """Return an error message if COG translation dependencies are missing."""
    missing: list[str] = []
    for pkg in ("rasterio", "rio_cogeo", "PIL", "affine", "numpy"):
        try:
            __import__(pkg)
        except ImportError:
            missing.append(pkg)
    if missing:
        return f"Missing required COG dependencies: {', '.join(missing)}"
    return None


def atomic_write(dest: Path, writer_fn: Callable[[Path], None]) -> None:
    """Write to a sibling temporary file and atomically rename into place."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp_file = tempfile.NamedTemporaryFile(
        dir=dest.parent, prefix=f".{dest.name}.", delete=False
    )
    temp_path = Path(temp_file.name)
    temp_file.close()

    try:
        writer_fn(temp_path)
        os.replace(temp_path, dest)
    except Exception:
        try:
            temp_path.unlink(missing_ok=True)
        except Exception:
            pass
        raise


def build_cog(
    mosaic_id: int,
    png_path: Path,
    geotransform: Dict[str, float],
    dest_cog_path: Path,
) -> Path:
    """Wrap a mosaic PNG with stored affine geotransform and write a COG."""
    import numpy as np
    import rasterio
    from affine import Affine
    from PIL import Image
    from rio_cogeo.cogeo import cog_translate
    from rio_cogeo.profiles import cog_profiles

    with Image.open(png_path) as img:
        array = np.array(img.convert("RGB"))
    height, width, bands = array.shape

    transform = Affine.from_gdal(
        geotransform["top_left_x"],
        geotransform["pixel_size_x"],
        geotransform["rotation_x"],
        geotransform["top_left_y"],
        geotransform["rotation_y"],
        geotransform["pixel_size_y"],
    )

    def _write(tmp: Path) -> None:
        with rasterio.MemoryFile() as mem:
            with mem.open(
                driver="GTiff",
                height=height,
                width=width,
                count=bands,
                dtype=array.dtype,
                crs="EPSG:4326",
                transform=transform,
            ) as src:
                for band in range(bands):
                    src.write(array[:, :, band], band + 1)
            cog_translate(mem, str(tmp), cog_profiles.get("deflate"), in_memory=True, quiet=True)

    atomic_write(dest_cog_path, _write)
    return dest_cog_path

