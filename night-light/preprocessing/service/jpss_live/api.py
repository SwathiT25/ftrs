"""Preprocessing-side stand-in for `jpss_live.api`.

`viirs_india/process_full_asia.py` imports exactly one thing from the API module: `_extract_clusters_from_tif`. The preprocessing service must not carry the whole web API
(FastAPI, routes, caches) just for that, so this module holds that ONE function, copied byte-for-byte from `service/jpss_live/api.py` of the original project
(the backend still has the real `api.py`). Nothing else lives here. If the function changes in the backend, copy it here again (the wiring test compares the two).
"""
from __future__ import annotations

from pathlib import Path


def _extract_clusters_from_tif(tif_path: Path, resolution_deg: float = 0.08, decimation: int = 6):
    import rasterio
    import polars as pl
    import numpy as np

    with rasterio.open(tif_path) as src:
        h, w = src.height // decimation, src.width // decimation
        data = src.read(1, out_shape=(h, w), resampling=rasterio.enums.Resampling.nearest)
        transform = src.transform * src.transform.scale(decimation, decimation)
        finite = np.isfinite(data) & (data >= 0.5)
        rows, cols = np.nonzero(finite)
        if len(rows) == 0:
            return {
                "low": {"count": 0, "cluster_count": 0, "clusters": []},
                "average": {"count": 0, "cluster_count": 0, "clusters": []},
                "high": {"count": 0, "cluster_count": 0, "clusters": []}
            }, 0, 0.0, 0.0, 0.0, [float(src.bounds.bottom), float(src.bounds.left), float(src.bounds.top), float(src.bounds.right)]
        rad = data[rows, cols]
        lons = transform.c + (cols + 0.5) * transform.a
        lats = transform.f + (rows + 0.5) * transform.e

    df = pl.DataFrame({"lon": lons, "lat": lats, "rad_nW": rad})
    df = df.with_columns(
        pl.when(pl.col("rad_nW") < 5.0).then(pl.lit("low"))
        .when(pl.col("rad_nW") < 30.0).then(pl.lit("average"))
        .otherwise(pl.lit("high")).alias("brightness")
    )

    grouped = (
        df.with_columns(
            (pl.col("lon") / resolution_deg).floor().cast(pl.Int64).alias("_cx"),
            (pl.col("lat") / resolution_deg).floor().cast(pl.Int64).alias("_cy"),
        )
        .group_by(["brightness", "_cx", "_cy"])
        .agg(
            pl.len().alias("count"),
            pl.col("rad_nW").mean().alias("mean_rad"),
            pl.col("rad_nW").max().alias("max_rad"),
            pl.col("lon").mean().alias("lon"),
            pl.col("lat").mean().alias("lat"),
        )
        .sort(["brightness", "count"], descending=[False, True])
    )

    categories = {}
    for cat in ["low", "average", "high"]:
        sub = grouped.filter(pl.col("brightness") == cat)
        total_cat_points = int(df.filter(pl.col("brightness") == cat).height)
        clusters = []
        for r in sub.head(2000).iter_rows(named=True):
            clusters.append({
                "lat": round(float(r["lat"]), 4),
                "lon": round(float(r["lon"]), 4),
                "count": int(r["count"]),
                "mean_rad": round(float(r["mean_rad"]), 2),
                "max_rad": round(float(r["max_rad"]), 2),
                "bounds": [
                    round(float(r["_cy"] * resolution_deg), 4),
                    round(float(r["_cx"] * resolution_deg), 4),
                    round(float((r["_cy"] + 1) * resolution_deg), 4),
                    round(float((r["_cx"] + 1) * resolution_deg), 4),
                ]
            })
        categories[cat] = {
            "count": total_cat_points,
            "cluster_count": len(clusters),
            "clusters": clusters
        }
    raster_bounds = [float(src.bounds.bottom), float(src.bounds.left), float(src.bounds.top), float(src.bounds.right)]
    return categories, len(rad), float(np.mean(rad)), float(np.median(rad)), float(np.max(rad)), raster_bounds
