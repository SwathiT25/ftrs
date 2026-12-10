"""Reading a night's GeoTIFF (EPSG:4326, float32, NaN = no data) with rasterio. Only the window a place needs is read, never the whole 21600 x 37200 grid."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import numpy as np

from ..domain import AVERAGE_MAX, LOW_MAX, VALID_MIN, ZonalStat


def bounds_of(path: Path) -> tuple[float, float, float, float]:
    """(west, south, east, north) of the raster."""
    import rasterio

    with rasterio.open(path) as src:
        b = src.bounds
        return float(b.left), float(b.bottom), float(b.right), float(b.top)


def zonal_stat(path: Path, geometry: dict[str, Any], *, median_filter: bool = False, min_neighbors: int = 1) -> Optional[ZonalStat]:
    """Statistics of the cells inside a GeoJSON Polygon / MultiPolygon / Point. None when the shape does not touch the raster at all."""
    import rasterio
    from rasterio.features import geometry_mask
    from rasterio.windows import Window, from_bounds
    from shapely.geometry import shape

    from ..application.filters import apply_clean_filters

    shp = shape(geometry)
    if shp.is_empty:
        return None
    pad_px = 1 if (median_filter or int(min_neighbors) > 1) else 0
    if shp.geom_type in ("Point", "MultiPoint"):
        total = 0
    else:
        with rasterio.open(path) as src:
            west, south, east, north = shp.bounds
            b = src.bounds
            if east < b.left or west > b.right or north < b.bottom or south > b.top:
                return None
            win = from_bounds(max(west, b.left), max(south, b.bottom), min(east, b.right), min(north, b.top), transform=src.transform)
            win = Window(
                int(np.floor(win.col_off)) - pad_px,
                int(np.floor(win.row_off)) - pad_px,
                max(1, int(np.ceil(win.width))) + 1 + 2 * pad_px,
                max(1, int(np.ceil(win.height))) + 1 + 2 * pad_px,
            ).intersection(Window(0, 0, src.width, src.height))
            data = src.read(1, window=win, masked=False).astype("float64")
            transform = src.window_transform(win)
            inside = ~geometry_mask([geometry], out_shape=data.shape, transform=transform, all_touched=False)
        total = int(inside.sum())
    if total == 0:
        # Point or sub-pixel polygon: measure the single raster cell containing its representative point
        c = shp.representative_point()
        with rasterio.open(path) as src:
            if not (src.bounds.left <= c.x <= src.bounds.right and src.bounds.bottom <= c.y <= src.bounds.top):
                return None
            row, col = src.index(c.x, c.y)
            if not (0 <= row < src.height and 0 <= col < src.width):
                return None
            win = Window(col - pad_px, row - pad_px, 1 + 2 * pad_px, 1 + 2 * pad_px).intersection(Window(0, 0, src.width, src.height))
            data = src.read(1, window=win, masked=False).astype("float64")
            inside = np.zeros_like(data, dtype=bool)
            inside[row - int(win.row_off), col - int(win.col_off)] = True
        total = 1
    if median_filter or int(min_neighbors) > 1:
        data = apply_clean_filters(data, median_filter=median_filter, min_neighbors=min_neighbors)
    values = data[inside]
    ok = values[np.isfinite(values) & (values >= VALID_MIN)]
    if ok.size == 0:
        return ZonalStat(observed_cells=0, total_cells=total)
    return ZonalStat(
        observed_cells=int(ok.size), total_cells=total, mean=float(ok.mean()), median=float(np.median(ok)), p90=float(np.percentile(ok, 90)), maximum=float(ok.max()), total=float(ok.sum()),
        low=int((ok < LOW_MAX).sum()), average=int(((ok >= LOW_MAX) & (ok < AVERAGE_MAX)).sum()), high=int((ok >= AVERAGE_MAX).sum()))
