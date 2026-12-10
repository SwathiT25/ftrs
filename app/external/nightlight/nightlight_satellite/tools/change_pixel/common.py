import json, math
from datetime import datetime
import numpy as np
import rasterio
from rasterio.transform import from_origin
import config as C

SATS = {"NOAA20": 1, "NOAA21": 2}
LAYERS = ["rad", "n_px", "vza", "sza", "lza", "moon_illum", "flag_frac", "valid", "sat"]     # sat: 0 none | 1 NOAA-20 | 2 NOAA-21 (merged file only)

def tag(name): return name.replace(" ", "_")
def grid_dir(region): return C.WORK_DIR / "grid" / tag(region)
def grid_path(region, night, which): return grid_dir(region) / f"{night}_{which}.tif"       # which: MERGED | NOAA20 | NOAA21

def mask_path(region, night, which): return C.WORK_DIR / "masks" / tag(region) / f"{night}_{which}.tif"
def quality_path(region, night, which): return C.WORK_DIR / "quality" / tag(region) / f"{night}_{which}.tif"

def norm_path(region, night, which): return C.WORK_DIR / "norm" / tag(region) / f"{night}_{which}.tif"
def baseline_path(region, night, which): return C.WORK_DIR / "baseline" / tag(region) / f"{night}_{which}.tif"
def changed_path(region, night, which): return C.WORK_DIR / "changed" / tag(region) / f"{night}_{which}.tif"     # written by Steps 7-8: cells flagged as confirmed change

def confirm_path(region, night): return C.WORK_DIR / "confirm" / tag(region) / f"{night}.tif"
def score_path(region, night, which): return C.WORK_DIR / "score" / tag(region) / f"{night}_{which}.tif"

def transform_of(g): return from_origin(g["west"], g["north"], g["dlon"], g["dlat"])

def write_layers(path, g, arrays):
    path.parent.mkdir(parents=True, exist_ok=True)
    prof = dict(driver="GTiff", height=g["nrow"], width=g["ncol"], count=len(arrays), dtype="float32", crs="EPSG:4326", transform=transform_of(g),
                nodata=np.nan, compress="deflate", predictor=3, tiled=False)
    with rasterio.open(path, "w", **prof) as d:
        for i, (name, a) in enumerate(arrays.items(), 1):
            d.write(a.astype("float32"), i); d.set_band_description(i, name)

def read_layers(path):
    with rasterio.open(path) as s:
        return {s.descriptions[i]: s.read(i + 1) for i in range(s.count)}

def cell_area_km2(g):
    return (g["dlat"] * C.M_PER_DEG / 1000.0) * (g["dlon"] * C.M_PER_DEG * math.cos(math.radians(g["lat0"])) / 1000.0)
