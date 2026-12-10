"""The night as a real raster for the map (a Cloud-Optimized GeoTIFF of the radiance values), so the layer has the full raster symbology (bands, colour ramps, value range, stretch).

The delivered nightly GeoTIFF covers 25-180 E, 15 S-75 N (21600 x 37200 cells, tiled, no overviews: 220 MB): too slow to read from a browser at every zoom. This writes the WHOLE coverage
(the stitched night, not a cut-out) once per night and satellite version, drops cells under the lowest light that counts (they become no-data, so they are transparent), and adds overviews. The file is kept in the cache folder and served with range requests; the delivered file is never touched.
"""
from __future__ import annotations

from typing import Optional

import fcntl
import logging
import os
import threading
import uuid
from pathlib import Path

import numpy as np

from ..domain import VALID_MIN
from ..infrastructure import nas_paths
from . import intensity

logger = logging.getLogger(__name__)

STRIPE = 2048                              # rows read and cleaned at a time, so the whole 21600 x 37200 grid is never in memory at once
BLOCK = 512
STITCHED = "full"                         # part of the cache file name: the old India-only cut-outs are never reused


_BUILD = threading.Lock()                  # one build at a time: the map asks for the same night several times at once (the first request builds; the others wait and then find the file)


def cog_path(day, satellite: Optional[str] = None) -> Path:
    """The COG of a night over the whole delivered coverage (built on first use). LookupError when the night is not there."""
    best = intensity._best(day, satellite)
    f = intensity.cache_dir() / f"{intensity._stem(best)}_{STITCHED}_cog.tif"
    if f.is_file():
        return f
    with _BUILD, open(f.parent / ".build.lock", "a") as lock:          # one build at a time in this process AND across the server's worker processes
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            if f.is_file():
                return f
            return _build(best, f)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _build(best, f: Path) -> Path:
    import rasterio
    from rasterio.shutil import copy
    from rasterio.windows import Window

    token = f"{os.getpid()}.{uuid.uuid4().hex[:8]}"
    tmp_src = f.with_suffix(f".{token}.src.tif")
    tmp_out = f.with_suffix(f".{token}.tmp.tif")
    try:
        with rasterio.open(nas_paths.resolve(best["tif"])) as src:
            profile = {"driver": "GTiff", "dtype": "float32", "count": 1, "width": src.width, "height": src.height, "crs": src.crs, "transform": src.transform,
                       "nodata": float("nan"), "tiled": True, "blockxsize": BLOCK, "blockysize": BLOCK, "compress": "deflate", "predictor": 3, "BIGTIFF": "IF_SAFER"}
            with rasterio.open(tmp_src, "w", **profile) as dst:
                for row in range(0, src.height, STRIPE):
                    win = Window(0, row, src.width, min(STRIPE, src.height - row))
                    data = src.read(1, window=win, masked=False).astype("float32")
                    with np.errstate(invalid="ignore"):
                        data[~np.isfinite(data) | (data < VALID_MIN)] = np.nan
                    dst.write(data, 1, window=win)
        copy(tmp_src, tmp_out, driver="COG", compress="DEFLATE", predictor="YES", blocksize=BLOCK, overview_resampling="AVERAGE", overviews="AUTO", BIGTIFF="IF_SAFER")
        tmp_out.replace(f)
    finally:
        for t in (tmp_src, tmp_out):
            try:
                t.unlink()
            except OSError:
                pass
    return f


_warming = False


def warm(days) -> None:
    """Build, in the background and one after another, the pictures of the given nights that are not cached yet (newest first), so the first person to open a night never waits for the build. Safe to call often."""
    global _warming
    days = list(days)
    if _warming or not days:
        return
    _warming = True

    def run() -> None:
        global _warming
        try:
            from . import intensity

            for day in days:
                for label, fn in (("display PNG", intensity.display_png), ("stats", intensity.night_stats), ("COG", cog_path)):
                    try:
                        fn(day)
                    except LookupError:
                        continue
                    except Exception:  # noqa: BLE001 - one bad night must not stop the others
                        logger.exception("night-light: could not pre-build %s for %s", label, day)
        finally:
            _warming = False

    threading.Thread(target=run, name="nightlight-warm", daemon=True).start()
