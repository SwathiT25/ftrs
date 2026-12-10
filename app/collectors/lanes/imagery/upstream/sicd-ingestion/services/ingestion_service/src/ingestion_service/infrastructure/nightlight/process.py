"""The JPSS night-light PROCESSING pipeline (stage 2): raw VIIRS granules -> one night per satellite as a 15 arc-second GeoTIFF, ported from the JPSS project's `viirs_india/preprocess`
(`io/read_viirs.py`, `preprocess/filters.py`, `preprocess/grid.py`, `preprocess/nightly.py`) with the same rules and numbers.

For every granule (DNB radiance + its geolocation + its cloud mask + the fire detections of the night):
  decode to nW/cm2/sr from the file's own attributes (scale, offset, fill, valid range, units; never assumed)  ->  keep only pixels that pass, in this order:
  inside the domain and a real value; sun below the horizon by 18 degrees (solar zenith >= 108); the moon below the horizon or under 8% lit; view angle <= 60 degrees;
  clear sky (cloud mask 2 or 3) with a 1-pixel buffer around cloud; not within ~1 km of an active-fire detection
  ->  average the surviving pixels that fall in each cell of the 1/240 degree grid (25-180 E, 15 S-75 N).
Per satellite and night it writes `nightly/YYYY/MM/vnl_<sat>_<YYYYMMDD>_radiance.tif` (float32, NaN = no data), `qa/qa_<sat>_<YYYYMMDD>.json` (what was rejected and why; `surviving_clean_pixels` is the
accepted-cell count the rest of the system uses) and a row in `nightly_catalogue.csv`. Granules are found by their folder layout under the download folder, paired by acquisition key.
A granule that cannot be read is reported and skipped; the others go on."""
from __future__ import annotations

import csv
import json
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np

from . import paths as nl_paths

# ---- the numbers of the original config.yaml (preprocessing + domain) ----
DOMAIN = {"lat_min": -15.0, "lat_max": 75.0, "lon_min": 25.0, "lon_max": 180.0}
RES_DEG = 1.0 / 240.0                              # 15 arc-seconds
SZA_MIN = 108.0
VZA_MAX = 60.0
LUNAR_ZENITH_MIN = 90.0
LUNAR_ILLUM_MAX = 0.08
CLOUD_MODE = "standard"                            # "strict" = confident clear (3) only; standard = probably clear (2) and clear (3)
CLOUD_BUFFER = 1
EXCLUDE_FIRE = True
FIRE_RADIUS_DEG = 0.01                             # ~1.1 km
QF_STRICT = os.environ.get("NIGHTLIGHT_QF_STRICT", "0") == "1"           # NightLight_Live has no DNB-quality-flag rejection
EXCLUDE_HEP = os.environ.get("NIGHTLIGHT_EXCLUDE_HEP", "0") == "1"      # nor high-energy-particle rejection: the same rules give the same rasters
HEP_SHI_MIN = 0.995
HEP_RAD_MIN_NW = 1000.0
SATS = ("noaa20", "noaa21", "snpp")
_SAT_PATTERNS = {
    "noaa20": ("VJ102DNB.*.nc", "VJ103DNB.*.nc", "CLDMSK_L2_VIIRS_*.nc", "VJ114IMG.*.nc"),
    "noaa21": ("VJ202DNB.*.nc", "VJ203DNB.*.nc", "CLDMSK_L2_VIIRS_*.nc", "VJ214IMG.*.nc"),
    "snpp": ("VNP02DNB.*.nc", "VNP03DNB.*.nc", "CLDMSK_L2_VIIRS_*.nc", "VNP14IMG.*.nc"),
}
CATALOGUE_COLS = ["date", "satellite", "granules", "valid_cells", "mean_radiance_nW", "output_tif", "qa_json", "cloud_tif"]
# Per-cell cloud classes next to the radiance night (G1). Counts are kept in uint16 (a cell sees a few hundred
# cloud-mask pixels at most), so a full-domain night costs ~4.8 GB on top of the radiance accumulators.
BUILD_CLOUD_LAYER = os.environ.get("INGEST_NIGHTLIGHT_CLOUD_LAYER", "1") != "0"
_KEY = re.compile(r"\.(A\d{7})\.(\d{4})\.")


class Cancelled(Exception):
    pass


# ------------------------------------------------------------------ the grid
@dataclass(frozen=True)
class Grid:
    lat_min: float = DOMAIN["lat_min"]
    lat_max: float = DOMAIN["lat_max"]
    lon_min: float = DOMAIN["lon_min"]
    lon_max: float = DOMAIN["lon_max"]
    res: float = RES_DEG

    @property
    def n_rows(self) -> int:
        return int(round((self.lat_max - self.lat_min) / self.res))

    @property
    def n_cols(self) -> int:
        return int(round((self.lon_max - self.lon_min) / self.res))

    def accumulate(self, total_sum: np.ndarray, total_count: np.ndarray, lat: np.ndarray, lon: np.ndarray, radiance: np.ndarray, valid: np.ndarray) -> int:
        """Add the valid pixels of one swath into the running sum and count of each cell (the mean is taken at the end). Returns how many fell inside the grid."""
        if not np.any(valid):
            return 0
        la, lo, rad = lat[valid], lon[valid], radiance[valid]
        row = ((self.lat_max - la) / self.res).astype(np.int64)
        col = ((lo - self.lon_min) / self.res).astype(np.int64)
        ok = (row >= 0) & (row < self.n_rows) & (col >= 0) & (col < self.n_cols)
        if not np.any(ok):
            return 0
        row, col, rad = row[ok], col[ok], rad[ok].astype("float64")
        r0, r1, c0, c1 = int(row.min()), int(row.max()), int(col.min()), int(col.max())
        width = c1 - c0 + 1
        flat = (row - r0) * width + (col - c0)                       # only the window this granule touches is counted, then added into the full grid
        size = (r1 - r0 + 1) * width
        counts = np.bincount(flat, minlength=size)
        sums = np.bincount(flat, weights=rad, minlength=size)
        total_sum[r0:r1 + 1, c0:c1 + 1] += sums.reshape(r1 - r0 + 1, width)
        total_count[r0:r1 + 1, c0:c1 + 1] += counts.reshape(r1 - r0 + 1, width).astype(total_count.dtype)
        return int(len(rad))

    def accumulate_cloud(self, c0: np.ndarray, c1: np.ndarray, c23: np.ndarray, lat: np.ndarray, lon: np.ndarray,
                         cloud: Optional[np.ndarray], valid: np.ndarray) -> None:
        """Add one granule's cloud-mask classes into per-cell uint16 counters (class 0, class 1, clear 2/3), saturating at 65535.

        Only the window the granule touches is counted, like ``accumulate``, so the full grid is never re-scanned.
        """
        if cloud is None or not np.any(valid):
            return
        la, lo, cl = lat[valid], lon[valid], cloud[valid]
        ok = np.isfinite(la) & np.isfinite(lo) & np.isfinite(cl) & (cl >= 0)
        if not np.any(ok):
            return
        row = ((self.lat_max - la[ok]) / self.res).astype(np.int64)
        col = ((lo[ok] - self.lon_min) / self.res).astype(np.int64)
        inb = (row >= 0) & (row < self.n_rows) & (col >= 0) & (col < self.n_cols)
        if not np.any(inb):
            return
        row, col, cls = row[inb], col[inb], cl[ok][inb]
        r0, r1, c0i, c1i = int(row.min()), int(row.max()), int(col.min()), int(col.max())
        width = c1i - c0i + 1
        flat = (row - r0) * width + (col - c0i)
        size = (r1 - r0 + 1) * width
        w0 = np.bincount(flat, weights=(cls == 0).astype("float64"), minlength=size)
        w1 = np.bincount(flat, weights=(cls == 1).astype("float64"), minlength=size)
        w23 = np.bincount(flat, weights=((cls == 2) | (cls == 3)).astype("float64"), minlength=size)
        for target, add in ((c0, w0), (c1, w1), (c23, w23)):
            seg = target[r0:r1 + 1, c0i:c1i + 1].astype(np.uint32) + add.reshape(r1 - r0 + 1, width).astype(np.uint32)
            target[r0:r1 + 1, c0i:c1i + 1] = np.minimum(seg, 65535).astype(np.uint16)

    def accumulate_reason(self, reason_max: np.ndarray, lat: np.ndarray, lon: np.ndarray, reason: np.ndarray, valid: np.ndarray) -> None:
        """Keep the highest-priority (lowest-numbered) rejection reason per cell. 11 = nothing recorded, 255 = outside domain."""
        if reason is None or not np.any(valid):
            return
        la, lo, rs = lat[valid], lon[valid], reason[valid]
        ok = np.isfinite(la) & np.isfinite(lo) & (rs != 255)
        if not np.any(ok):
            return
        row = ((self.lat_max - la[ok]) / self.res).astype(np.int64)
        col = ((lo[ok] - self.lon_min) / self.res).astype(np.int64)
        inb = (row >= 0) & (row < self.n_rows) & (col >= 0) & (col < self.n_cols)
        if not np.any(inb):
            return
        row, col, rs = row[inb], col[inb], rs[ok][inb]
        r0, r1, c0, c1 = int(row.min()), int(row.max()), int(col.min()), int(col.max())
        width = c1 - c0 + 1
        flat = (row - r0) * width + (col - c0)
        size = (r1 - r0 + 1) * width
        seg = reason_max[r0:r1 + 1, c0:c1 + 1]
        for code in range(1, 10):
            sel = rs == code
            if not np.any(sel):
                continue
            counts = np.bincount(flat[sel], minlength=size).reshape(r1 - r0 + 1, width)
            seg[(seg == 11) & (counts > 0)] = code

    def accumulate_flag(self, target: np.ndarray, lat: np.ndarray, lon: np.ndarray, flag: np.ndarray, valid: np.ndarray) -> None:
        """OR a boolean flag into a uint8 cell layer (1 when any pixel of the cell is flagged)."""
        if flag is None or not np.any(valid):
            return
        la, lo, fl = lat[valid], lon[valid], flag[valid]
        ok = np.isfinite(la) & np.isfinite(lo) & fl.astype(bool)
        if not np.any(ok):
            return
        row = ((self.lat_max - la[ok]) / self.res).astype(np.int64)
        col = ((lo[ok] - self.lon_min) / self.res).astype(np.int64)
        inb = (row >= 0) & (row < self.n_rows) & (col >= 0) & (col < self.n_cols)
        if np.any(inb):
            target[row[inb], col[inb]] = 1

    def accumulate_max(self, target: np.ndarray, lat: np.ndarray, lon: np.ndarray, values: np.ndarray, valid: np.ndarray) -> None:
        """Running maximum per cell (view zenith): only the granule window is touched."""
        if not np.any(valid):
            return
        la, lo, vv = lat[valid], lon[valid], values[valid]
        ok = np.isfinite(la) & np.isfinite(lo) & np.isfinite(vv)
        if not np.any(ok):
            return
        row = ((self.lat_max - la[ok]) / self.res).astype(np.int64)
        col = ((lo[ok] - self.lon_min) / self.res).astype(np.int64)
        inb = (row >= 0) & (row < self.n_rows) & (col >= 0) & (col < self.n_cols)
        if not np.any(inb):
            return
        row, col, vv = row[inb], col[inb], vv[ok][inb]
        np.maximum.at(target, (row, col), vv.astype(target.dtype))

    def save_multiband_geotiff(self, bands: list[np.ndarray], path: Path, dtype: str, nodata: float,
                              descriptions: Optional[list[str]] = None, tags: Optional[dict[str, Any]] = None) -> None:
        """Write several aligned bands (uint8 cloud layer) with the grid's transform."""
        import rasterio
        from rasterio.transform import from_bounds

        profile = {"driver": "GTiff", "dtype": dtype, "nodata": nodata, "width": self.n_cols, "height": self.n_rows, "count": len(bands), "crs": "EPSG:4326",
                   "transform": from_bounds(self.lon_min, self.lat_min, self.lon_max, self.lat_max, self.n_cols, self.n_rows),
                   "compress": "deflate", "tiled": True, "blockxsize": 512, "blockysize": 512}
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp.tif")
        with rasterio.open(tmp, "w", **profile) as dst:
            for i, band in enumerate(bands, 1):
                dst.write(band.astype(dtype), i)
                if descriptions and i - 1 < len(descriptions):
                    dst.set_band_description(i, descriptions[i - 1])
            if tags:
                dst.update_tags(**{k: str(v) for k, v in tags.items()})
        tmp.replace(path)

    def save_geotiff(self, array: np.ndarray, path: Path, tags: Optional[dict[str, Any]] = None) -> None:
        import rasterio
        from rasterio.transform import from_bounds

        profile = {"driver": "GTiff", "dtype": "float32", "nodata": float("nan"), "width": self.n_cols, "height": self.n_rows, "count": 1, "crs": "EPSG:4326",
                   "transform": from_bounds(self.lon_min, self.lat_min, self.lon_max, self.lat_max, self.n_cols, self.n_rows), "compress": "deflate", "tiled": True, "blockxsize": 512, "blockysize": 512}
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp.tif")
        with rasterio.open(tmp, "w", **profile) as dst:
            dst.write(array.astype("float32"), 1)
            if tags:
                dst.update_tags(**{k: str(v) for k, v in tags.items()})
        tmp.replace(path)


# ------------------------------------------------------------------ reading a granule
def unit_factor(units: str) -> float:
    """The factor to nW/cm2/sr from the stored units text (never assumed): W/cm2/sr x 1e9, W/m2/sr x 1e5, nW/cm2/sr x 1; an unrecognised text is the VIIRS DNB default.
    (The original tested "w/cm^2/sr" first, which also matches inside "nw/cm^2/sr" and would scale nW data by 1e9; the nW test comes first here. VIIRS L1B itself is W/cm2/sr, so results are unchanged.)"""
    u = units.lower().strip()
    if "nw/cm^2/sr" in u or "nw cm-2 sr-1" in u:
        return 1.0
    if "watts/cm^2/steradian" in u or "w/cm^2/sr" in u or "w cm-2 sr-1" in u:
        return 1e9
    if "watts/m^2/steradian" in u or "w/m^2/sr" in u or "w m-2 sr-1" in u:
        return 1e5
    return 1e9


def _plain(var: Any) -> np.ndarray:
    var.set_auto_maskandscale(False)
    return var[:]


def _align_rows(arr: np.ndarray, target_rows: int) -> np.ndarray:
    """Nearest-neighbour align NOAA-21 DNB/GEO swaths that differ by one 16-line scan (e.g. 3232 vs 3216 rows)."""
    if arr.shape[0] == target_rows:
        return arr
    idx = np.rint(np.linspace(0, arr.shape[0] - 1, target_rows)).astype(np.int64)
    return arr[idx, :]


def hep_cosmic_ray_mask(radiance_nw: np.ndarray) -> np.ndarray:
    """Detect native scan-line cosmic-ray / HEP spikes (SHI > 0.995 and radiance > 1000 nW/cm^2/sr)."""
    r = np.where(np.isfinite(radiance_nw) & (radiance_nw > 0), radiance_nw, 0.0).astype("float32")
    if r.ndim != 2 or r.shape[1] < 3 or float(r.max(initial=0.0)) <= HEP_RAD_MIN_NW:
        return np.zeros(r.shape, dtype=bool)
    left = np.pad(r[:, :-1], ((0, 0), (1, 0)), mode="edge")
    right = np.pad(r[:, 1:], ((0, 0), (0, 1)), mode="edge")
    denom = 2.0 * r
    shi = np.zeros_like(r, dtype="float32")
    ok = denom > 1e-4
    shi[ok] = (denom[ok] - (left[ok] + right[ok])) / denom[ok]
    return (shi > HEP_SHI_MIN) & (r > HEP_RAD_MIN_NW)


def _read_bands(path: str, names: tuple[str, ...]) -> dict[str, Any]:
    """DN, valid_max and brightness-temperature LUT of the named bands from one MOD/IMG file."""
    import netCDF4 as nc

    out: dict[str, Any] = {}
    with nc.Dataset(path) as ds:
        group = ds.groups.get("observation_data")
        if group is None:
            return out
        for b in names:
            if b not in group.variables:
                continue
            var = group.variables[b]
            var.set_auto_maskandscale(False)
            out[b] = np.asarray(var[:], dtype="float64")
            out[b + "_vmax"] = float(getattr(var, "valid_max", 65535))
            lut = b + "_brightness_temperature_lut"
            if lut in group.variables:
                out[b + "_lut"] = np.asarray(group.variables[lut][:], dtype="float64")
    return out


def _bt(bands: dict[str, Any], b: str) -> Optional[np.ndarray]:
    """Brightness temperature of a band from its DN and LUT (NaN above valid_max / without a LUT)."""
    dn, lut = bands.get(b), bands.get(b + "_lut")
    if dn is None or lut is None:
        return None
    ok = dn <= bands.get(b + "_vmax", np.inf)
    x = np.full(dn.shape, np.nan)
    x[ok] = lut[dn[ok].astype(np.int64)]
    return x


def _to_grid(arr: Optional[np.ndarray], shape: tuple[int, int]) -> Optional[np.ndarray]:
    """Nearest-neighbour mapping of a band (M/I grid) onto the DNB grid, by proportional indices."""
    if arr is None:
        return None
    if arr.shape == shape:
        return arr
    ri = np.clip(np.arange(shape[0]) * arr.shape[0] // shape[0], 0, arr.shape[0] - 1)
    ci = np.clip(np.arange(shape[1]) * arr.shape[1] // shape[1], 0, arr.shape[1] - 1)
    return arr[ri][:, ci]


def read_dnb_swath(dnb: str, geo: str, cld: Optional[str] = None, fire: Optional[str] = None,
                   mod: Optional[str] = None, mod_geo: Optional[str] = None,
                   img: Optional[str] = None, img_geo: Optional[str] = None) -> dict[str, Any]:
    import netCDF4 as nc

    if not Path(dnb).exists():
        raise FileNotFoundError(f"DNB file not found: {dnb}")
    if not Path(geo).exists():
        raise FileNotFoundError(f"Geolocation file not found: {geo}")
    qf = None
    with nc.Dataset(dnb) as ds:
        obs = ds.groups["observation_data"]
        var = obs.variables["DNB_observations"]
        scale, offset = float(getattr(var, "scale_factor", 1.0)), float(getattr(var, "add_offset", 0.0))
        fill = float(getattr(var, "_FillValue", -999.9))
        vmin, vmax = float(getattr(var, "valid_min", 0.0)), float(getattr(var, "valid_max", 0.04))
        factor = unit_factor(str(getattr(var, "units", "Watts/cm^2/steradian")))
        raw = _plain(var)
        for qname in ("DNB_quality_flags", "quality_flags"):
            if qname in obs.variables:
                qf = _plain(obs.variables[qname])
                break
    mask_fill = (raw == fill) | np.isnan(raw)
    in_range = (raw >= vmin) & (raw <= vmax) & ~mask_fill
    nw = (raw * scale + offset) * factor
    with nc.Dataset(geo) as ds:
        g = ds.groups["geolocation_data"]
        lat, lon = _plain(g.variables["latitude"]), _plain(g.variables["longitude"])
        if lat.shape != nw.shape and lat.shape[1] == nw.shape[1] and abs(lat.shape[0] - nw.shape[0]) <= 32:
            lat = _align_rows(lat, nw.shape[0])
            lon = _align_rows(lon, nw.shape[0])

        def scaled(name: str) -> np.ndarray:
            v = g.variables[name]
            arr = _plain(v) * float(getattr(v, "scale_factor", 0.01))
            if arr.shape != nw.shape and arr.shape[1] == nw.shape[1] and abs(arr.shape[0] - nw.shape[0]) <= 32:
                arr = _align_rows(arr, nw.shape[0])
            return arr
        sza, vza, lza = scaled("solar_zenith"), scaled("sensor_zenith"), scaled("lunar_zenith")
        moon = 0.0
        if "moon_illumination_fraction" in g.variables:
            v = g.variables["moon_illumination_fraction"]
            arr = _plain(v) * float(getattr(v, "scale_factor", 0.01))
            good = arr[arr >= 0]
            if len(good):
                moon = float(np.median(good))
    cloud = None
    if cld and Path(cld).exists():
        try:
            with nc.Dataset(cld) as ds:
                grp = ds.groups.get("geophysical_data") or ds.groups.get("geophysical_data_hires")
                raw_cld = _plain(grp.variables["Integer_Cloud_Mask"])
            if raw_cld.shape[0] != nw.shape[0] and abs(raw_cld.shape[0] - nw.shape[0]) <= 32:
                raw_cld = _align_rows(raw_cld, nw.shape[0])
            n_dnb, n_cld = nw.shape[1], raw_cld.shape[1]                       # the cloud mask is on the M-band grid: map its columns across the track onto the DNB columns
            cloud = raw_cld[:, np.clip((np.arange(n_dnb) * n_cld // n_dnb).astype(int), 0, n_cld - 1)]
        except Exception:  # noqa: BLE001 - no usable cloud mask: the granule is processed without it (the original's allow_no_cloudmask)
            cloud = None
    fires: list[dict[str, float]] = []
    if fire and Path(fire).exists():
        try:
            with nc.Dataset(fire) as ds:
                if "FP_latitude" in ds.variables:
                    fl, fo = ds.variables["FP_latitude"][:], ds.variables["FP_longitude"][:]
                    fires = [{"lat": float(a), "lon": float(b)} for a, b in zip(fl, fo)]
        except Exception:  # noqa: BLE001
            fires = []
    thermal = None
    shape = nw.shape
    if mod and Path(mod).exists():
        try:
            mb = _read_bands(mod, ("M07", "M08", "M10", "M12", "M13"))
            thermal = thermal_mask(_to_grid(mb.get("M10"), shape), _to_grid(mb.get("M07"), shape), _to_grid(mb.get("M08"), shape),
                                    _to_grid(_bt(mb, "M12"), shape), _to_grid(_bt(mb, "M13"), shape))
        except Exception:  # noqa: BLE001 - a bad MOD file never stops the night product
            thermal = None
    if img and Path(img).exists():
        try:
            ib = _read_bands(img, ("I04", "I05"))
            i_hot = thermal_mask(None, None, None, None, None, _to_grid(_bt(ib, "I04"), shape), _to_grid(_bt(ib, "I05"), shape))
            thermal = i_hot if thermal is None else (thermal | i_hot)
        except Exception:  # noqa: BLE001
            pass
    return {"radiance_nW": nw, "latitude": lat, "longitude": lon, "solar_zenith": sza, "sensor_zenith": vza, "lunar_zenith": lza, "moon_illumination": moon,
            "cloud_mask": cloud, "quality_flags": qf, "fire_detections": fires, "mask_in_range": in_range, "mask_fill": mask_fill, "thermal": thermal}


# ------------------------------------------------------------------ thermal (hot sources)
M10_Z, M10_SIGMA_FLOOR_DN, M10_MIN_DN = 5.0, 3.0, 10.0
M7_Z, M7_FLOOR_DN, M8_Z, M8_FLOOR_DN = 4.0, 1.0, 4.0, 2.0
M12_Z, M13_Z, BT_SIGMA_FLOOR_K = 4.0, 3.0, 1.5
M_CONFIRM_MIN = 2
I_HOT_K = 15.0


def _robust_sigma(a: np.ndarray) -> float:
    a = a[np.isfinite(a)]
    if a.size == 0:
        return 0.0
    med = float(np.median(a))
    return 1.4826 * float(np.median(np.abs(a - med)))


def thermal_mask(m10_dn: Optional[np.ndarray], m07_dn: Optional[np.ndarray], m08_dn: Optional[np.ndarray],
                 m12_bt: Optional[np.ndarray], m13_bt: Optional[np.ndarray],
                 i04_bt: Optional[np.ndarray] = None, i05_bt: Optional[np.ndarray] = None) -> np.ndarray:
    """Hot sources in one array shape (Nightfire-style roles), all arrays already on the same grid.

    M10 detects (DN above its background by 5 sigma, sigma floor 3 DN, at least 10 DN) and at least two of
    M07 / M08 (DN) / M12 / M13 (brightness temperature) must confirm it. I04 - I05 >= 15 K is a hot source too.
    Missing bands simply do not confirm. This is the rule of the old JPSS ``03_masks.py`` thermal step.
    """
    ref = next((a for a in (m10_dn, m07_dn, m08_dn, m12_bt, m13_bt, i04_bt, i05_bt) if a is not None), None)
    if ref is None:
        return np.zeros((0, 0), dtype=bool)
    hot = np.zeros(ref.shape, dtype=bool)
    confirms = np.zeros(ref.shape, dtype=np.uint8)

    def dn_confirm(a: Optional[np.ndarray], z: float, floor: float) -> None:
        nonlocal confirms
        if a is None or a.shape != ref.shape:
            return
        bg = float(np.nanmedian(a)) if np.isfinite(a).any() else 0.0
        sigma = max(_robust_sigma(a), floor)
        confirms = confirms + ((np.nan_to_num(a) - bg) / sigma >= z).astype(np.uint8)

    if m10_dn is not None and m10_dn.shape == ref.shape:
        bg10 = float(np.nanmedian(m10_dn)) if np.isfinite(m10_dn).any() else 0.0
        sig10 = max(_robust_sigma(m10_dn), M10_SIGMA_FLOOR_DN)
        hot = ((np.nan_to_num(m10_dn) - bg10) / sig10 >= M10_Z) & (np.nan_to_num(m10_dn) >= M10_MIN_DN)
    dn_confirm(m07_dn, M7_Z, M7_FLOOR_DN)
    dn_confirm(m08_dn, M8_Z, M8_FLOOR_DN)
    for bt in (m12_bt, m13_bt):
        if bt is not None and bt.shape == ref.shape:
            bg = float(np.nanmedian(bt)) if np.isfinite(bt).any() else 0.0
            sigma = max(_robust_sigma(bt), BT_SIGMA_FLOOR_K)
            confirms = confirms + (((np.nan_to_num(bt) - bg) / sigma) >= (M12_Z if bt is m12_bt else M13_Z)).astype(np.uint8)
    hot = hot & (confirms >= M_CONFIRM_MIN)
    if i04_bt is not None and i05_bt is not None and i04_bt.shape == ref.shape == i05_bt.shape:
        diff = i04_bt - i05_bt
        bg = float(np.nanmedian(diff)) if np.isfinite(diff).any() else 0.0
        hot = hot | ((diff - bg) >= I_HOT_K)
    return hot


# ------------------------------------------------------------------ the filters
def apply_all_filters(sw: dict[str, Any], grid: Grid = Grid(), return_reason: bool = False) -> Any:
    """The cascade, matching VIIRS pipeline rules. Returns the surviving mask and per-stage rejection counts.

    With ``return_reason`` also returns a uint8 per-pixel reason code (255 = outside the domain):
    ``0 observed, 1 outside domain/fill/invalid, 2 DNB quality, 3 HEP spike, 4 twilight, 5 moon, 6 view angle,
    7 cloud, 8 cloud edge/buffer, 9 fire-adjacent``. A pixel gets the code of the FIRST stage it fails.
    """
    from scipy.ndimage import binary_dilation
    from scipy.spatial import cKDTree

    lat, lon = sw["latitude"], sw["longitude"]
    inside = (lat >= grid.lat_min) & (lat <= grid.lat_max) & (lon >= grid.lon_min) & (lon <= grid.lon_max)
    total = int(np.sum(inside))
    ok = inside & sw["mask_in_range"] & ~sw["mask_fill"]
    rej_fill = int(total - np.sum(ok))
    reason = np.full(lat.shape, 255, dtype=np.uint8)
    reason[inside] = 0
    reason[inside & ~ok] = 1
    rej_qf = 0
    qf = sw.get("quality_flags")
    if QF_STRICT and qf is not None and np.shape(qf) == np.shape(lat):
        good_qf = np.nan_to_num(qf, nan=1.0) == 0
        rej_qf = int(np.sum(ok & ~good_qf))
        reason[ok & ~good_qf] = 2
        ok = ok & good_qf
    rej_hep = 0
    if EXCLUDE_HEP:
        hep = hep_cosmic_ray_mask(sw["radiance_nW"])
        rej_hep = int(np.sum(ok & hep))
        reason[ok & hep] = 3
        ok = ok & ~hep
    solar = sw["solar_zenith"] >= SZA_MIN
    rej_solar = int(np.sum(ok & ~solar))
    reason[ok & ~solar] = 4
    cur = ok & solar
    illum = LUNAR_ILLUM_MAX * 100.0 if LUNAR_ILLUM_MAX <= 1.0 else LUNAR_ILLUM_MAX
    lunar = (sw["lunar_zenith"] >= LUNAR_ZENITH_MIN) | (sw["moon_illumination"] <= illum)
    rej_lunar = int(np.sum(cur & ~lunar))
    reason[cur & ~lunar] = 5
    cur = cur & lunar
    view = np.abs(sw["sensor_zenith"]) <= VZA_MAX
    rej_view = int(np.sum(cur & ~view))
    reason[cur & ~view] = 6
    cur = cur & view
    rej_cloud = 0
    cld = sw["cloud_mask"]
    if cld is not None:
        clear = (cld == 3) if CLOUD_MODE == "strict" else ((cld == 2) | (cld == 3))
        clean = ~binary_dilation(~clear, iterations=CLOUD_BUFFER) if CLOUD_BUFFER > 0 else clear      # a pixel next to cloud is cloud edge / shadow too
        rej_cloud = int(np.sum(cur & ~clean))
        reason[cur & ~clear] = 7
        reason[cur & clear & ~clean] = 8
        cur = cur & clean
    rej_fire = 0
    fires = sw["fire_detections"]
    if EXCLUDE_FIRE and fires and np.any(cur):
        tree = cKDTree(np.array([[f["lat"], f["lon"]] for f in fires]))
        idx = np.where(cur)
        dist, _ = tree.query(np.column_stack((lat[idx], lon[idx])), k=1, distance_upper_bound=FIRE_RADIUS_DEG)
        near = dist <= FIRE_RADIUS_DEG
        rej_fire = int(np.sum(near))
        cur[idx[0][near], idx[1][near]] = False
        reason[idx[0][near], idx[1][near]] = 9
    counts = {"total_domain_pixels": total, "rejected_fill_invalid": rej_fill, "rejected_dnb_quality": rej_qf, "rejected_hep_spike": rej_hep,
              "rejected_solar": rej_solar, "rejected_lunar": rej_lunar, "rejected_view_angle": rej_view,
              "rejected_cloud": rej_cloud, "rejected_fire": rej_fire, "surviving_clean_pixels": int(np.sum(cur))}
    return (cur, counts, reason) if return_reason else (cur, counts)


# ------------------------------------------------------------------ finding the granules
def _key(path: Path) -> Optional[str]:
    m = _KEY.search(path.name)
    return f"{m.group(1)}.{m.group(2)}" if m else None


def _unified_key_of(raw_key: str) -> Optional[str]:
    """The pass-layout key (``<IST date>_<hhmm>IST``) of a raw-layout key (``A<yyyy><doy>.<hhmm>`` UTC), so one granule in both layouts is seen once."""
    try:
        t = datetime.strptime(raw_key[1:], "%Y%j.%H%M").replace(tzinfo=timezone.utc).astimezone(timezone(timedelta(hours=5, minutes=30)))
    except ValueError:
        return None
    return f"{t:%Y-%m-%d_%H%M}IST"


def discover(data_dir: Path, sat: str, night: str) -> list[dict[str, Optional[str]]]:
    """Granule sets of one satellite and night: DNB + geolocation (+ cloud mask) paired by acquisition key, plus fire files.

    Reads the unified layout (``nights/<YYYY>/<night>/passes/pass_*_<sat>/<sat>_<date>_<hhmm>IST_<kind>.nc``)
    first and falls back to legacy ``raw/`` and ``preprocessed/`` trees if present.
    """
    sat_key = sat.lower()
    sat_dir = sat.upper()
    dnb_pat, geo_pat, cld_pat, fire_pat = _SAT_PATTERNS.get(sat_key, ("V*02DNB.*.nc", "V*03DNB.*.nc", "CLDMSK_L2_VIIRS_*.nc", "V*14IMG.*.nc"))
    sets: dict[str, dict[str, Optional[str]]] = {}
    fires: list[str] = []

    pdir = nl_paths.passes_dir(data_dir, night)
    if pdir.is_dir():
        for pass_dir in sorted(pdir.iterdir()):
            if not pass_dir.is_dir():
                continue
            pm = nl_paths.PASS_DIR_RE.match(pass_dir.name)
            if pm and pm.group(3).lower() != sat_key:
                continue
            for f in sorted(pass_dir.glob("*.nc")):
                um = nl_paths.UNIFIED_GRANULE_RE.match(f.name)
                if um:
                    fsat, fdate, hhmm, kind = um.group(1).lower(), um.group(2), um.group(3), um.group(4).lower()
                    if fsat != sat_key:
                        continue
                    k = f"{fdate}_{hhmm}IST"
                    if kind == "fire":
                        fires.append(str(f))
                    elif kind in ("dnb", "geo", "cloud"):
                        rec = sets.setdefault(k, {"key": k, "dnb": None, "geo": None, "cld": None,
                                                  "mod": None, "mod_geo": None, "img": None, "img_geo": None})
                        rec["pass"] = pass_dir.name
                        rec["cld" if kind == "cloud" else kind] = str(f)
                elif (k := _key(f)):
                    if f.name.startswith(("VJ102DNB", "VJ202DNB", "VNP02DNB")):
                        sets.setdefault(k, {"key": k, "dnb": None, "geo": None, "cld": None})["dnb"] = str(f)
                    elif f.name.startswith(("VJ103DNB", "VJ203DNB", "VNP03DNB")):
                        sets.setdefault(k, {"key": k, "dnb": None, "geo": None, "cld": None})["geo"] = str(f)
                    elif f.name.startswith("CLDMSK_"):
                        sets.setdefault(k, {"key": k, "dnb": None, "geo": None, "cld": None})["cld"] = str(f)
                    elif f.name.startswith(("VJ114IMG", "VJ214IMG", "VNP14IMG")):
                        fires.append(str(f))
        sets = {k: v for k, v in sets.items() if v.get("dnb") and v.get("geo")}

    for base in (data_dir / "raw", data_dir / "preprocessed"):
        def files(kind: str, pattern: str) -> dict[str, str]:
            d = base / kind / sat_dir / night
            return {k: str(p) for p in sorted(d.glob(pattern)) if (k := _key(p))} if d.is_dir() else {}
        dnb, geo, cld = files("dnb", dnb_pat), files("geo", geo_pat), files("cloud", cld_pat)
        for k, d in dnb.items():
            if k in geo and k not in sets and _unified_key_of(k) not in sets:       # one granule can sit in both layouts (the NightLight_Live NAS folder has both)
                sets[k] = {"key": k, "dnb": d, "geo": geo[k], "cld": cld.get(k)}
        fd = base / "fire" / sat_dir / night
        if fd.is_dir():
            fires += [str(p) for p in sorted(fd.glob(fire_pat))]
    out = [sets[k] for k in sorted(sets)]
    for s in out:
        s["fires"] = fires                                                   # type: ignore[assignment]
    return out


def discover_passes(data_dir: Path, sat: str, night: str) -> list[dict[str, Any]]:
    """The passes of one satellite and night found on disk, with how complete each one is.

    A pass is complete when every granule it holds has DNB + geolocation + cloud mask. The pass folder
    name gives its number, IST time and satellite.
    """
    from . import paths as _paths

    groups: dict[str, list[dict[str, Optional[str]]]] = {}
    for s in discover(data_dir, sat, night):
        groups.setdefault(s.get("pass") or "legacy", []).append(s)
    out: list[dict[str, Any]] = []
    for pid, items in sorted(groups.items()):
        m = _paths.PASS_DIR_RE.match(pid)
        complete = sum(1 for x in items if x.get("dnb") and x.get("geo") and x.get("cld"))
        no_cloud = sum(1 for x in items if x.get("dnb") and x.get("geo") and not x.get("cld"))
        out.append({
            "pass_id": pid,
            "pass_no": int(pid.split("_")[1]) if pid.startswith("pass_") else None,
            "time_ist": f"{m.group(2)[:2]}:{m.group(2)[2:]}" if m else None,
            "date": m.group(1) if m else night,
            "satellite": (m.group(3).lower() if m else sat),
            "granules": len(items),
            "complete": complete,
            "missing_cloud": no_cloud,
            "status": "complete" if complete == len(items) else "incomplete",
        })
    return out


RECONCILE_DAYS = int(os.environ.get("INGEST_NIGHTLIGHT_RECONCILE_DAYS", "2"))


def night_status(summary: dict[str, int], night: str, today: Optional[date] = None) -> tuple[str, str]:
    """(status, reason) of a night from its pass summary.

    provisional  no pass found, or at least one pass is incomplete (missing DNB, GEO or cloud mask)
    complete     every pass is complete and the night is still inside the reconcile window
    final        every pass is complete and the night is older than RECONCILE_DAYS (late granules folded in)
    """
    if not summary.get("passes"):
        return "provisional", "no pass found on disk"
    if summary.get("incomplete"):
        return "provisional", f"{summary['incomplete']} of {summary['passes']} passes incomplete"
    age = ((today or date.today()) - date.fromisoformat(night)).days
    if age > RECONCILE_DAYS:
        return "final", f"all {summary['passes']} passes complete, reconciled"
    return "complete", f"all {summary['passes']} passes complete, inside the {RECONCILE_DAYS}-day reconcile window"


def write_pass_registry(root: Path, night: str, data_dir: Path) -> dict[str, Any]:
    """Write nights/<Y>/<night>/pass_registry.json: every pass of every satellite, found vs needed, and the night status."""
    data: dict[str, Any] = {"night": night, "satellites": {}}
    for sat in SATS:
        passes = discover_passes(data_dir, sat, night)
        if passes:
            data["satellites"][sat] = passes
    total = sum(len(v) for v in data["satellites"].values())
    done = sum(1 for v in data["satellites"].values() for x in v if x["status"] == "complete")
    data["summary"] = {"passes": total, "complete": done, "incomplete": total - done}
    data["status"], data["status_reason"] = night_status(data["summary"], night)
    path = nl_paths.pass_registry_path(root, night)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(path)
    return data


def nights_available(data_dir: Path) -> list[tuple[str, str]]:
    """(night, satellite) pairs that have at least one DNB + geolocation pair on disk."""
    found: set[tuple[str, str]] = set()
    nights_root = data_dir / "nights"
    if nights_root.is_dir():
        for ydir in nights_root.iterdir():
            if not ydir.is_dir():
                continue
            for ndir in ydir.iterdir():
                if ndir.is_dir() and nl_paths.DATE_RE.fullmatch(ndir.name) and (ndir / "passes").is_dir():
                    for sat in SATS:
                        found.add((ndir.name, sat))
    for base in (data_dir / "raw", data_dir / "preprocessed"):
        for sat in SATS:
            root = base / "dnb" / sat.upper()
            if root.is_dir():
                found |= {(d.name, sat) for d in root.iterdir() if d.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", d.name)}
    return sorted(n for n in found if discover(data_dir, n[1], n[0]))


# ------------------------------------------------------------------ accumulation (shared by pass and night)
def _fire_points(sets: list[dict[str, Any]], fire_reader: Callable[[str], list[dict[str, float]]], problems: list[str]) -> list[dict[str, float]]:
    pts: list[dict[str, float]] = []
    for f in (sets[0].get("fires") or []) if sets else []:
        try:
            pts += fire_reader(f)
        except Exception as exc:  # noqa: BLE001
            problems.append(f"fire file {Path(f).name}: {type(exc).__name__}")
    return pts


def _accumulate_sets(sets: list[dict[str, Any]], grid: Grid, check: Optional[Callable[[], None]], say: Optional[Callable[[str], None]],
                     reader: Callable[..., dict[str, Any]], fire_pts: list[dict[str, float]], build_cloud: bool, label: str) -> dict[str, Any]:
    """The one loop over granules: radiance sum/count, cloud classes, reason codes, view angle, QA counts."""
    total_sum = np.zeros((grid.n_rows, grid.n_cols), dtype="float64")
    total_count = np.zeros((grid.n_rows, grid.n_cols), dtype="int32")
    c0 = c1 = c23 = reason_max = vza_max = thermal_max = None
    if build_cloud:
        c0 = np.zeros((grid.n_rows, grid.n_cols), dtype="uint16")
        c1 = np.zeros((grid.n_rows, grid.n_cols), dtype="uint16")
        c23 = np.zeros((grid.n_rows, grid.n_cols), dtype="uint16")
        reason_max = np.full((grid.n_rows, grid.n_cols), 11, dtype=np.uint8)
        vza_max = np.zeros((grid.n_rows, grid.n_cols), dtype="uint8")
        thermal_max = np.zeros((grid.n_rows, grid.n_cols), dtype="uint8")
    qa = {"granules_processed": len(sets), "total_domain_pixels": 0, "rejected_fill_invalid": 0, "rejected_dnb_quality": 0, "rejected_hep_spike": 0,
          "rejected_solar": 0, "rejected_lunar": 0, "rejected_view_angle": 0, "rejected_cloud": 0, "rejected_fire": 0, "surviving_clean_pixels": 0}
    problems: list[str] = []
    for g in sets:
        if check:
            check()
        try:
            sw = reader(g["dnb"], g["geo"], g["cld"], None,
                        mod=g.get("mod"), mod_geo=g.get("mod_geo"), img=g.get("img"), img_geo=g.get("img_geo"))
            sw["fire_detections"] = fire_pts
            if c0 is not None:
                mask, counts, reason = apply_all_filters(sw, grid, return_reason=True)
            else:
                mask, counts = apply_all_filters(sw, grid)
            for k, v in counts.items():
                qa[k] += v
            grid.accumulate(total_sum, total_count, sw["latitude"], sw["longitude"], sw["radiance_nW"], mask)
            if c0 is not None:
                seen = np.isfinite(sw["latitude"]) & np.isfinite(sw["longitude"])
                grid.accumulate_cloud(c0, c1, c23, sw["latitude"], sw["longitude"], sw["cloud_mask"], seen)
                grid.accumulate_reason(reason_max, sw["latitude"], sw["longitude"], reason, seen)
                grid.accumulate_max(vza_max, sw["latitude"], sw["longitude"], np.abs(sw["sensor_zenith"]), seen)
                if sw.get("thermal") is not None:
                    grid.accumulate_flag(thermal_max, sw["latitude"], sw["longitude"], sw["thermal"], seen)
            if say:
                say(f"{label}: granule {g['key']} kept {counts['surviving_clean_pixels']:,} pixels")
        except Cancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - a corrupt or truncated granule is reported, the others go on
            problems.append(f"{g['key']}: {type(exc).__name__}: {str(exc)[:120]}")
    return {"sum": total_sum, "count": total_count, "c0": c0, "c1": c1, "c23": c23,
            "reason_max": reason_max, "vza_max": vza_max, "thermal_max": thermal_max, "qa": qa, "problems": problems}


def _cloud_bands(c0: np.ndarray, c1: np.ndarray, c23: np.ndarray, reason_max: np.ndarray, vza_max: np.ndarray, count: np.ndarray) -> list[np.ndarray]:
    """The 5 uint8 bands of the cloud layer: confident-cloud %, probably-cloudy %, unknown %, reason, view zenith."""
    denom = c0.astype(np.uint32) + c1.astype(np.uint32) + c23.astype(np.uint32)
    safe = np.maximum(denom, 1)
    p0 = np.where(denom > 0, 100.0 * c0 / safe, 0.0)
    p1 = np.where(denom > 0, 100.0 * c1 / safe, 0.0)
    unknown = np.where(denom == 0, 100.0, 0.0)
    reason = reason_max.copy()
    unobs = count == 0
    reason[unobs & (reason == 11) & (denom == 0)] = 10
    reason[unobs & (reason == 11) & (denom > 0) & (p0 >= 50.0)] = 7
    reason[unobs & (reason == 11) & (denom > 0) & (p0 < 50.0) & (p0 > 0.0)] = 8
    reason[~unobs] = 0
    return [np.floor(p0 + 0.5), np.floor(p1 + 0.5), np.floor(unknown + 0.5), reason, vza_max]


CLOUD_DESCRIPTIONS = ["cloud0_pct", "cloud1_pct", "cloud_unknown_pct", "reason", "vza_deg", "thermal"]
CLOUD_TAGS = {"units": "percent / degrees",
              "reason_codes": "0 observed,1 invalid,2 quality,3 HEP,4 twilight,5 moon,6 view,7 cloud,8 cloud edge,9 fire,10 no cloud info,11 no swath"}


# ------------------------------------------------------------------ one night, one satellite
def process_night(data_dir: Path, out_root: Path, night: str, sat: str, grid: Grid = Grid(), check: Optional[Callable[[], None]] = None,
                  say: Optional[Callable[[str], None]] = None, reader: Callable[..., dict[str, Any]] = read_dnb_swath,
                  fire_reader: Callable[[str], list[dict[str, float]]] = None) -> dict[str, Any]:  # type: ignore[assignment]
    """Process every granule of one satellite and night into one GeoTIFF + QA json. Returns the catalogue row (+ the problems). Nothing is written when there are no granules."""
    sets = discover(data_dir, sat, night)
    if not sets:
        raise LookupError(f"no granules of {sat} on {night}")
    fire_reader = fire_reader or read_fire
    problems: list[str] = []
    fire_pts = _fire_points(sets, fire_reader, problems)
    acc = _accumulate_sets(sets, grid, check, say, reader, fire_pts, BUILD_CLOUD_LAYER, f"{sat} {night}")
    total_sum, total_count, qa = acc["sum"], acc["count"], acc["qa"]
    problems += acc["problems"]
    comp = np.full((grid.n_rows, grid.n_cols), np.nan, dtype="float32")
    cells = total_count > 0
    comp[cells] = (total_sum[cells] / total_count[cells]).astype("float32")
    tif = nl_paths.radiance_tif_path(out_root, night, sat)
    grid.save_geotiff(comp, tif, {"date": night, "satellite": sat, "units": "nW cm-2 sr-1", "granules_count": len(sets), "clean_pixels": qa["surviving_clean_pixels"]})
    qa_path = nl_paths.qa_json_path(out_root, night, sat)
    qa_path.parent.mkdir(parents=True, exist_ok=True)
    qa_path.write_text(json.dumps(qa, indent=2), encoding="utf-8")
    cloud_rel = None
    if acc["c0"] is not None and (int(acc["c0"].sum()) or int(acc["c1"].sum()) or int(acc["c23"].sum())):
        bands = _cloud_bands(acc["c0"], acc["c1"], acc["c23"], acc["reason_max"], acc["vza_max"], total_count)
        cloud_path = nl_paths.cloud_tif_path(out_root, night, sat)
        grid.save_multiband_geotiff(bands, cloud_path, "uint8", 255, descriptions=CLOUD_DESCRIPTIONS, tags={"date": night, "satellite": sat, **CLOUD_TAGS})
        cloud_rel = cloud_path.relative_to(out_root).as_posix()
    valid = int(np.sum(np.isfinite(comp)))
    return {"date": night, "satellite": sat, "granules": len(sets), "valid_cells": valid, "mean_radiance_nW": float(np.nanmean(comp)) if valid else 0.0,
            "output_tif": tif.relative_to(out_root).as_posix(), "qa_json": qa_path.relative_to(out_root).as_posix(),
            "cloud_tif": cloud_rel or "", "problems": problems}


def process_pass(data_dir: Path, out_root: Path, night: str, sat: str, pass_id: str, grid: Grid = Grid(),
                 check: Optional[Callable[[], None]] = None, say: Optional[Callable[[str], None]] = None,
                 reader: Callable[..., dict[str, Any]] = read_dnb_swath,
                 fire_reader: Callable[[str], list[dict[str, float]]] = None) -> dict[str, Any]:  # type: ignore[assignment]
    """Process ONE pass of a satellite-night into its own products.

    Writes ``pass_products/<pass_id>_<sat>_rad.tif`` (float32: radiance mean, accepted pixel count) and
    ``pass_products/<pass_id>_<sat>_masks.tif`` (uint8: the 5 cloud bands), plus a QA json.
    """
    sets = [x for x in discover(data_dir, sat, night) if (x.get("pass") or "legacy") == pass_id]
    if not sets:
        raise LookupError(f"no granules in pass {pass_id} of {sat} on {night}")
    fire_reader = fire_reader or read_fire
    problems: list[str] = []
    fire_pts = _fire_points(sets, fire_reader, problems)
    acc = _accumulate_sets(sets, grid, check, say, reader, fire_pts, BUILD_CLOUD_LAYER, f"{sat} {night} {pass_id}")
    problems += acc["problems"]
    total_sum, total_count = acc["sum"], acc["count"]
    rad = np.full((grid.n_rows, grid.n_cols), np.nan, dtype="float32")
    cells = total_count > 0
    rad[cells] = (total_sum[cells] / total_count[cells]).astype("float32")
    rad_path = nl_paths.pass_product_path(out_root, night, sat, pass_id, masks=False)
    grid.save_multiband_geotiff([rad, total_count.astype("float32")], rad_path, "float32", float("nan"),
                                descriptions=["radiance_nw", "n_px"], tags={"date": night, "satellite": sat, "pass": pass_id})
    masks_rel = None
    if acc["c0"] is not None:
        masks_path = nl_paths.pass_product_path(out_root, night, sat, pass_id, masks=True)
        grid.save_multiband_geotiff(_cloud_bands(acc["c0"], acc["c1"], acc["c23"], acc["reason_max"], acc["vza_max"], total_count),
                                    masks_path, "uint8", 255, descriptions=CLOUD_DESCRIPTIONS, tags={"date": night, "satellite": sat, "pass": pass_id, **CLOUD_TAGS})
        masks_rel = masks_path.relative_to(out_root).as_posix()
    qa_path = nl_paths.pass_product_path(out_root, night, sat, pass_id, masks=False).with_suffix(".qa.json")
    qa_path.write_text(json.dumps({**acc["qa"], "pass_id": pass_id, "satellite": sat, "night": night}, indent=2), encoding="utf-8")
    valid = int(np.sum(np.isfinite(rad)))
    return {"pass_id": pass_id, "satellite": sat, "granules": len(sets), "valid_cells": valid,
            "mean_radiance_nW": float(np.nanmean(rad)) if valid else 0.0,
            "rad_tif": rad_path.relative_to(out_root).as_posix(), "masks_tif": masks_rel,
            "qa_json": qa_path.relative_to(out_root).as_posix(), "problems": problems}


def composite_night(out_root: Path, night: str, say: Optional[Callable[[str], None]] = None,
                    block_rows: int = 256) -> dict[str, Any]:
    """Merge the per-pass products of a night into ``night_<date>.tif`` (float32, 5 bands).

    Bands: 1 ``rad_best`` (from the pass with the lowest view zenith; a cell with no view angle takes the
    maximum), 2 ``rad_max``, 3 ``rad_median``, 4 ``n_obs`` (passes that observed the cell), 5 ``sat``
    (1 NOAA-20, 2 NOAA-21, 0 none). Read and written row block by row block, never the whole grid.
    """
    import warnings

    import rasterio
    from rasterio.windows import Window

    pdir = nl_paths.pass_products_dir(out_root, night)
    rad_files = sorted(pdir.glob("*_rad.tif")) if pdir.is_dir() else []
    if not rad_files:
        raise LookupError(f"no per-pass products for {night}")
    passes: list[tuple[Path, Optional[Path], int]] = []
    for rf in rad_files:
        sat = rf.name.replace("_rad.tif", "").split("_")[-1]
        mf = rf.with_name(rf.name.replace("_rad.tif", "_masks.tif"))
        passes.append((rf, mf if mf.is_file() else None, 1 if sat == "noaa20" else 2 if sat == "noaa21" else 0))
    with rasterio.open(rad_files[0]) as first:
        H, W, transform = first.height, first.width, first.transform
    target = nl_paths.night_composite_path(out_root, night)
    profile = {"driver": "GTiff", "dtype": "float32", "nodata": float("nan"), "width": W, "height": H, "count": 10,
               "crs": "EPSG:4326", "transform": transform, "compress": "deflate", "tiled": True, "blockxsize": 512, "blockysize": 512}
    tmp = target.with_suffix(".tmp.tif")
    codes = np.array([c for _r, _m, c in passes], dtype="float32")
    with rasterio.open(tmp, "w", **profile) as dst, warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        for r0 in range(0, H, block_rows):
            h = min(block_rows, H - r0)
            win = Window(0, r0, W, h)
            stack, mask_stack = [], []
            for rf, mf, _code in passes:
                with rasterio.open(rf) as src:
                    stack.append(src.read(1, window=win).astype("float32"))
                if mf is not None:
                    with rasterio.open(mf) as ms:
                        mask_stack.append(ms.read(window=win))
                else:
                    mask_stack.append(np.full((5, h, W), 255, dtype=np.uint8))
            S = np.stack(stack)                                  # passes x h x W
            CM = np.stack(mask_stack)                             # passes x 5 x h x W (uint8)
            V = CM[:, 4].astype("float32")                        # view zenith
            finite = np.isfinite(S)
            any_obs = finite.any(0)
            best_idx = np.where(finite, V - S * 1e-6, np.inf).argmin(0)   # lowest view zenith, then brightest
            best = np.take_along_axis(S, best_idx[None], 0)[0]
            best = np.where(any_obs, best, np.nan)
            with np.errstate(invalid="ignore"):
                rmax = np.nanmax(np.where(finite, S, np.nan), axis=0)
                rmed = np.nanmedian(np.where(finite, S, np.nan), axis=0)
            n_obs = finite.sum(0).astype("float32")
            sat = np.where(any_obs, codes[best_idx], 0.0).astype("float32")
            # cloud merged by "clear in any pass -> not cloudy": the minimum over passes that had information
            info = CM[:, 2] < 50
            has_info = info.any(0)
            c0 = np.where(has_info, np.where(info, CM[:, 0], 101).min(0), np.nan)
            c1 = np.where(has_info, np.where(info, CM[:, 1], 101).min(0), np.nan)
            unk = np.where(has_info, 0.0, 100.0)
            reason = np.where(has_info, np.where(info, CM[:, 3], 11).min(0), 10).astype("float32")
            vza = np.where(any_obs, np.take_along_axis(V, best_idx[None], 0)[0], np.nan)
            for i, band in enumerate((best, rmax, rmed, n_obs, sat, c0, c1, unk, reason, vza), 1):
                dst.write(band.astype("float32"), i, window=win)
    tmp.replace(target)
    if say:
        say(f"{night}: composite of {len(passes)} passes -> {target.name}")
    return {"night": night, "passes": len(passes), "path": target.relative_to(out_root).as_posix()}


def read_fire(path: str) -> list[dict[str, float]]:
    import netCDF4 as nc

    with nc.Dataset(path) as ds:
        if "FP_latitude" not in ds.variables:
            return []
        return [{"lat": float(a), "lon": float(b)} for a, b in zip(ds.variables["FP_latitude"][:], ds.variables["FP_longitude"][:])]


def update_catalogue(out_root: Path, rows: list[dict[str, Any]]) -> None:
    """Replace the rows of the (night, satellite) pairs just processed and keep every other row."""
    path = nl_paths.catalogue_path(out_root)
    keep: list[dict[str, str]] = []
    src_path = path if path.is_file() else (out_root / "nightly_catalogue.csv")
    if src_path.is_file():
        try:
            with open(src_path, newline="", encoding="utf-8") as fh:
                done = {(r["date"], r["satellite"]) for r in rows}
                keep = [r for r in csv.DictReader(fh) if (r.get("date"), r.get("satellite")) not in done]
        except (OSError, KeyError):
            keep = []
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=CATALOGUE_COLS, extrasaction="ignore")
        w.writeheader()
        w.writerows(sorted([*keep, *rows], key=lambda r: (r["date"], r["satellite"])))
    tmp.replace(path)


GRID = Grid()                                      # the grid every night is made on (a test swaps in a small one)
PER_PASS = os.environ.get("INGEST_NIGHTLIGHT_PER_PASS", "0") != "0"     # also build per-pass products and the night composite


def run_per_pass(data_dir: Path, out_root: Path, night: str, sats: tuple[str, ...] = SATS, grid: Grid = GRID,
                 check: Optional[Callable[[], None]] = None, say: Optional[Callable[[str], None]] = None,
                 reader: Callable[..., dict[str, Any]] = read_dnb_swath,
                 fire_reader: Callable[[str], list[dict[str, float]]] = None) -> dict[str, Any]:  # type: ignore[assignment]
    """Process each pass of a night on its own, then merge them into the night composite. Returns what was made."""
    made: list[dict[str, Any]] = []
    problems: list[str] = []
    for sat in sats:
        for ps in discover_passes(data_dir, sat, night):
            try:
                row = process_pass(data_dir, out_root, night, sat, ps["pass_id"], grid=grid, check=check, say=say, reader=reader, fire_reader=fire_reader)
            except LookupError:
                continue
            problems += [f"{sat} {ps['pass_id']} {x}" for x in row.pop("problems")]
            made.append(row)
    composite = composite_night(out_root, night, say=say) if made else None
    return {"passes": made, "composite": composite, "problems": problems}


def run(data_dir: Path, out_root: Path, nights: Optional[list[str]] = None, sats: tuple[str, ...] = SATS, check: Optional[Callable[[], None]] = None,
        say: Optional[Callable[[str], None]] = None) -> dict[str, Any]:
    """Process every (night, satellite) that has granules on disk (or only the nights asked for). Returns what was done."""
    wanted = [(n, s) for n, s in nights_available(data_dir) if (nights is None or n in nights) and s in sats]
    rows: list[dict[str, Any]] = []
    problems: list[str] = []
    for i, (night, sat) in enumerate(wanted):
        if check:
            check()
        if say:
            say(f"processing {sat.upper()} {night} ({i + 1}/{len(wanted)})")
        try:
            r = process_night(data_dir, out_root, night, sat, grid=GRID, check=check, say=say)
        except LookupError:
            continue
        problems += [f"{sat} {night} {p}" for p in r.pop("problems")]
        rows.append(r)
    if rows:
        update_catalogue(out_root, rows)
        for n in sorted({r["date"] for r in rows}):
            try:
                write_pass_registry(out_root, n, data_dir)
            except Exception as exc:  # noqa: BLE001 - the registry is informative, never stop processing
                problems.append(f"{n} pass registry: {type(exc).__name__}: {exc}")
            if PER_PASS:
                try:
                    per = run_per_pass(data_dir, out_root, n, sats=sats, grid=GRID, check=check, say=say)
                    problems += [f"{n} per-pass {x}" for x in per["problems"]]
                except Exception as exc:  # noqa: BLE001 - per-pass products are extra, never stop the night product
                    problems.append(f"{n} per-pass: {type(exc).__name__}: {exc}")
    return {"nights": sorted({r["date"] for r in rows}), "files": len(rows), "problems": problems}
