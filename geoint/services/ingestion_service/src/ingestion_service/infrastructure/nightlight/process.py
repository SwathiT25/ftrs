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
import re
from dataclasses import dataclass, field
from datetime import date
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
QF_STRICT = True
EXCLUDE_HEP = True
HEP_SHI_MIN = 0.995
HEP_RAD_MIN_NW = 1000.0
SATS = ("noaa20", "noaa21", "snpp")
_SAT_PATTERNS = {
    "noaa20": ("VJ102DNB.*.nc", "VJ103DNB.*.nc", "CLDMSK_L2_VIIRS_*.nc", "VJ114IMG.*.nc"),
    "noaa21": ("VJ202DNB.*.nc", "VJ203DNB.*.nc", "CLDMSK_L2_VIIRS_*.nc", "VJ214IMG.*.nc"),
    "snpp": ("VNP02DNB.*.nc", "VNP03DNB.*.nc", "CLDMSK_L2_VIIRS_*.nc", "VNP14IMG.*.nc"),
}
CATALOGUE_COLS = ["date", "satellite", "granules", "valid_cells", "mean_radiance_nW", "output_tif", "qa_json"]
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


def read_dnb_swath(dnb: str, geo: str, cld: Optional[str] = None, fire: Optional[str] = None) -> dict[str, Any]:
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
    return {"radiance_nW": nw, "latitude": lat, "longitude": lon, "solar_zenith": sza, "sensor_zenith": vza, "lunar_zenith": lza, "moon_illumination": moon,
            "cloud_mask": cloud, "quality_flags": qf, "fire_detections": fires, "mask_in_range": in_range, "mask_fill": mask_fill}


# ------------------------------------------------------------------ the filters
def apply_all_filters(sw: dict[str, Any], grid: Grid = Grid()) -> tuple[np.ndarray, dict[str, int]]:
    """The cascade, matching VIIRS pipeline rules. Returns the surviving mask and per-stage rejection counts."""
    from scipy.ndimage import binary_dilation
    from scipy.spatial import cKDTree

    lat, lon = sw["latitude"], sw["longitude"]
    inside = (lat >= grid.lat_min) & (lat <= grid.lat_max) & (lon >= grid.lon_min) & (lon <= grid.lon_max)
    total = int(np.sum(inside))
    ok = inside & sw["mask_in_range"] & ~sw["mask_fill"]
    rej_fill = int(total - np.sum(ok))
    rej_qf = 0
    qf = sw.get("quality_flags")
    if QF_STRICT and qf is not None and np.shape(qf) == np.shape(lat):
        good_qf = np.nan_to_num(qf, nan=1.0) == 0
        rej_qf = int(np.sum(ok & ~good_qf))
        ok = ok & good_qf
    rej_hep = 0
    if EXCLUDE_HEP:
        hep = hep_cosmic_ray_mask(sw["radiance_nW"])
        rej_hep = int(np.sum(ok & hep))
        ok = ok & ~hep
    solar = sw["solar_zenith"] >= SZA_MIN
    rej_solar = int(np.sum(ok & ~solar))
    cur = ok & solar
    illum = LUNAR_ILLUM_MAX * 100.0 if LUNAR_ILLUM_MAX <= 1.0 else LUNAR_ILLUM_MAX
    lunar = (sw["lunar_zenith"] >= LUNAR_ZENITH_MIN) | (sw["moon_illumination"] <= illum)
    rej_lunar = int(np.sum(cur & ~lunar))
    cur = cur & lunar
    view = np.abs(sw["sensor_zenith"]) <= VZA_MAX
    rej_view = int(np.sum(cur & ~view))
    cur = cur & view
    rej_cloud = 0
    cld = sw["cloud_mask"]
    if cld is not None:
        clear = (cld == 3) if CLOUD_MODE == "strict" else ((cld == 2) | (cld == 3))
        clean = ~binary_dilation(~clear, iterations=CLOUD_BUFFER) if CLOUD_BUFFER > 0 else clear      # a pixel next to cloud is cloud edge / shadow too
        rej_cloud = int(np.sum(cur & ~clean))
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
    return cur, {"total_domain_pixels": total, "rejected_fill_invalid": rej_fill, "rejected_dnb_quality": rej_qf, "rejected_hep_spike": rej_hep,
                 "rejected_solar": rej_solar, "rejected_lunar": rej_lunar, "rejected_view_angle": rej_view,
                 "rejected_cloud": rej_cloud, "rejected_fire": rej_fire, "surviving_clean_pixels": int(np.sum(cur))}


# ------------------------------------------------------------------ finding the granules
def _key(path: Path) -> Optional[str]:
    m = _KEY.search(path.name)
    return f"{m.group(1)}.{m.group(2)}" if m else None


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
                        rec = sets.setdefault(k, {"key": k, "dnb": None, "geo": None, "cld": None})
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
            if k in geo and k not in sets:
                sets[k] = {"key": k, "dnb": d, "geo": geo[k], "cld": cld.get(k)}
        fd = base / "fire" / sat_dir / night
        if fd.is_dir():
            fires += [str(p) for p in sorted(fd.glob(fire_pat))]
    out = [sets[k] for k in sorted(sets)]
    for s in out:
        s["fires"] = fires                                                   # type: ignore[assignment]
    return out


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


# ------------------------------------------------------------------ one night, one satellite
def process_night(data_dir: Path, out_root: Path, night: str, sat: str, grid: Grid = Grid(), check: Optional[Callable[[], None]] = None,
                  say: Optional[Callable[[str], None]] = None, reader: Callable[..., dict[str, Any]] = read_dnb_swath,
                  fire_reader: Callable[[str], list[dict[str, float]]] = None) -> dict[str, Any]:  # type: ignore[assignment]
    """Process every granule of one satellite and night into one GeoTIFF + QA json. Returns the catalogue row (+ the problems). Nothing is written when there are no granules."""
    sets = discover(data_dir, sat, night)
    if not sets:
        raise LookupError(f"no granules of {sat} on {night}")
    total_sum = np.zeros((grid.n_rows, grid.n_cols), dtype="float64")
    total_count = np.zeros((grid.n_rows, grid.n_cols), dtype="int32")
    qa = {"granules_processed": len(sets), "total_domain_pixels": 0, "rejected_fill_invalid": 0, "rejected_dnb_quality": 0, "rejected_hep_spike": 0,
          "rejected_solar": 0, "rejected_lunar": 0, "rejected_view_angle": 0, "rejected_cloud": 0, "rejected_fire": 0, "surviving_clean_pixels": 0}
    problems: list[str] = []
    fire_reader = fire_reader or read_fire
    fire_pts: list[dict[str, float]] = []
    for f in sets[0].get("fires") or []:                           # the satellite's fire detections of the night (read once; every granule of the night is checked against them)
        try:
            fire_pts += fire_reader(f)
        except Exception as exc:  # noqa: BLE001
            problems.append(f"fire file {Path(f).name}: {type(exc).__name__}")
    for g in sets:
        if check:
            check()
        try:
            sw = reader(g["dnb"], g["geo"], g["cld"], None)
            sw["fire_detections"] = fire_pts
            mask, counts = apply_all_filters(sw, grid)
            for k, v in counts.items():
                qa[k] += v
            grid.accumulate(total_sum, total_count, sw["latitude"], sw["longitude"], sw["radiance_nW"], mask)
            if say:
                say(f"{sat} {night}: granule {g['key']} kept {counts['surviving_clean_pixels']:,} pixels")
        except Cancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - a corrupt or truncated granule is reported, the others go on
            problems.append(f"{g['key']}: {type(exc).__name__}: {str(exc)[:120]}")
    comp = np.full((grid.n_rows, grid.n_cols), np.nan, dtype="float32")
    cells = total_count > 0
    comp[cells] = (total_sum[cells] / total_count[cells]).astype("float32")
    tif = nl_paths.radiance_tif_path(out_root, night, sat)
    grid.save_geotiff(comp, tif, {"date": night, "satellite": sat, "units": "nW cm-2 sr-1", "granules_count": len(sets), "clean_pixels": qa["surviving_clean_pixels"]})
    qa_path = nl_paths.qa_json_path(out_root, night, sat)
    qa_path.parent.mkdir(parents=True, exist_ok=True)
    qa_path.write_text(json.dumps(qa, indent=2), encoding="utf-8")
    valid = int(np.sum(np.isfinite(comp)))
    return {"date": night, "satellite": sat, "granules": len(sets), "valid_cells": valid, "mean_radiance_nW": float(np.nanmean(comp)) if valid else 0.0,
            "output_tif": tif.relative_to(out_root).as_posix(), "qa_json": qa_path.relative_to(out_root).as_posix(), "problems": problems}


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
    return {"nights": sorted({r["date"] for r in rows}), "files": len(rows), "problems": problems}
