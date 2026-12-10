"""The JPSS night-light DOWNLOAD pipeline (stage 1), ported from the JPSS project's `nightlight_pipeline/download.py` with the same rules and the same numbers.

For each IST night (19:00 -> 05:30) and each satellite (NOAA-20 `VJ1xx`, NOAA-21 `VJ2xx`, Suomi-NPP `VNPxx`):
  screened mode ("download")
    1. search DNB / geolocation / cloud-mask metadata for the night window (UTC-converted) over the area (NASA CMR through `earthaccess`);
    2. rank on metadata only: overlap with the area, moon index (illuminated fraction x sin altitude), sun altitude, estimated cross-track view angle;
    3. download the small cloud-mask files of the best 14 candidates and measure the clear fraction inside the area (class 3 = 1.0, class 2 = 0.5);
    4. score = overlap x clear x (1 - 0.7 x moon) x (0.6 + 0.4 x cos(view angle)); keep up to 10 granules per satellite and night with clear >= 0.15;
    5. download only the selected DNB + geolocation + cloud mask, plus every 375 m active-fire granule of the night (VJ114IMG / VJ214IMG).
  all-data mode ("all_data")
    every granule of the chosen products that touches the area in the night window (no sun / moon / cloud rules): DNB + GEO, CLDMSK, I-band (+ fire), M-band, and the
    Black Marble monthly / yearly composites (searched by calendar date range).

Nothing here talks to NASA directly: a `Source` does (`EarthaccessSource` for real, a fake in the tests), so the logic is tested without a network or an account.
Files land under `<data_dir>/raw/<product>/<SAT>/<night>/` (all-data) and `<data_dir>/preprocessed/{cloud,dnb,geo,fire}/<SAT>/<night>/` (screened), each with a manifest.csv and
a candidates_log.csv, exactly like the original. A dry run writes nothing and downloads nothing."""
from __future__ import annotations

import csv
import math
import os
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Protocol

from . import paths as nl_paths

IST = timezone(timedelta(hours=5, minutes=30))
UTC = timezone.utc

CMR_SEARCH_URL = "https://cmr.earthdata.nasa.gov/search/granules.json"
NRT_BASE_URL = "https://nrt3.modaps.eosdis.nasa.gov/archive/allData/5200/"
NRT_ARCHIVE_ROOT = "https://nrt3.modaps.eosdis.nasa.gov/archive/allData/"   # any NRT collection (5200 / 5201 / 5110), used to spot un-geolocated NRT listings
# LAADS archive: lists a product's files for one UTC day the moment they are archived (about 6 hours after acquisition), days BEFORE NASA's CMR search index has them.
# This is what the older download/download.py did ("LAADS archive fallback") and what the first Fotress port lost: without it a night's DNB / geolocation / cloud
# granules are "not available" for about three days, although they are on the server. Collection numbers are the LAADS archive sets (checked 2026-11-29).
LAADS_ARCHIVE_API = "https://ladsweb.modaps.eosdis.nasa.gov/api/v2/content/details/allData"
LAADS_COLLECTION: "dict[str, int]" = {"CLDMSK_L2_VIIRS_NOAA20": 5200, "CLDMSK_L2_VIIRS_NOAA21": 5110, "VJ114IMG": 5200, "VJ214IMG": 5200}
LAADS_COLLECTION.update({f"VJ{n}{p}": 5201 for n in ("102", "103", "202", "203") for p in ("DNB", "IMG", "MOD")})
# The NRT twin of a product knows each granule's footprint (CMR has it within hours); the archive listing has none, so it is the geographic filter. A cloud mask has no
# NRT twin for every satellite, so it follows the time slots of its satellite's DNB granules (the same 6-minute grid).
FOOTPRINT_TWIN = {"CLDMSK_L2_VIIRS_NOAA20": "VJ102DNB", "CLDMSK_L2_VIIRS_NOAA21": "VJ202DNB"}
PIPELINE_MODES = ("primary", "secondary", "auto")

# ---- cheap "is this file already here?" checks -----------------------------------------------------------------------------------------------------------
# The raw / pass folders are on the NAS where one stat() costs about 0.3 s, and the old code did ~6 stats per granule (is_file + stat, several times). A night has ~80 granules
# x 13 products, so a retry that downloaded NOTHING still took 45 minutes. Each folder is now listed ONCE (sizes included) and the answer is remembered for the run.
_DIRSIZES: "dict[str, dict[str, int]]" = {}


def _sizes(folder: Path) -> "dict[str, int]":
    key = str(folder)
    got = _DIRSIZES.get(key)
    if got is None:
        got = {}
        try:
            with os.scandir(folder) as it:
                for e in it:
                    try:
                        if e.is_file():
                            got[e.name] = e.stat().st_size
                    except OSError:
                        pass
        except OSError:
            pass
        _DIRSIZES[key] = got
    return got


def _have(path: Path) -> bool:
    """The file exists and is not empty (one folder listing per folder, not one stat per file)."""
    return _sizes(path.parent).get(path.name, 0) > 0


def _forget(folder: Path) -> None:
    _DIRSIZES.pop(str(folder), None)


DEFAULT_PIPELINE = "primary"

# ---- the numbers of the original config.py (every one is the JPSS value) ----
DEFAULT_AOI = (25.0, -15.0, 180.0, 75.0)        # Asia domain (west, south, east, north), the area the night-light pipeline covers
NIGHT_START_IST = dtime(19, 0)
NIGHT_END_IST = dtime(5, 30)
MIN_OVERLAP = 0.02
MOON_HARD = 0.60
MIN_CLEAR = 0.15
CLOUD_PROBE_MAX = 14
MAX_GRANULES_PER_NIGHT = 10
SUN_ALT_MAX = -18.0

SATS = {
    "NOAA20": dict(dnb="VJ102DNB", geo="VJ103DNB", cld="CLDMSK_L2_VIIRS_NOAA20", fire="VJ114IMG"),
    "NOAA21": dict(dnb="VJ202DNB", geo="VJ203DNB", cld="CLDMSK_L2_VIIRS_NOAA21", fire="VJ214IMG"),
    "SNPP": dict(dnb="VNP02DNB", geo="VNP03DNB", cld="CLDMSK_L2_VIIRS_SNPP", fire="VNP14IMG"),
}
ALL_PRODUCTS = {
    "NOAA20": {"dnb": [("dnb", "VJ102DNB"), ("geo", "VJ103DNB")], "cld": [("cloud", "CLDMSK_L2_VIIRS_NOAA20")],
               "img": [("fire", "VJ114IMG"), ("img", "VJ102IMG"), ("img_geo", "VJ103IMG")], "mod": [("mod", "VJ102MOD"), ("mod_geo", "VJ103MOD")]},
    "NOAA21": {"dnb": [("dnb", "VJ202DNB"), ("geo", "VJ203DNB")], "cld": [("cloud", "CLDMSK_L2_VIIRS_NOAA21")],
               "img": [("fire", "VJ214IMG"), ("img", "VJ202IMG"), ("img_geo", "VJ203IMG")], "mod": [("mod", "VJ202MOD"), ("mod_geo", "VJ203MOD")]},
    "SNPP": {"dnb": [("dnb", "VNP02DNB"), ("geo", "VNP03DNB")], "cld": [("cloud", "CLDMSK_L2_VIIRS_SNPP")],
             "img": [("fire", "VNP14IMG"), ("img", "VNP02IMG"), ("img_geo", "VNP03IMG")], "mod": [("mod", "VNP02MOD"), ("mod_geo", "VNP03MOD")]},
}
COMPOSITE_PRODUCTS = {"bm_monthly": ("VJ146A3", "Black Marble monthly"), "bm_yearly": ("VJ146A4", "Black Marble yearly")}
PRODUCT_KEYS = ("dnb", "cld", "img", "mod", *COMPOSITE_PRODUCTS)

# NASA's STANDARD cloud mask lags a night by ~8-21 h; the near-real-time (NRT) cloud mask of the same swaths is published within hours (CMR + sips-data.ssec.wisc.edu, same Earthdata token).
# Only NOAA-20 has one (NOAA-21 has no NRT cloud mask). It is used ONLY for time slots whose standard mask is not listed yet, is kept as a separate file (`..._cloud_nrt.nc` in the pass folder,
# `...001.nrt.nc` in raw/cloud) and is deleted the moment the standard mask of that slot has been downloaded. Same arrays (`geophysical_data/Integer_Cloud_Mask`, same grid); ~96% of the pixels
# are identical to the standard product. Switch off with JPSS_CLOUD_NRT=0.
CLOUD_NRT_SHORT = {"CLDMSK_L2_VIIRS_NOAA20": "CLDMSK_L2_VIIRS_NOAA20_NRT"}
CLOUD_NRT_ON = os.environ.get("JPSS_CLOUD_NRT", "1") != "0"


def _is_nrt(name: str) -> bool:
    return ".nrt." in (name or "").lower()
MANIFEST_COLS = ["night", "sat", "key", "t_utc", "dnb", "geo", "cld", "overlap", "clear", "moon", "vza_est", "score", "nasa_id"]
LOG_COLS = ["sat", "night", "key", "aoi_overlap", "moon_index", "sun_alt", "vza_est", "clear_frac", "score", "status"]


class Cancelled(Exception):
    """The run was stopped (the caller's `check` raised): nothing more is searched or downloaded."""


class Source(Protocol):
    """Where granules come from. A granule is a dict-like object with the CMR 'umm' record and `data_links()` (what `earthaccess` returns)."""
    def login(self) -> None: ...
    def search(self, short_name: str, t0: datetime, t1: datetime, bbox: "tuple[float, float, float, float]") -> list: ...
    def download(self, granules: list, folder: Path) -> None: ...


# ------------------------------------------------------------------ the area
def aoi_polygon(aoi: "tuple[float, float, float, float]", polygon: Any = None):
    """The area as a shapely geometry: a drawn / country polygon when one was given, else the bounding box (split at the antimeridian when west > east)."""
    from shapely.geometry import box
    from shapely.ops import unary_union

    if polygon is not None:
        return polygon
    w, s, e, n = aoi
    return box(w, s, e, n) if w <= e else unary_union([box(w, s, 180.0, n), box(-180.0, s, e, n)])


def parse_polygon(data: Any):
    """A polygon from GeoJSON (Feature / FeatureCollection / geometry) or a list of [lat, lon] / [lon, lat] points. None when it is nothing usable. Same reading as the original."""
    import shapely
    from shapely.geometry import Polygon, shape
    from shapely.ops import unary_union

    if not data:
        return None
    try:
        poly = None
        if isinstance(data, dict):
            if data.get("type") == "FeatureCollection":
                geoms = [shapely.make_valid(shape(f["geometry"])) if not shape(f["geometry"]).is_valid else shape(f["geometry"]) for f in data.get("features", []) if f.get("geometry")]
                poly = unary_union(geoms) if geoms else None
            elif data.get("type") == "GeometryCollection":
                geoms = [shape(g) for g in data.get("geometries", []) if g]
                poly = unary_union([shapely.make_valid(g) if not g.is_valid else g for g in geoms]) if geoms else None
            else:
                poly = shape(data.get("geometry", data))
        elif isinstance(data, list) and len(data) >= 3:
            coords = []
            for pt in data:
                if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                    a, b = float(pt[0]), float(pt[1])
                    lat, lon = (a, b) if abs(a) <= 90.0 and abs(b) <= 180.0 else (b, a)          # [lat, lon] when that fits, else [lon, lat]
                    coords.append((lon, lat))
            poly = Polygon(coords)
        if poly is None or poly.is_empty:
            return None
        return shapely.make_valid(poly) if not poly.is_valid else poly
    except Exception:  # noqa: BLE001 - an unusable polygon means "use the box", as in the original
        return None


# ------------------------------------------------------------------ time helpers
def gname(g: Any) -> str:
    """The standard granule file name (e.g. VJ102DNB.A2026300.1930.002.nc)."""
    try:
        for ident in g.get("umm", {}).get("DataGranule", {}).get("Identifiers", []):
            if ident.get("IdentifierType") == "ProducerGranuleId":
                return ident["Identifier"]
    except Exception:  # noqa: BLE001
        pass
    try:
        links = g.data_links()
        if links:
            return Path(links[0]).name
    except Exception:  # noqa: BLE001
        pass
    gur = g.get("umm", {}).get("GranuleUR", "")
    if ".A" in gur:
        return gur
    return g.get("meta", {}).get("native-id", "")


def acq_key(name: str) -> Optional[str]:
    if not name:
        return None
    m = re.search(r"\.(A\d{7})\.(\d{4})\.", name) or re.search(r"(A\d{7})[._](\d{4})", name)
    return f"{m.group(1)}.{m.group(2)}" if m else None


def acq_time(name: str) -> datetime:
    if not name:
        raise ValueError("Cannot parse acquisition time from empty granule name")
    m = re.search(r"\.A(\d{4})(\d{3})\.(\d{2})(\d{2})\.", name) or re.search(r"A(\d{4})(\d{3})[._](\d{2})(\d{2})", name)
    if not m:
        raise ValueError(f"Could not parse acquisition time from granule name: {name}")
    y, doy, hh, mm = (int(x) for x in m.groups())
    return datetime(y, 1, 1, tzinfo=UTC) + timedelta(days=doy - 1, hours=hh, minutes=mm)


def in_ist_night(t_utc: datetime) -> bool:
    t = t_utc.astimezone(IST).time()
    return t >= NIGHT_START_IST or t < NIGHT_END_IST


def night_id_of(t_utc: datetime) -> date:
    """Night ID = the IST calendar date of the evening on which the night starts."""
    return (t_utc.astimezone(IST) - timedelta(hours=12)).date()


def night_window_utc(nid: date) -> "tuple[datetime, datetime]":
    s = datetime.combine(nid, NIGHT_START_IST, tzinfo=IST)
    e = datetime.combine(nid + timedelta(days=1), NIGHT_END_IST, tzinfo=IST)
    return s.astimezone(UTC), e.astimezone(UTC)


def parse_nights(start: Optional[str] = None, end: Optional[str] = None, latest: bool = False, now: Optional[datetime] = None, latency_hours: float = 0.0) -> list[date]:
    """The nights to do: the latest finished night, or start..end (end defaults to start)."""
    if latest:
        cutoff = (now or datetime.now(UTC)) - timedelta(hours=latency_hours)
        nid = night_id_of(cutoff)
        if night_window_utc(nid)[1] > cutoff:
            nid -= timedelta(days=1)
        return [nid]
    if not start:
        raise ValueError("give a start night (or ask for the latest night)")
    s = date.fromisoformat(start)
    e = date.fromisoformat(end or start)
    if e < s:
        raise ValueError("the end night is before the start night")
    if (e - s).days > 60:
        raise ValueError("at most 61 nights in one request")
    return [s + timedelta(days=i) for i in range((e - s).days + 1)]


# ------------------------------------------------------------------ geometry
def footprint(g: Any):
    import shapely
    from shapely.geometry import box, shape

    geom = g["umm"]["SpatialExtent"]["HorizontalSpatialDomain"]["Geometry"]
    poly = None
    if "GPolygons" in geom:
        pts = geom["GPolygons"][0]["Boundary"]["Points"]
        coords = [(p["Longitude"], p["Latitude"]) for p in pts]
        if coords and coords[0] != coords[-1]:
            coords.append(coords[0])
        try:
            poly = shape({"type": "Polygon", "coordinates": [coords]})
        except Exception:  # noqa: BLE001
            poly = None
    elif "BoundingRectangles" in geom:
        r = geom["BoundingRectangles"][0]
        poly = box(r["WestBoundingCoordinate"], r["SouthBoundingCoordinate"], r["EastBoundingCoordinate"], r["NorthBoundingCoordinate"])
    if poly is not None and not poly.is_valid:
        try:
            poly = shapely.make_valid(poly)
        except Exception:  # noqa: BLE001
            try:
                poly = poly.buffer(0)
            except Exception:  # noqa: BLE001
                pass
    return poly


def cross_track_km(poly: Any, pt: Any) -> float:
    """Distance of `pt` from the granule centre line, across the swath (km)."""
    import numpy as np

    c = poly.centroid
    kx, ky = 111.32 * math.cos(math.radians(c.y)), 110.57
    xy = [((x - c.x) * kx, (y - c.y) * ky) for x, y in poly.minimum_rotated_rectangle.exterior.coords][:4]
    e1, e2 = np.subtract(xy[1], xy[0]), np.subtract(xy[2], xy[1])
    short = e1 if np.linalg.norm(e1) < np.linalg.norm(e2) else e2
    n = np.linalg.norm(short)
    if n == 0:
        return 0.0
    u = short / n
    return abs(float(np.array([(pt.x - c.x) * kx, (pt.y - c.y) * ky]) @ u))


def vza_from_offset(d_km: float, R: float = 6371.0, h: float = 824.0) -> float:
    """Ground view-zenith angle for a point d_km from the nadir track (VIIRS altitude ~824 km)."""
    lam = d_km / R
    eta = math.atan2(math.sin(lam), (R + h) / R - math.cos(lam))
    return math.degrees(eta + lam)


def astro(pt: Any, t_utc: datetime) -> "tuple[float, float, float]":
    """(sun altitude deg, moon altitude deg, moon illuminated fraction) at the point and time."""
    import ephem

    ob = ephem.Observer()
    ob.lon, ob.lat, ob.elevation, ob.pressure = str(pt.x), str(pt.y), 0, 0
    ob.date = t_utc.strftime("%Y/%m/%d %H:%M:%S")
    sun, moon = ephem.Sun(), ephem.Moon()
    sun.compute(ob)
    moon.compute(ob)
    return math.degrees(sun.alt), math.degrees(moon.alt), moon.phase / 100.0


def moon_index(illum: float, moon_alt_deg: float) -> float:
    """Heuristic lunar-contamination proxy = illuminated fraction x sin(moon altitude), 0 if below the horizon."""
    return illum * max(math.sin(math.radians(moon_alt_deg)), 0.0)


# ------------------------------------------------------------------ candidates
@dataclass
class Cand:
    sat: str
    key: str
    t_utc: datetime
    night: date
    overlap: float
    moon: float
    sun_alt: float
    vza_est: float
    g_dnb: Any = field(repr=False)
    g_geo: Any = field(repr=False)
    g_cld: Any = field(repr=False)
    clear: float = float("nan")
    score: float = 0.0
    status: str = "candidate"

    def prelim(self) -> float:
        return self.overlap * (1 - 0.7 * self.moon) * (0.6 + 0.4 * math.cos(math.radians(self.vza_est)))

    def final_score(self) -> float:
        return self.overlap * self.clear * (1 - 0.7 * self.moon) * (0.6 + 0.4 * math.cos(math.radians(self.vza_est)))


def local_name(g: Any) -> str:
    return Path(g.data_links()[0]).name


def clear_fraction(path: Path, aoi: "tuple[float, float, float, float]") -> float:
    """Clear-sky fraction inside the area from a CLDMSK granule (3 = confident clear, 2 = probably clear)."""
    import numpy as np
    from netCDF4 import Dataset

    def read(ds, *paths):
        for p in paths:
            try:
                node = ds
                parts = p.split("/")
                for part in parts[:-1]:
                    node = node.groups[part]
                v = node.variables[parts[-1]]
            except (KeyError, AttributeError):
                continue
            return np.ma.filled(np.ma.asarray(v[...]).astype(np.float32), np.nan)
        return None

    with Dataset(path) as ds:
        m = read(ds, "geophysical_data/Integer_Cloud_Mask", "geophysical_data_hires/Integer_Cloud_Mask")
        la = read(ds, "geolocation_data/latitude")
        lo = read(ds, "geolocation_data/longitude")
    if m is None or la is None or m.shape != la.shape:
        return float("nan")
    s = 4
    m, la, lo = m[::s, ::s], la[::s, ::s], lo[::s, ::s]
    W, S, E, N = aoi
    base = np.isfinite(la) & np.isfinite(lo) & (la >= S) & (la <= N) & np.isfinite(m)
    ins = base & (lo >= W) & (lo <= E) if W <= E else base & ((lo >= W) | (lo <= E))
    if not ins.any():
        return 0.0
    v = m[ins]
    return float(np.mean(v == 3) + 0.5 * np.mean(v == 2))


# ------------------------------------------------------------------ the run
@dataclass
class Request:
    nights: list[date]
    mode: str = "all_data"                              # "all_data" (every granule) or "download" (screened and ranked)
    dry_run: bool = False
    with_fire: bool = True
    products: list[str] = field(default_factory=lambda: ["dnb", "cld", "img", "mod"])
    satellites: list[str] = field(default_factory=lambda: ["NOAA20", "NOAA21"])
    aoi: "tuple[float, float, float, float]" = DEFAULT_AOI
    polygon: Any = None                                 # a shapely geometry (from `parse_polygon`) or None


@dataclass
class Outcome:
    found: int = 0
    downloaded: int = 0
    failed: int = 0
    selected: int = 0
    log_rows: list = field(default_factory=list)
    manifest_rows: list = field(default_factory=list)
    summary: list = field(default_factory=list)


class Downloader:
    """One download run. `source` talks to NASA; `data_dir` is where files and the two csv logs go (None only for a dry run); `say(text, pct)` reports progress; `check()` raises when stopped."""

    def __init__(self, source: Source, data_dir: Optional[Path], say: Optional[Callable[[str, Optional[float]], None]] = None, check: Optional[Callable[[], None]] = None):
        self.source = source
        self.data_dir = Path(data_dir) if data_dir else None
        self.say = say or (lambda text, pct=None: None)
        self.check = check or (lambda: None)

    # -- files --
    def _raw(self) -> Path:
        assert self.data_dir is not None
        return self.data_dir / "raw"

    def _screened(self) -> Path:
        assert self.data_dir is not None
        return self.data_dir / "preprocessed"

    def fetch(self, granules: list, folder: Path) -> dict:
        folder.mkdir(parents=True, exist_ok=True)
        todo = [g for g in granules if not _have(folder / local_name(g))]
        if todo:
            self.source.download(todo, folder)
            _forget(folder)
        return {gname(g): folder / local_name(g) for g in granules if _have(folder / local_name(g))}

    def mirror_raw(self, role: str, sat: str, night: Any, name: str, source: Path) -> Optional[Path]:
        """Make a downloaded granule visible where the processing reads it: `raw/<role>/<SAT>/<night>/<NASA's own file name>`.
        The pass folders (`nights/<Y>/<night>/passes/...`, renamed to IST time) are the Fotress layout; `tools/process_new_data.py` (viirs_india.manifest.scan_raw_archive) and the daily job's
        "is the night complete" count only read `raw/`. Without this hand-off a night that downloaded perfectly looked empty (0 DNB / 0 cloud) and was never processed. A hard link costs no
        space (the NAS supports them); where that is refused the file is copied. An existing file is never touched."""
        dest = self._raw() / role / sat / str(night) / name
        try:
            if _have(dest):
                return dest
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(f".{dest.name}.{os.getpid()}.part")
            try:
                os.link(source, tmp)
            except OSError:
                shutil.copy2(source, tmp)
            tmp.replace(dest)
            try:
                _sizes(dest.parent)[dest.name] = dest.stat().st_size
            except OSError:
                _forget(dest.parent)
            return dest
        except OSError as exc:  # noqa: BLE001 - never lose the download over the hand-off; the check reports a missing raw file
            self.say(f"[WARN] could not place {name} in raw/{role}: {exc}", None)
            return None

    def fetch_named(self, items: list[tuple[Any, Path]]) -> dict[str, Path]:
        """Download granules into target clean IST filenames (grouping downloads by pass folder)."""
        by_dir: dict[Path, list[tuple[Any, Path]]] = {}
        for g, target in items:
            by_dir.setdefault(target.parent, []).append((g, target))
        for pass_dir, pairs in by_dir.items():
            pass_dir.mkdir(parents=True, exist_ok=True)
            todo: list[tuple[Any, Path]] = []
            for g, target in pairs:
                if _have(target):
                    continue
                legacy = pass_dir / local_name(g)
                if _have(legacy):
                    legacy.replace(target)
                    _forget(pass_dir)
                else:
                    todo.append((g, target))
            if todo:
                stage = pass_dir / ".staging"
                stage.mkdir(parents=True, exist_ok=True)
                self.source.download([g for g, _ in todo], stage)
                for g, target in todo:
                    got = stage / local_name(g)
                    if got.is_file() and got.stat().st_size > 0:
                        got.replace(target)
                try:
                    stage.rmdir()
                except OSError:
                    pass
                _forget(pass_dir)
        return {gname(g): target for g, target in items if _have(target)}

    # -- entry --
    def run(self, req: Request) -> Outcome:
        _DIRSIZES.clear()                                  # folder listings are remembered for ONE run only: this service lives for days, so stale entries would hide deleted / empty files
        _PASSIDX.clear()
        if not req.nights:
            raise ValueError("no nights to do")
        if not req.dry_run and self.data_dir is None:
            raise ValueError("no folder for the downloaded files is set up (INGEST_NIGHTLIGHT_DATA); only a dry run is possible")
        for s in req.satellites:
            if s not in SATS:
                raise ValueError(f"unknown satellite {s!r}; use {', '.join(SATS)}")
        for p in req.products:
            if p not in PRODUCT_KEYS:
                raise ValueError(f"unknown product {p!r}; use {', '.join(PRODUCT_KEYS)}")
        try:
            self.source.login()
            out = self._all_data(req) if req.mode == "all_data" else self._screened_run(req)
            self._write_logs(req, out)
            return out
        finally:
            if not req.dry_run:
                invalidate_tables_cache()

    # -- all-data mode --
    def _all_data(self, req: Request) -> Outcome:
        out = Outcome()
        poly = aoi_polygon(req.aoi, req.polygon)
        nset = set(req.nights)
        t0, t1 = night_window_utc(req.nights[0])[0], night_window_utc(req.nights[-1])[1]
        composites = [p for p in req.products if p in COMPOSITE_PRODUCTS]
        queries = [(sat, pk, folder, short) for sat in req.satellites for pk in req.products if pk in ALL_PRODUCTS[sat] for folder, short in ALL_PRODUCTS[sat][pk]]
        out.summary.append(f"Night window IST {NIGHT_START_IST:%H:%M} -> {NIGHT_END_IST:%H:%M} next day; UTC {t0:%Y-%m-%d %H:%M} -> {t1:%Y-%m-%d %H:%M}; {'DRY RUN (preview only)' if req.dry_run else 'LIVE DOWNLOAD'}")
        # Map (sat, night) -> pass groups computed across all discovered times of that night & satellite
        collected: list[tuple[str, str, str, str, date, list[tuple[Any, str, str, datetime, float]]]] = []
        core_times: dict[tuple[date, str], set[datetime]] = {}
        all_times: dict[tuple[date, str], set[datetime]] = {}
        for qi, (sat, pk, folder_sub, short) in enumerate(queries):
            self.check()
            pct = 100.0 * qi / max(1, len(queries) + len(composites))
            self.say(f"[{sat}] [{pk.upper()}] searching NASA CMR for {short}", pct)
            try:
                granules = self.source.search(short, t0, t1, tuple(req.aoi))
                nrt_short = CLOUD_NRT_SHORT.get(short) if CLOUD_NRT_ON else None
                if nrt_short:
                    try:
                        std_slots = {acq_key(gname(g)) for g in granules}
                        extra = [g for g in self.source.search(nrt_short, t0, t1, tuple(req.aoi)) if acq_key(gname(g)) not in std_slots]
                        if extra:
                            granules = list(granules) + extra
                            out.summary.append(f"[{sat}] {short}: {len(extra)} time slots have no standard cloud mask yet; taking NASA's near-real-time mask for them")
                            self.say(f"[{sat}] [CLD] {len(extra)} cloud masks from the NRT product (standard ones are not published yet)", None)
                    except Cancelled:
                        raise
                    except Exception as exc:  # noqa: BLE001 - the NRT source is a bonus; the standard search above already worked
                        out.summary.append(f"[{sat}] {nrt_short}: NRT search failed ({str(exc)[:100]})")
            except Cancelled:
                raise
            except Exception as exc:  # noqa: BLE001 - one product failing must not stop the others (as in the original)
                out.summary.append(f"[{sat}] {short}: search failed ({str(exc)[:120]})")
                continue
            by_night: dict[date, list] = {}
            for g in granules:
                name = gname(g)
                try:
                    t = acq_time(name)
                except Exception:  # noqa: BLE001
                    continue
                if not in_ist_night(t) or night_id_of(t) not in nset:
                    continue
                fp = footprint(g)
                if fp is None:
                    continue
                ov = _overlap(fp, poly)
                if ov is None:
                    continue
                nid = night_id_of(t)
                by_night.setdefault(nid, []).append((g, name, acq_key(name) or name, t, ov))
                all_times.setdefault((nid, sat), set()).add(t)
                if pk in ("dnb", "cld"):
                    core_times.setdefault((nid, sat), set()).add(t)
            for nid, glist in sorted(by_night.items()):
                collected.append((sat, pk, folder_sub, short, nid, glist))

        # Anchor orbit pass grouping on DNB/CLD swaths so wide global/daytime ancillary products never merge separate night passes
        times_by_ns = {ns: core_times.get(ns) or all_times[ns] for ns in all_times}
        pass_maps = {ns: nl_paths.assign_pass_groups(ts) for ns, ts in times_by_ns.items()}
        for sat, pk, folder_sub, short, nid, glist in collected:
            self.check()
            anchors = core_times.get((nid, sat))
            if anchors and pk not in ("dnb", "cld"):
                # Un-geolocated NRT directory listings have no spatial metadata; keep only granules matching actual DNB/CLD overpass instants
                glist = [item for item in glist if (not any(NRT_ARCHIVE_ROOT in str(u) for u in (item[0].data_links() if hasattr(item[0], "data_links") else [])) or item[3] in anchors)]
            out.found += len(glist)
            out.summary.append(f"[{sat}] {short} night {nid}: {len(glist)} granules in the window")
            if req.dry_run:
                for g, name, k, t, ov in glist:
                    out.log_rows.append([sat, str(nid), k, round(ov, 4), "", "", "", "", "", f"ALL-DATA PREVIEW ({short})"])
                continue
            assert self.data_dir is not None
            self.say(f"[{sat}] {short} night {nid}: downloading {len(glist)} granules", None)
            pmap = pass_maps[(nid, sat)]
            pbase = nl_paths.passes_dir(self.data_dir, str(nid))
            items = []
            for g, name, k, t, ov in glist:
                if t in pmap:
                    pno, pstart = pmap[t]
                else:
                    nearest = min(pmap, key=lambda at_t: abs((at_t - t).total_seconds()))
                    pno, pstart = pmap[nearest]
                pdir = _stable_pass_dir(pbase, pno, pstart, t, sat)
                items.append((g, pdir / nl_paths.granule_filename(sat, t, folder_sub + "_nrt" if _is_nrt(name) else folder_sub)))
            got = self.fetch_named(items)
            _note_files(pbase, [target for _, target in items])
            out.downloaded += len(got)
            out.failed += len(glist) - len(got)
            for g, name, k, t, ov in glist:
                p = got.get(name)
                out.log_rows.append([sat, str(nid), k, round(ov, 4), "", "", "", "", "", f"ALL-DATA INGESTED ({short})" if p else "DOWNLOAD FAILED"])
                if p:
                    self.mirror_raw(folder_sub, sat, nid, name, p)
                    rel = p.relative_to(self.data_dir).as_posix()
                    out.manifest_rows.append(dict(
                        night=str(nid), sat=sat, key=k, t_utc=t.isoformat(),
                        dnb=rel if folder_sub == "dnb" else "",
                        geo=rel if folder_sub in ("geo", "img_geo", "mod_geo") else "",
                        cld=rel if folder_sub == "cloud" else "",
                        overlap=round(ov, 4), clear=1.0, moon=0.0, vza_est=0.0, score=round(ov, 4), nasa_id=name,
                    ))
        if not req.dry_run and CLOUD_NRT_ON and "cld" in req.products:
            for sat in req.satellites:
                for nid in sorted(nset):
                    self._drop_superseded_nrt(sat, str(nid), out)
        if composites:
            self._composites(req, out, len(queries))
        return out

    def _drop_superseded_nrt(self, sat: str, night: str, out: "Outcome") -> None:
        """A near-real-time cloud mask is only a stand-in: once the standard mask of the same time slot is on disk, delete the NRT file (pass folder copy and raw/ copy)."""
        try:
            raw_dir = self._raw() / "cloud" / sat / night
            names = os.listdir(raw_dir) if raw_dir.is_dir() else []
            std = {acq_key(n) for n in names if n.endswith(".nc") and not _is_nrt(n)}
            gone = 0
            for n in names:
                if _is_nrt(n) and acq_key(n) in std:
                    (raw_dir / n).unlink(missing_ok=True)
                    gone += 1
            if gone:
                _forget(raw_dir)
            pbase = nl_paths.passes_dir(self.data_dir, night)
            if pbase.is_dir():
                for pdir in pbase.iterdir():
                    if not pdir.is_dir() or not pdir.name.lower().endswith("_" + sat.lower()):
                        continue
                    for f in list(pdir.glob("*_cloud_nrt.nc")):
                        if (pdir / f.name.replace("_cloud_nrt.nc", "_cloud.nc")).is_file():
                            f.unlink(missing_ok=True)
                            gone += 1
                    _forget(pdir)
                _PASSIDX.pop(str(pbase), None)
            if gone:
                out.summary.append(f"[{sat}] night {night}: {gone} near-real-time cloud-mask file(s) replaced by the standard product")
        except OSError as exc:  # noqa: BLE001 - housekeeping only
            self.say(f"[WARN] could not clean up NRT cloud masks for {sat} {night}: {exc}", None)

    def _composites(self, req: Request, out: Outcome, done_queries: int) -> None:
        """Black Marble monthly / yearly tiles for the area: not nightly granules, so they are searched by the calendar range of the nights."""
        t0 = datetime.combine(min(req.nights), datetime.min.time(), tzinfo=UTC)
        t1 = datetime.combine(max(req.nights), datetime.max.time().replace(microsecond=0), tzinfo=UTC)
        for key in [p for p in req.products if p in COMPOSITE_PRODUCTS]:
            self.check()
            short, label = COMPOSITE_PRODUCTS[key]
            self.say(f"[NOAA20] [{key.upper()}] searching NASA CMR for {label} {short}", None)
            try:
                granules = self.source.search(short, t0, t1, tuple(req.aoi))
            except Cancelled:
                raise
            except Exception as exc:  # noqa: BLE001
                out.summary.append(f"[{short}] search failed ({str(exc)[:120]})")
                continue
            out.found += len(granules)
            out.summary.append(f"[{short}] {len(granules)} tiles intersect the area")
            if req.dry_run or not granules:
                continue
            assert self.data_dir is not None
            got = self.fetch(granules, nl_paths.composites_dir(self.data_dir) / "blackmarble" / short)
            out.downloaded += len(got)
            out.failed += len(granules) - len(got)

    # -- screened mode --
    def _screened_run(self, req: Request) -> Outcome:
        out = Outcome()
        poly = aoi_polygon(req.aoi, req.polygon)
        nset = set(req.nights)
        t0, t1 = night_window_utc(req.nights[0])[0], night_window_utc(req.nights[-1])[1]
        total = max(1, len(req.satellites) * len(req.nights))
        step = 0
        out.summary.append(f"Screened and ranked: UTC {t0:%Y-%m-%d %H:%M} -> {t1:%Y-%m-%d %H:%M}; {'DRY RUN (preview only)' if req.dry_run else 'LIVE DOWNLOAD'}")
        for sat in req.satellites:
            P = SATS[sat]
            self.check()
            self.say(f"[{sat}] searching {t0:%Y-%m-%d %H:%M} -> {t1:%Y-%m-%d %H:%M} UTC", 100.0 * step / total)
            dnb, geo, cld = (self.source.search(P[k], t0, t1, tuple(req.aoi)) for k in ("dnb", "geo", "cld"))
            geo_by = {acq_key(gname(g)): g for g in geo}
            cld_by = {acq_key(gname(g)): g for g in cld}
            by_night: dict[date, list[Cand]] = {}
            for g in dnb:
                name = gname(g)
                try:
                    t = acq_time(name)
                except Exception:  # noqa: BLE001
                    continue
                if not in_ist_night(t) or night_id_of(t) not in nset:
                    continue
                k = acq_key(name)
                fp = footprint(g)
                if fp is None or k not in geo_by or k not in cld_by:
                    out.log_rows.append([sat, night_id_of(t), k, "", "", "", "", "", "", "no footprint / missing geo or cloud pair"])
                    continue
                inter = _intersection(fp, poly)
                if inter is None:
                    continue
                ov = inter.area / poly.area
                sun_alt, moon_alt, illum = astro(poly.centroid, t + timedelta(minutes=3))          # ephemeris at the granule time and the area centre (as specified)
                c = Cand(sat, k, t, night_id_of(t), ov, moon_index(illum, moon_alt), sun_alt, vza_from_offset(cross_track_km(fp, inter.centroid)), g, geo_by[k], cld_by[k])
                if ov < MIN_OVERLAP:
                    c.status = "reject: small AOI overlap"
                elif c.sun_alt > SUN_ALT_MAX:
                    c.status = "reject: not astronomical night"
                elif c.moon > MOON_HARD:
                    c.status = "reject: bright moon"
                by_night.setdefault(c.night, []).append(c)
            for nid, cands in sorted(by_night.items()):
                self.check()
                ok = sorted([c for c in cands if c.status == "candidate"], key=lambda c: -c.prelim())
                probe = ok[:CLOUD_PROBE_MAX]
                for c in ok[CLOUD_PROBE_MAX:]:
                    c.status = "skip: not probed"
                if probe and not req.dry_run:
                    assert self.data_dir is not None
                    self.say(f"[{sat}] night {nid}: probing {len(probe)} cloud masks", 100.0 * step / total)
                    probe_dir = nl_paths.night_dir(self.data_dir, str(nid)) / ".cloud_probe" / sat.lower()
                    paths = self.fetch([c.g_cld for c in probe], probe_dir)
                    for c in probe:
                        p = paths.get(gname(c.g_cld))
                        c.clear = clear_fraction(p, req.aoi) if p else float("nan")
                for c in probe:
                    if req.dry_run:
                        c.clear = 1.0
                    if not _finite(c.clear):
                        c.status = "reject: cloud mask unreadable"
                        continue
                    c.score = c.final_score()
                    if c.clear < MIN_CLEAR:
                        c.status = "reject: cloudy"
                keep = sorted([c for c in probe if c.status == "candidate"], key=lambda c: -c.score)[:MAX_GRANULES_PER_NIGHT]
                for c in keep:
                    c.status = "SELECTED"
                for c in probe:
                    if c.status == "candidate":
                        c.status = "skip: over per-night cap"
                out.found += len(cands)
                out.selected += len(keep)
                out.summary.append(f"{sat} night {nid}: {len(cands)} granules in the window, {len(keep)} selected")
                if keep and not req.dry_run:
                    assert self.data_dir is not None
                    self.say(f"[{sat}] night {nid}: downloading {len(keep)} selected sets", 100.0 * step / total)
                    pmap = nl_paths.assign_pass_groups([c.t_utc for c in keep])
                    pbase = nl_paths.passes_dir(self.data_dir, str(nid))
                    probe_dir = nl_paths.night_dir(self.data_dir, str(nid)) / ".cloud_probe" / sat.lower()
                    dl_items: list[tuple[Any, Path]] = []
                    c_targets: dict[str, tuple[Path, Path, Path]] = {}
                    for c in keep:
                        pno, pstart = pmap[c.t_utc]
                        pdir = _stable_pass_dir(pbase, pno, pstart, c.t_utc, sat)
                        pdir.mkdir(parents=True, exist_ok=True)
                        d_dst = pdir / nl_paths.granule_filename(sat, c.t_utc, "dnb")
                        g_dst = pdir / nl_paths.granule_filename(sat, c.t_utc, "geo")
                        c_dst = pdir / nl_paths.granule_filename(sat, c.t_utc, "cloud")
                        dl_items.extend([(c.g_dnb, d_dst), (c.g_geo, g_dst)])
                        probed_c = probe_dir / local_name(c.g_cld)
                        if probed_c.is_file():
                            probed_c.replace(c_dst)
                        elif not c_dst.is_file():
                            dl_items.append((c.g_cld, c_dst))
                        c_targets[c.key] = (d_dst, g_dst, c_dst)
                    self.fetch_named(dl_items)
                    for c in keep:
                        d, g_, cl = c_targets[c.key]
                        if not (d.is_file() and g_.is_file() and cl.is_file()):
                            c.status = "download failed"
                            out.failed += 1
                            continue
                        out.downloaded += 3
                        out.manifest_rows.append(dict(
                            night=str(nid), sat=sat, key=c.key, t_utc=c.t_utc.isoformat(),
                            dnb=d.relative_to(self.data_dir).as_posix(),
                            geo=g_.relative_to(self.data_dir).as_posix(),
                            cld=cl.relative_to(self.data_dir).as_posix(),
                            overlap=round(c.overlap, 4), clear=round(c.clear, 3), moon=round(c.moon, 3),
                            vza_est=round(c.vza_est, 1), score=round(c.score, 4), nasa_id=gname(c.g_dnb),
                        ))
                if not req.dry_run and self.data_dir is not None:
                    probe_dir = nl_paths.night_dir(self.data_dir, str(nid)) / ".cloud_probe" / sat.lower()
                    if probe_dir.is_dir():
                        import shutil
                        shutil.rmtree(probe_dir.parent, ignore_errors=True)
                for c in cands:
                    out.log_rows.append([sat, c.night, c.key, round(c.overlap, 4), round(c.moon, 3), round(c.sun_alt, 1), round(c.vza_est, 1),
                                         round(c.clear, 3) if _finite(c.clear) else "", round(c.score, 4), c.status])
                step += 1
            if req.with_fire and not req.dry_run:
                fire = self.source.search(P["fire"], t0, t1, tuple(req.aoi))
                fnights: dict[date, list] = {}
                for g in fire:
                    try:
                        t = acq_time(gname(g))
                    except Exception:  # noqa: BLE001
                        continue
                    if in_ist_night(t) and night_id_of(t) in nset:
                        fnights.setdefault(night_id_of(t), []).append(g)
                for nid, gl in fnights.items():
                    self.check()
                    assert self.data_dir is not None
                    ftimes = []
                    for fg in gl:
                        try:
                            ftimes.append((fg, acq_time(gname(fg))))
                        except Exception:
                            pass
                    pmap = nl_paths.assign_pass_groups([t for _, t in ftimes])
                    pbase = nl_paths.passes_dir(self.data_dir, str(nid))
                    fitems = [(fg, _stable_pass_dir(pbase, *pmap[t], t, sat) / nl_paths.granule_filename(sat, t, "fire")) for fg, t in ftimes]
                    got = self.fetch_named(fitems)
                    out.downloaded += len(got)
                    out.summary.append(f"{sat} night {nid}: {len(got)} fire granules")
            step = max(step, 1)
        return out

    # -- the two csv files --
    def _write_logs(self, req: Request, out: Outcome) -> None:
        if req.dry_run or self.data_dir is None:
            return
        self.data_dir.mkdir(parents=True, exist_ok=True)
        if out.log_rows:
            f = nl_paths.candidates_log_path(self.data_dir)
            new = not f.exists() or f.stat().st_size == 0
            with open(f, "a", newline="") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(LOG_COLS)
                w.writerows(out.log_rows)
        if out.manifest_rows:
            update_manifest(out.manifest_rows, req.nights, nl_paths.manifest_path(self.data_dir))
        invalidate_tables_cache()


def _finite(x: float) -> bool:
    return isinstance(x, float) and math.isfinite(x)


def _intersection(fp: Any, poly: Any):
    """The part of the granule inside the area, or None when they do not meet (a broken footprint is repaired once, as in the original)."""
    import shapely

    try:
        if not fp.intersects(poly):
            return None
        inter = fp.intersection(poly)
    except Exception:  # noqa: BLE001
        try:
            fp = shapely.make_valid(fp)
            if not fp.intersects(poly):
                return None
            inter = fp.intersection(poly)
        except Exception:  # noqa: BLE001
            return None
    return None if inter.is_empty else inter


def _overlap(fp: Any, poly: Any) -> Optional[float]:
    inter = _intersection(fp, poly)
    return None if inter is None else inter.area / poly.area


_PASSIDX: "dict[str, dict[str, set[str]]]" = {}


def _pass_index(pbase: Path) -> "dict[str, set[str]]":
    """{pass folder name: its .nc file names} for one night, read ONCE per run. The old code listed every pass folder again for EVERY granule (about 1,000 NAS calls per product, minutes per
    product even when nothing new was downloaded)."""
    key = str(pbase)
    idx = _PASSIDX.get(key)
    if idx is None:
        idx = {}
        try:
            with os.scandir(pbase) as it:
                for e in it:
                    try:
                        if e.is_dir():
                            try:
                                idx[e.name] = {x for x in os.listdir(e.path) if x.endswith(".nc")}
                            except OSError:
                                idx[e.name] = set()
                    except OSError:
                        pass
        except OSError:
            pass
        _PASSIDX[key] = idx
    return idx


def _note_files(pbase: Path, targets: "list[Path]") -> None:
    """Remember the files a fetch just placed, so the next product finds the same pass folders without listing the NAS again."""
    idx = _pass_index(pbase)
    for t in targets:
        if _have(t):
            idx.setdefault(t.parent.name, set()).add(t.name)


def _stable_pass_dir(pbase: Path, pno: int, pstart: datetime, t: datetime, sat: str) -> Path:
    """Reuse an existing pass folder on retries (by exact granule timestamp or within PASS_GAP_MINUTES) so late passes never shift and duplicate downloads."""
    sat_l = sat.lower()
    t_ist = t.astimezone(IST)
    idx = _pass_index(pbase)
    if idx:
        prefix = f"{sat_l}_{t_ist:%Y-%m-%d}_{t_ist:%H%M}IST_"
        for name in sorted(idx):
            if any(f.startswith(prefix) for f in idx[name]):
                return pbase / name
        best_dir: Optional[Path] = None
        best_gap = timedelta(minutes=nl_paths.PASS_GAP_MINUTES + 1)
        for name in sorted(idx):
            pm = nl_paths.PASS_DIR_RE.match(name)
            if not pm or pm.group(3).lower() != sat_l:
                continue
            try:
                ps_ist = datetime.strptime(f"{pm.group(1)} {pm.group(2)}", "%Y-%m-%d %H%M").replace(tzinfo=IST)
            except ValueError:
                continue
            gap = abs(t_ist - ps_ist)
            if gap <= timedelta(minutes=nl_paths.PASS_GAP_MINUTES) and gap < best_gap:
                best_gap = gap
                best_dir = pbase / name
        if best_dir is not None:
            return best_dir
    return pbase / nl_paths.pass_folder_name(pno, pstart, sat)


def _manifest_key(r: dict) -> tuple[str, str, str, str, str, str, str]:
    return (
        str(r.get("night", "")),
        str(r.get("sat", "")),
        str(r.get("key", "")),
        str(r.get("dnb", "")),
        str(r.get("geo", "")),
        str(r.get("cld", "")),
        str(r.get("nasa_id", "")),
    )


def update_manifest(rows: list, nights: list, manifest_path: Path) -> None:
    """Merge new/updated manifest rows per product/pass without wiping other satellites or partial products of the same night."""
    manifest_path = Path(manifest_path)
    merged: dict[tuple[str, str, str, str, str, str, str], dict] = {}
    if manifest_path.exists():
        try:
            with open(manifest_path, newline="") as f:
                for r in csv.DictReader(f):
                    merged[_manifest_key(r)] = r
        except Exception:  # noqa: BLE001
            merged = {}
    for r in rows:
        k = _manifest_key(r)
        cur = dict(merged.get(k, {}))
        for col, val in r.items():
            if val not in ("", None) or col not in cur:
                cur[col] = val
        merged[k] = cur
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = manifest_path.with_suffix(".tmp")
    with open(tmp, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=MANIFEST_COLS, extrasaction="ignore")
        w.writeheader()
        w.writerows(sorted(merged.values(), key=lambda r: (str(r.get("night", "")), str(r.get("t_utc", "")), str(r.get("sat", "")))))
    tmp.replace(manifest_path)


# ------------------------------------------------------------------ the real NASA sources (Primary: token CMR+NRT; Secondary: earthaccess)
class CmrGranule(dict):
    """Granule object normalized from CMR JSON or NRT directory listings, compatible with gname(), data_links(), and footprint()."""

    def __init__(self, name: str, url: str, spatial_extent: "dict | None" = None):
        super().__init__(
            umm={
                "DataGranule": {"Identifiers": [{"IdentifierType": "ProducerGranuleId", "Identifier": name}]},
                **({"SpatialExtent": spatial_extent} if spatial_extent else {}),
            }
        )
        self._url = url

    def data_links(self) -> list[str]:
        return [self._url]


def resolve_token(token: str = "", env: "dict[str, str] | None" = None) -> str:
    """Resolve NASA Earthdata Bearer token from explicit value or NASA_TOKEN / EARTHDATA_TOKEN env."""
    if token and token.strip():
        return token.strip()
    e = os.environ if env is None else env
    return (e.get("NASA_TOKEN") or e.get("EARTHDATA_TOKEN") or "").strip()


def normalize_pipeline(value: str = "") -> str:
    norm = (value or DEFAULT_PIPELINE).strip().lower()
    if norm not in PIPELINE_MODES:
        raise ValueError(f"unknown pipeline {value!r}; choose from {', '.join(PIPELINE_MODES)}")
    return norm


def _cmr_spatial_extent(entry: dict, fallback_bbox: "tuple[float, float, float, float] | None" = None) -> "dict | None":
    rects = []
    for box_str in entry.get("boxes") or []:
        parts = str(box_str).split()
        if len(parts) == 4:
            try:
                s, w, n, e = (float(x) for x in parts)
                rects.append({"WestBoundingCoordinate": w, "SouthBoundingCoordinate": s, "EastBoundingCoordinate": e, "NorthBoundingCoordinate": n})
            except ValueError:
                pass
    polys = []
    for poly_group in entry.get("polygons") or []:
        if not poly_group:
            continue
        ring_str = poly_group[0] if isinstance(poly_group, (list, tuple)) else poly_group
        vals = str(ring_str).split()
        if len(vals) >= 6 and len(vals) % 2 == 0:
            try:
                pts = [{"Latitude": float(vals[i]), "Longitude": float(vals[i + 1])} for i in range(0, len(vals), 2)]
                polys.append({"Boundary": {"Points": pts}})
            except ValueError:
                pass
    if polys or rects:
        return {"HorizontalSpatialDomain": {"Geometry": {**({"GPolygons": polys} if polys else {}), **({"BoundingRectangles": rects} if rects else {})}}}
    if fallback_bbox is not None:
        w, s, e, n = fallback_bbox
        return {"HorizontalSpatialDomain": {"Geometry": {"BoundingRectangles": [{"WestBoundingCoordinate": w, "SouthBoundingCoordinate": s, "EastBoundingCoordinate": e, "NorthBoundingCoordinate": n}]}}}
    return None


class PrimaryTokenSource:
    """Primary NASA CMR + NRT archive downloader using a Bearer token (`NASA_TOKEN`, adapted from night_dnb_downloader)."""

    def __init__(self, token: str = "", tries: int = 4, threads: int = 12, sleep: Callable[[float], None] = time.sleep, session_factory: "Callable[[], Any] | None" = None):
        self.token = resolve_token(token)
        self.tries = max(1, int(tries))
        self.threads = max(1, int(threads))
        self.sleep = sleep
        self._session_factory = session_factory

    def _session(self):
        if self._session_factory is not None:
            return self._session_factory()
        import requests

        return requests.Session()

    def login(self) -> None:
        tok = resolve_token(self.token)
        if not tok:
            raise PermissionError("NASA Earthdata token is required: set NASA_TOKEN (or EARTHDATA_TOKEN) in .env")
        self.token = tok

    def test_connection(self) -> tuple[bool, str]:
        """Lightweight Bearer token check against CMR without downloading files."""
        self.login()
        with self._session() as sess:
            resp = sess.get(
                CMR_SEARCH_URL,
                params={"short_name": "VJ102DNB", "page_size": 1, "provider": "LAADS"},
                headers={"Authorization": f"Bearer {self.token}", "Client-Id": "nighttime-swath-downloader"},
                timeout=30,
            )
            if resp.status_code in (401, 403):
                return False, f"NASA Earthdata rejected the token (HTTP {resp.status_code}); check NASA_TOKEN."
            resp.raise_for_status()
        return True, "NASA Earthdata token is valid (Primary CMR + NRT)."

    def search(self, short_name: str, t0: datetime, t1: datetime, bbox: "tuple[float, float, float, float]") -> list:
        tok = resolve_token(self.token)
        if not tok:
            raise PermissionError("NASA Earthdata token is required: set NASA_TOKEN in .env")
        self.token = tok
        w, s, e, n = bbox
        if e > 180:
            e -= 360.0
        norm_bbox = (w, s, e, n)
        fmt = "%Y-%m-%dT%H:%M:%SZ"
        headers = {"Authorization": f"Bearer {tok}", "Client-Id": "nighttime-swath-downloader"}
        granules: list[CmrGranule] = []
        seen: set[str] = set()

        with self._session() as sess:
            for provider in ("LAADS", None):
                page = 1
                while True:
                    params = {
                        "short_name": short_name,
                        "temporal": f"{t0.strftime(fmt)},{t1.strftime(fmt)}",
                        "bounding_box": f"{w},{s},{e},{n}",
                        "page_size": 2000,
                        "page_num": page,
                        "sort_key": "start_date",
                    }
                    if provider:
                        params["provider"] = provider
                    resp = None
                    for attempt in range(self.tries):
                        try:
                            resp = sess.get(CMR_SEARCH_URL, params=params, headers=headers, timeout=60)
                            if resp.status_code in (401, 403):
                                raise PermissionError(f"NASA Earthdata authentication failed ({resp.status_code}); check NASA_TOKEN")
                            resp.raise_for_status()
                            break
                        except PermissionError:
                            raise
                        except Exception:
                            if attempt == self.tries - 1:
                                resp = None
                                break
                            self.sleep(3 * (2 ** attempt))
                    if resp is None:
                        break
                    entries = (resp.json().get("feed") or {}).get("entry") or []
                    for entry in entries:
                        ext = _cmr_spatial_extent(entry, norm_bbox)
                        for link in entry.get("links") or []:
                            rel = str(link.get("rel") or "")
                            if not (rel.endswith("/data") or "data#" in rel):
                                continue
                            href = str(link.get("href") or "")
                            if not href:
                                continue
                            fname = href.split("/")[-1].split("?")[0]
                            if not fname.lower().endswith((".nc", ".h5")) or fname in seen:
                                continue
                            seen.add(fname)
                            granules.append(CmrGranule(fname, href, ext))
                    if len(entries) < 2000:
                        break
                    page += 1
                if granules:
                    return self._complete_from_archive(sess, short_name, t0, t1, norm_bbox, headers, granules)

            # CMR has not indexed this night yet: list the LAADS archive itself (standard file names, the same files CMR would give days later)
            granules = self._laads_archive(sess, short_name, t0, t1, norm_bbox, headers)
            if granules:
                return granules

            # Last resort: the LAADS NRT archive directory (matches night_dnb_downloader when CMR has not indexed latest swaths yet) (matches night_dnb_downloader when CMR has not indexed latest swaths yet)
            nrt_days: list[date] = []
            cur_d = t0.astimezone(UTC).date()
            end_d = t1.astimezone(UTC).date()
            while cur_d <= end_d:
                nrt_days.append(cur_d)
                cur_d += timedelta(days=1)
            for d_obj in nrt_days:
                yyyy, ddd = f"{d_obj:%Y}", f"{d_obj:%j}"
                coll = LAADS_COLLECTION.get(short_name, 5200)
                dir_url = f"{NRT_BASE_URL.rsplit('/5200/', 1)[0]}/{coll}/{short_name}_NRT/{yyyy}/{ddd}/"
                try:
                    nresp = sess.get(dir_url, headers=headers, timeout=30)
                    if nresp.status_code == 404:
                        continue
                    nresp.raise_for_status()
                except Exception:
                    continue
                for raw_link in re.findall(r'href="([^"]+\.(?:nc|h5))"', nresp.text):
                    fname = raw_link.split("/")[-1].split("?")[0]
                    if f".A{yyyy}{ddd}." not in fname or fname in seen:
                        continue
                    try:
                        gt = acq_time(fname)
                    except Exception:
                        continue
                    if not (t0 <= gt <= t1):
                        continue
                    seen.add(fname)
                    furl = raw_link if raw_link.startswith("http") else f"{dir_url}{fname}"
                    granules.append(CmrGranule(fname, furl, _cmr_spatial_extent({}, norm_bbox)))
        return granules

    def _footprints(self, sess: Any, short_name: str, t0: datetime, t1: datetime, bbox: "tuple[float, float, float, float]", headers: dict) -> "dict[str, Optional[dict]]":
        """{acquisition key: spatial extent} of the granules of `short_name` (its NRT twin in CMR) that touch the box in the window; {} when CMR knows none."""
        fmt = "%Y-%m-%dT%H:%M:%SZ"
        w, s, e, n = bbox
        out: "dict[str, Optional[dict]]" = {}
        page = 1
        while True:
            try:
                resp = sess.get(CMR_SEARCH_URL, params={"short_name": f"{short_name}_NRT", "temporal": f"{t0.strftime(fmt)},{t1.strftime(fmt)}", "bounding_box": f"{w},{s},{e},{n}",
                                                        "page_size": 2000, "page_num": page, "sort_key": "start_date"}, headers=headers, timeout=60)
                resp.raise_for_status()
                entries = (resp.json().get("feed") or {}).get("entry") or []
            except Exception:  # noqa: BLE001 - no footprints: the caller decides what to do
                return out
            for entry in entries:
                key = acq_key(str(entry.get("producer_granule_id") or entry.get("title") or ""))
                if key:
                    out[key] = _cmr_spatial_extent(entry, bbox)
            if len(entries) < 2000:
                return out
            page += 1

    def _complete_from_archive(self, sess: Any, short_name: str, t0: datetime, t1: datetime, bbox: "tuple[float, float, float, float]", headers: dict, granules: list) -> list:
        """CMR can know only PART of a night (it indexes in pieces and lags by days): the night 2026-11-25 got just the late half of its DNB files and, because the LAADS archive was asked only
        when CMR had NOTHING, the early half was never fetched. Always add the granules of the archive listing whose time slot CMR does not list. A failure here never loses the CMR list."""
        try:
            have = {acq_key(gname(g)) for g in granules}
            extra = [g for g in self._laads_archive(sess, short_name, t0, t1, bbox, headers) if acq_key(gname(g)) not in have]
        except PermissionError:
            raise
        except Exception:  # noqa: BLE001
            return granules
        return list(granules) + extra if extra else granules

    def _laads_archive(self, sess: Any, short_name: str, t0: datetime, t1: datetime, bbox: "tuple[float, float, float, float]", headers: dict) -> list:
        """The granules of `short_name` in the window, straight from the LAADS archive listing (see LAADS_ARCHIVE_API). Only those that touch the box when their footprint is known
        (see FOOTPRINT_TWIN); when no footprint is known at all, every granule of the window (better a few too many than a night missing)."""
        coll = LAADS_COLLECTION.get(short_name)
        if coll is None:
            return []
        found: "dict[str, str]" = {}
        day = t0.astimezone(UTC).date()
        last = t1.astimezone(UTC).date()
        while day <= last:
            url = f"{LAADS_ARCHIVE_API}/{coll}/{short_name}/{day:%Y}/{day.timetuple().tm_yday:03d}"
            for attempt in range(self.tries):
                try:
                    resp = sess.get(url, headers={**headers, "Accept": "application/json"}, timeout=90)
                    if resp.status_code == 404:                                   # that day is not archived (yet)
                        break
                    if resp.status_code in (401, 403):
                        raise PermissionError(f"NASA Earthdata authentication failed ({resp.status_code}) for the LAADS archive; check NASA_TOKEN")
                    resp.raise_for_status()
                    for item in resp.json().get("content", []):
                        name, link = str(item.get("name") or ""), str(item.get("downloadsLink") or "")
                        if name.lower().endswith((".nc", ".h5")) and link:
                            try:
                                if t0 <= acq_time(name) <= t1:
                                    found[name] = link
                            except Exception:  # noqa: BLE001 - a name without a time is not a granule of a night
                                pass
                    break
                except PermissionError:
                    raise
                except Exception:  # noqa: BLE001
                    if attempt == self.tries - 1:
                        break
                    self.sleep(3 * (2 ** attempt))
            day += timedelta(days=1)
        if not found:
            return []
        twin = FOOTPRINT_TWIN.get(short_name, short_name)
        known = self._footprints(sess, twin, t0, t1, bbox, headers)
        if known:
            found = {n: u for n, u in found.items() if (acq_key(n) or "") in known}
        return [CmrGranule(n, u, known.get(acq_key(n) or "") or _cmr_spatial_extent({}, bbox)) for n, u in sorted(found.items())]

    def _download_one(self, granule: Any, folder: Path) -> Path:
        links = granule.data_links() if hasattr(granule, "data_links") else []
        if not links:
            raise RuntimeError(f"Granule has no data URL: {gname(granule)}")
        file_url = str(links[0])
        fname = local_name(granule)
        dest = folder / fname
        tmp = folder / f".{fname}.{os.getpid()}.part"
        tok = resolve_token(self.token)
        headers = {"Authorization": f"Bearer {tok}"} if tok else {}

        last_exc: Optional[Exception] = None
        for attempt in range(self.tries):
            try:
                with self._session() as sess:
                    with sess.get(file_url, headers=headers, stream=True, timeout=120) as resp:
                        if resp.status_code in (401, 403):
                            raise PermissionError(f"NASA download rejected token ({resp.status_code}); check NASA_TOKEN")
                        resp.raise_for_status()
                        with open(tmp, "wb") as out_f:
                            for chunk in resp.iter_content(chunk_size=1024 * 1024):
                                if chunk:
                                    out_f.write(chunk)
                if not tmp.is_file() or tmp.stat().st_size <= 0:
                    raise RuntimeError(f"Downloaded empty file for {fname}")
                tmp.replace(dest)
                return dest
            except PermissionError:
                tmp.unlink(missing_ok=True)
                raise
            except Exception as exc:
                tmp.unlink(missing_ok=True)
                last_exc = exc
                if attempt < self.tries - 1:
                    self.sleep(4 * (2 ** attempt))
        raise RuntimeError(f"Failed downloading {fname}: {last_exc}") from last_exc

    def download(self, granules: list, folder: Path) -> None:
        if not granules:
            return
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        errs: list[Exception] = []
        with ThreadPoolExecutor(max_workers=min(self.threads, len(granules))) as ex:
            futs = [ex.submit(self._download_one, g, folder) for g in granules]
            for fut in as_completed(futs):
                try:
                    fut.result()
                except Exception as exc:
                    errs.append(exc)
        if errs:
            raise errs[0]


class EarthaccessSource:
    """NASA CMR search and LAADS download through `earthaccess`. Login is by Earthdata username + password from the environment (EARTHDATA_USERNAME / EARTHDATA_PASSWORD) or a ~/.netrc;
    every call is retried with back-off and a fresh login in between (the original's second safety net). The credentials are never logged or returned."""

    def __init__(self, tries: int = 4, sleep: Callable[[float], None] = time.sleep):
        self.tries = tries
        self.sleep = sleep

    def login(self) -> None:
        import earthaccess

        last: Optional[Exception] = None
        for strategy in ("environment", "netrc"):
            try:
                auth = earthaccess.login(strategy=strategy)
                if getattr(auth, "authenticated", False):
                    return
            except Exception as exc:  # noqa: BLE001
                last = exc
        raise PermissionError("NASA Earthdata login failed: set EARTHDATA_USERNAME and EARTHDATA_PASSWORD for the collector") from last

    def _retry(self, fn: Callable, *a: Any, **k: Any) -> Any:
        for i in range(self.tries):
            try:
                return fn(*a, **k)
            except Exception as exc:  # noqa: BLE001 - network, 401/403 after token expiry, CMR hiccups
                if i == self.tries - 1:
                    raise
                self.sleep(5 * 2 ** i)
                try:
                    self.login()
                except Exception:  # noqa: BLE001
                    pass

    def search(self, short_name: str, t0: datetime, t1: datetime, bbox: "tuple[float, float, float, float]") -> list:
        import earthaccess

        fmt = "%Y-%m-%dT%H:%M:%SZ"
        w, s, e, n = bbox
        if e > 180:
            e -= 360.0
        return self._retry(earthaccess.search_data, short_name=short_name, bounding_box=(w, s, e, n), temporal=(t0.strftime(fmt), t1.strftime(fmt)))

    def download(self, granules: list, folder: Path) -> None:
        import earthaccess

        self._retry(earthaccess.download, granules, str(folder), threads=12, show_progress=False)


# ------------------------------------------------------------------ what the Data Hub shows
def _scan_night_archive(base: Path, limit: int = 120) -> list[dict]:
    """Summarize `nights/<YYYY>/<date>/` products and `passes/pass_XX_...` NetCDF files newest-first."""
    nroot = base / "nights"
    if not nroot.is_dir():
        return []
    night_dirs = sorted(
        (d for y in nroot.iterdir() if y.is_dir() for d in y.iterdir() if d.is_dir() and nl_paths.DATE_RE.fullmatch(d.name)),
        key=lambda d: d.name,
        reverse=True,
    )[:limit]
    rows: list[dict] = []
    for ndir in night_dirs:
        day = ndir.name
        products: list[dict] = []
        total_bytes = 0
        for tif in sorted(ndir.glob("*_radiance.tif")):
            parsed = nl_paths.parse_tif_name(tif.name)
            sat = parsed[0].upper() if parsed else "UNKNOWN"
            try:
                sz = tif.stat().st_size
            except OSError:
                sz = 0
            total_bytes += sz
            qa_ok = nl_paths.qa_json_path(base, day, sat.lower()).is_file()
            products.append({"satellite": sat, "tif": tif.name, "qa_present": qa_ok, "bytes": sz})
        passes: list[dict] = []
        pdir = ndir / "passes"
        if pdir.is_dir():
            for pd_item in sorted(pdir.iterdir()):
                if not pd_item.is_dir():
                    continue
                pm = nl_paths.PASS_DIR_RE.match(pd_item.name)
                pno = int(pd_item.name.split("_")[1]) if pd_item.name.startswith("pass_") and len(pd_item.name.split("_")) > 1 and pd_item.name.split("_")[1].isdigit() else 0
                ist_date = pm.group(1) if pm else ""
                ist_hhmm = pm.group(2) if pm else ""
                sat = pm.group(3).upper() if pm else ""
                files: list[dict] = []
                pass_bytes = 0
                for nc_file in sorted(pd_item.glob("*.nc")):
                    um = nl_paths.UNIFIED_GRANULE_RE.match(nc_file.name)
                    kind = um.group(4).lower() if um else ("fire" if "14IMG" in nc_file.name else "cloud" if "CLDMSK" in nc_file.name else "geo" if "03DNB" in nc_file.name else "dnb")
                    try:
                        fsz = nc_file.stat().st_size
                    except OSError:
                        fsz = 0
                    pass_bytes += fsz
                    files.append({"kind": kind, "name": nc_file.name, "bytes": fsz})
                total_bytes += pass_bytes
                passes.append({
                    "folder": pd_item.name,
                    "pass_no": pno,
                    "satellite": sat,
                    "ist_date": ist_date,
                    "ist_time": f"{ist_hhmm[:2]}:{ist_hhmm[2:]} IST" if len(ist_hhmm) == 4 else "",
                    "files": files,
                    "total_bytes": pass_bytes,
                })
        rows.append({
            "night": day,
            "products": products,
            "passes": passes,
            "pass_count": len(passes),
            "file_count": sum(len(p["files"]) for p in passes),
            "total_bytes": total_bytes,
        })
    return rows


_TABLES_LOCK = threading.Lock()
_TABLES_CACHE: dict[tuple[str, int], tuple[float, dict]] = {}
TABLES_CACHE_TTL_S = 30.0


def invalidate_tables_cache() -> None:
    """Clear the cached Data Hub tables snapshot after a download or cleanup changes disk contents."""
    with _TABLES_LOCK:
        _TABLES_CACHE.clear()


def _count_nc_files(base: Path) -> tuple[int, int]:
    """Count `*.nc` files and total bytes under `base` with os.scandir (much faster over SMB than Path.rglob)."""
    n = total = 0
    stack = [str(base)]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    name = entry.name
                    if name.startswith("."):
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif name.endswith(".nc") and entry.is_file(follow_symlinks=False):
                            n += 1
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return n, total


def read_tables(data_dir: Optional[str], limit: int = 300) -> dict:
    """The two csv files of a data folder for the screen: the candidates log (what was found, scored, selected or rejected) and the manifest (what is on disk), newest last, plus file counts and per-night passes.
    Reads only; a missing folder or file is an empty table, never an error."""
    out: dict = {"configured": bool(data_dir), "candidates": [], "manifest": [], "nights": [], "counts": {"granules_on_disk": 0, "bytes_on_disk": 0}}
    if not data_dir:
        return out
    base = Path(data_dir)
    if not base.exists():
        return out
    cache_key = (str(base), int(limit))
    now = time.monotonic()
    with _TABLES_LOCK:
        cached = _TABLES_CACHE.get(cache_key)
        if cached is not None and (now - cached[0]) < TABLES_CACHE_TTL_S:
            return cached[1]
    for log_file, mode in (
        (nl_paths.candidates_log_path(base), "unified"),
        (base / "raw" / "candidates_log.csv", "all_data"),
        (base / "preprocessed" / "candidates_log.csv", "download"),
    ):
        if log_file.is_file():
            try:
                with open(log_file, newline="") as fh:
                    out["candidates"] += [{**r, "mode": mode} for r in csv.DictReader(fh)]
            except OSError:
                pass
    for man_file, mode in (
        (nl_paths.manifest_path(base), "unified"),
        (base / "raw" / "manifest.csv", "all_data"),
        (base / "preprocessed" / "manifest.csv", "download"),
    ):
        if man_file.is_file():
            try:
                with open(man_file, newline="") as fh:
                    out["manifest"] += [{**r, "mode": mode} for r in csv.DictReader(fh)]
            except OSError:
                pass
    out["candidates"], out["manifest"] = out["candidates"][-limit:], out["manifest"][-limit:]
    nights = _scan_night_archive(base)
    out["nights"] = nights
    if nights and (base / "nights").is_dir() and len(nights) < 120 and not (base / "raw").is_dir() and not (base / "preprocessed").is_dir():
        n = sum(r["file_count"] for r in nights)
        total = sum(p["total_bytes"] for r in nights for p in r["passes"])
    else:
        n, total = _count_nc_files(base)
    out["counts"] = {"granules_on_disk": n, "bytes_on_disk": total}
    with _TABLES_LOCK:
        _TABLES_CACHE[cache_key] = (time.monotonic(), out)
    return out


def make_source(pipeline: str = DEFAULT_PIPELINE, env: "dict[str, str] | None" = None) -> Source:
    """Build the download Source: 'primary' (Bearer token CMR+NRT, default), 'secondary' (earthaccess login), or 'auto'."""
    mode = normalize_pipeline(pipeline)
    if mode == "secondary":
        return EarthaccessSource()
    tok = resolve_token(env=env)
    if mode == "auto" and not tok:
        return EarthaccessSource()
    return PrimaryTokenSource(tok)


def credentials_status(env: "dict[str, str]") -> dict:
    """Whether NASA credentials/token and configured pipeline mode are present (never their secret values)."""
    return {
        "pipeline": normalize_pipeline(env.get("INGEST_NIGHTLIGHT_PIPELINE") or DEFAULT_PIPELINE) if (env.get("INGEST_NIGHTLIGHT_PIPELINE") or "").strip().lower() in PIPELINE_MODES else DEFAULT_PIPELINE,
        "token_set": bool(resolve_token(env=env)),
        "username_set": bool((env.get("EARTHDATA_USERNAME") or "").strip()),
        "password_set": bool((env.get("EARTHDATA_PASSWORD") or "").strip()),
    }
