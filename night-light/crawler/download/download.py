"""Stage 1 - search, rank and download VIIRS DNB granules for the IST night.

Flow per night and satellite
  1. Search DNB / geolocation / cloud-mask metadata for the IST night window (UTC-converted).
  2. Rank on metadata only: AOI overlap, moon index (astronomical), sun altitude,
     estimated cross-track view angle.
  3. Download the small cloud-mask files of the best candidates and measure the clear
     fraction inside the AOI.
  4. Final score = AOI overlap x clear fraction x moon penalty x view-angle penalty.
     Keep every granule that adds useful clear coverage (not just one per day).
  5. Download only the selected DNB + geolocation + cloud-mask files, plus every
     VIIRS 375 m active-fire granule of the night (small files).

Authentication: Earthdata username + password only (env vars or ~/.netrc).
earthaccess requests and renews the bearer token itself; every call is wrapped in
retry-with-re-login as a second safety net.

Usage:
    python download.py --start 2026-10-25 --end 2026-10-30
    python download.py --latest
    python download.py --start 2026-10-25 --end 2026-10-25 --dry-run
"""
import argparse
import csv
import math
import os
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import shapely
from shapely.geometry import box, shape
from shapely.ops import unary_union

import config as C
import ncio

USER_POLYGON = None

def set_user_polygon(polygon_data):
    """Set custom AOI polygon from JSON string, file path, or coordinates list."""
    global USER_POLYGON
    if not polygon_data:
        USER_POLYGON = None
        return
    import json
    try:
        if isinstance(polygon_data, str):
            polygon_data = polygon_data.strip()
            if polygon_data.startswith("{") or polygon_data.startswith("["):
                data = json.loads(polygon_data)
            elif Path(polygon_data).is_file():
                with open(polygon_data, "r") as f:
                    data = json.load(f)
            else:
                return
        else:
            data = polygon_data

        poly = None
        if isinstance(data, dict):
            from shapely.geometry import shape
            from shapely.ops import unary_union
            if data.get("type") == "FeatureCollection":
                geoms = []
                for f in data.get("features", []):
                    if f.get("geometry"):
                        g = shape(f["geometry"])
                        if not g.is_valid:
                            g = shapely.make_valid(g)
                        geoms.append(g)
                poly = unary_union(geoms) if geoms else None
            elif data.get("type") == "GeometryCollection":
                geoms = []
                for g in data.get("geometries", []):
                    if g:
                        s = shape(g)
                        if not s.is_valid:
                            s = shapely.make_valid(s)
                        geoms.append(s)
                poly = unary_union(geoms) if geoms else None
            else:
                poly = shape(data.get("geometry", data))
        elif isinstance(data, list) and len(data) >= 3:
            coords = []
            for pt in data:
                if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                    val1, val2 = float(pt[0]), float(pt[1])
                    if abs(val1) <= 90.0 and abs(val2) <= 180.0:
                        lat, lon = val1, val2
                    else:
                        lon, lat = val1, val2
                    coords.append((lon, lat))
            from shapely.geometry import Polygon
            poly = Polygon(coords)

        if poly is not None and not poly.is_empty:
            if not poly.is_valid:
                poly = shapely.make_valid(poly)
            USER_POLYGON = poly
            minx, miny, maxx, maxy = poly.bounds
            C.configure(aoi=(minx, miny, maxx, maxy))
            print(f"[download] Custom AOI polygon active with {len(coords) if 'coords' in locals() else 'N'} vertices. BBOX: W={minx:.4f}, S={miny:.4f}, E={maxx:.4f}, N={maxy:.4f}")
    except Exception as e:
        print(f"[warning] Failed to parse custom polygon: {e}")

def get_aoi_polygon(aoi=None):
    global USER_POLYGON
    if USER_POLYGON is not None:
        return USER_POLYGON
    W, S, E, N = aoi if aoi is not None else C.AOI
    if W <= E:
        return box(W, S, E, N)
    else:
        return unary_union([box(W, S, 180.0, N), box(-180.0, S, E, N)])

SATS = {
    "NOAA20": dict(dnb="VJ102DNB", geo="VJ103DNB", cld="CLDMSK_L2_VIIRS_NOAA20", fire="VJ114IMG"),
    "NOAA21": dict(dnb="VJ202DNB", geo="VJ203DNB", cld="CLDMSK_L2_VIIRS_NOAA21", fire="VJ214IMG"),
}

ALL_PRODUCTS = {
    "NOAA20": {
        "dnb": [("dnb", "VJ102DNB"), ("geo", "VJ103DNB")],
        "cld": [("cloud", "CLDMSK_L2_VIIRS_NOAA20")],
        "img": [("fire", "VJ114IMG"), ("img", "VJ102IMG"), ("img_geo", "VJ103IMG")],
        "mod": [("mod", "VJ102MOD"), ("mod_geo", "VJ103MOD")],
    },
    "NOAA21": {
        "dnb": [("dnb", "VJ202DNB"), ("geo", "VJ203DNB")],
        "cld": [("cloud", "CLDMSK_L2_VIIRS_NOAA21")],
        "img": [("fire", "VJ214IMG"), ("img", "VJ202IMG"), ("img_geo", "VJ203IMG")],
        "mod": [("mod", "VJ202MOD"), ("mod_geo", "VJ203MOD")],
    },
}

# NASA Black Marble composites (NOAA-20 only): not nightly granules, so they are
# searched by calendar date range (not the IST night window).
COMPOSITE_PRODUCTS = {
    "bm_monthly": ("VJ146A3", "Black Marble monthly"),
    "bm_yearly": ("VJ146A4", "Black Marble yearly"),
}


# --------------------------------------------------------------------- auth

# --- load .env (EARTHDATA_TOKEN / credentials) into the environment; real env vars win ---------------------------
def _load_dotenv(*paths):
    for _p in paths:
        try:
            for _l in Path(_p).read_text().splitlines():
                _l = _l.strip()
                if _l and not _l.startswith("#") and "=" in _l:
                    _k, _v = _l.split("=", 1)
                    os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))
        except OSError:
            pass
_load_dotenv(Path(__file__).parent / ".env", Path(__file__).parent.parent / ".env")

def login():
    """Login: EARTHDATA_TOKEN (LAADS/Earthdata API token) -> username/password env vars -> ~/.netrc -> prompt."""
    import earthaccess
    for strategy in ("environment", "netrc"):
        try:
            auth = earthaccess.login(strategy=strategy)
            if getattr(auth, "authenticated", False):
                return auth
        except Exception:
            pass
    return earthaccess.login(strategy="interactive", persist=True)


def retry(fn, *a, tries=4, **k):
    """Retry with exponential back-off; re-logs-in between attempts (renews session/token)."""
    for i in range(tries):
        try:
            return fn(*a, **k)
        except Exception as e:  # network, 401/403 after token expiry, CMR hiccups
            # A 404 means the product/day is not published (yet); retrying cannot fix it.
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status == 404 or i == tries - 1:
                raise
            wait = 5 * 2 ** i
            print(f"  [retry {i + 1}/{tries - 1}] {type(e).__name__}: {str(e)[:120]} -> re-login, wait {wait}s")
            time.sleep(wait)
            try:
                login()
            except Exception:
                pass


# --------------------------------------------------------------- time helpers
def gname(g):
    """Extract standard granule filename (e.g. VJ102DNB.A2026300.1930.002.nc)."""
    try:
        for ident in g.get("umm", {}).get("DataGranule", {}).get("Identifiers", []):
            if ident.get("IdentifierType") == "ProducerGranuleId":
                return ident["Identifier"]
    except Exception:
        pass
    try:
        links = g.data_links()
        if links:
            return Path(links[0]).name
    except Exception:
        pass
    gur = g.get("umm", {}).get("GranuleUR", "")
    if ".A" in gur:
        return gur
    return g.get("meta", {}).get("native-id", "")


def acq_key(name):
    if not name:
        return None
    m = re.search(r"\.(A\d{7})\.(\d{4})\.", name)
    if not m:
        m = re.search(r"(A\d{7})[._](\d{4})", name)
    return f"{m.group(1)}.{m.group(2)}" if m else None


def acq_time(name):
    if not name:
        raise ValueError("Cannot parse acquisition time from empty granule name")
    m = re.search(r"\.A(\d{4})(\d{3})\.(\d{2})(\d{2})\.", name)
    if not m:
        m = re.search(r"A(\d{4})(\d{3})[._](\d{2})(\d{2})", name)
    if not m:
        raise ValueError(f"Could not parse acquisition time from granule name: {name}")
    y, doy, hh, mm = (int(x) for x in m.groups())
    return datetime(y, 1, 1, tzinfo=C.UTC) + timedelta(days=doy - 1, hours=hh, minutes=mm)


def in_ist_night(t_utc):
    t = t_utc.astimezone(C.IST).time()
    return t >= C.NIGHT_START_IST or t < C.NIGHT_END_IST


def night_id_of(t_utc):
    """Night ID = IST calendar date of the evening on which the night starts."""
    return (t_utc.astimezone(C.IST) - timedelta(hours=12)).date()


def night_window_utc(nid):
    s = datetime.combine(nid, C.NIGHT_START_IST, tzinfo=C.IST)
    e = datetime.combine(nid + timedelta(days=1), C.NIGHT_END_IST, tzinfo=C.IST)
    return s.astimezone(C.UTC), e.astimezone(C.UTC)


# ----------------------------------------------------------------- geometry
def footprint(g):
    geom = g["umm"]["SpatialExtent"]["HorizontalSpatialDomain"]["Geometry"]
    poly = None
    if "GPolygons" in geom:
        pts = geom["GPolygons"][0]["Boundary"]["Points"]
        coords = [(p["Longitude"], p["Latitude"]) for p in pts]
        if coords and coords[0] != coords[-1]:
            coords.append(coords[0])
        try:
            poly = shape({"type": "Polygon", "coordinates": [coords]})
        except Exception:
            poly = None
    elif "BoundingRectangles" in geom:
        r = geom["BoundingRectangles"][0]
        poly = box(r["WestBoundingCoordinate"], r["SouthBoundingCoordinate"],
                   r["EastBoundingCoordinate"], r["NorthBoundingCoordinate"])
    if poly is not None and not poly.is_valid:
        try:
            poly = shapely.make_valid(poly)
        except Exception:
            try:
                poly = poly.buffer(0)
            except Exception:
                pass
    return poly


def cross_track_km(poly, pt):
    """Distance of `pt` from the granule centre line, across the swath (km)."""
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


def vza_from_offset(d_km, R=6371.0, h=824.0):
    """Ground view-zenith angle for a point d_km from the nadir track (VIIRS altitude ~824 km)."""
    lam = d_km / R
    eta = math.atan2(math.sin(lam), (R + h) / R - math.cos(lam))
    return math.degrees(eta + lam)


def astro(pt, t_utc):
    """(sun altitude deg, moon altitude deg, moon illuminated fraction) at pt/time."""
    import ephem
    ob = ephem.Observer()
    ob.lon, ob.lat, ob.elevation, ob.pressure = str(pt.x), str(pt.y), 0, 0
    ob.date = t_utc.strftime("%Y/%m/%d %H:%M:%S")
    sun, moon = ephem.Sun(), ephem.Moon()
    sun.compute(ob)
    moon.compute(ob)
    return math.degrees(sun.alt), math.degrees(moon.alt), moon.phase / 100.0


def moon_index(illum, moon_alt_deg):
    """Heuristic lunar-contamination proxy = illuminated fraction x sin(moon altitude), 0 if below horizon."""
    return illum * max(math.sin(math.radians(moon_alt_deg)), 0.0)


# --------------------------------------------------------------- candidates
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
    g_dnb: object = field(repr=False)
    g_geo: object = field(repr=False)
    g_cld: object = field(repr=False)
    clear: float = float("nan")
    score: float = 0.0
    status: str = "candidate"

    def prelim(self):
        return self.overlap * (1 - 0.7 * self.moon) * (0.6 + 0.4 * math.cos(math.radians(self.vza_est)))


def search(short, t0, t1):
    import earthaccess
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    return retry(earthaccess.search_data, short_name=short, bounding_box=C.AOI,
                 temporal=(t0.strftime(fmt), t1.strftime(fmt)))


def local_name(g):
    return Path(g.data_links()[0]).name


def fetch(granules, folder):
    import earthaccess
    folder.mkdir(parents=True, exist_ok=True)
    todo = [g for g in granules if not (folder / local_name(g)).exists()]
    if todo:
        retry(earthaccess.download, todo, str(folder))
    return {gname(g): folder / local_name(g) for g in granules if (folder / local_name(g)).exists()}


def clear_fraction(path):
    """Clear-sky fraction inside the AOI from a CLDMSK granule (3 = confident clear, 2 = probably clear)."""
    from netCDF4 import Dataset
    with Dataset(path) as ds:
        m, _ = ncio.read(ds, "geophysical_data/Integer_Cloud_Mask", "geophysical_data_hires/Integer_Cloud_Mask")
        la, _ = ncio.read(ds, "geolocation_data/latitude")
        lo, _ = ncio.read(ds, "geolocation_data/longitude")
    if m is None or la is None or m.shape != la.shape:
        return float("nan")
    s = 4
    m, la, lo = m[::s, ::s], la[::s, ::s], lo[::s, ::s]
    W, S, E, N = C.AOI
    if W <= E:
        ins = np.isfinite(la) & np.isfinite(lo) & (lo >= W) & (lo <= E) & (la >= S) & (la <= N) & np.isfinite(m)
    else:
        ins = np.isfinite(la) & np.isfinite(lo) & ((lo >= W) | (lo <= E)) & (la >= S) & (la <= N) & np.isfinite(m)
    if not ins.any():
        return 0.0
    v = m[ins]
    return float(np.mean(v == 3) + 0.5 * np.mean(v == 2))


# --------------------------------------------------------------------- main
def run(nights, dry_run=False, with_fire=True):
    t_start = time.time()
    login()
    aoi_poly = get_aoi_polygon()
    t0, t1 = night_window_utc(nights[0])[0], night_window_utc(nights[-1])[1]
    nset = set(nights)
    log_rows, manifest_rows = [], []
    target_base = getattr(C, "PREPROCESSED_DIR", C.DATA_DIR / "preprocessed")

    for sat, P in SATS.items():
        print(f"[{sat}] searching {t0:%Y-%m-%d %H:%M} -> {t1:%Y-%m-%d %H:%M} UTC")
        dnb, geo, cld = search(P["dnb"], t0, t1), search(P["geo"], t0, t1), search(P["cld"], t0, t1)
        geo_by = {acq_key(gname(g)): g for g in geo}
        cld_by = {acq_key(gname(g)): g for g in cld}
        by_night = {}
        for g in dnb:
            name = gname(g)
            t = acq_time(name)
            if not in_ist_night(t) or night_id_of(t) not in nset:
                continue
            k = acq_key(name)
            poly = footprint(g)
            if poly is None or k not in geo_by or k not in cld_by:
                log_rows.append([sat, night_id_of(t), k, "", "", "", "", "", "", "no footprint / missing geo or cloud pair"])
                continue
            try:
                if not poly.intersects(aoi_poly):
                    continue
                inter = poly.intersection(aoi_poly)
            except Exception:
                try:
                    poly = shapely.make_valid(poly)
                    if not poly.intersects(aoi_poly):
                        continue
                    inter = poly.intersection(aoi_poly)
                except Exception:
                    continue
            if inter.is_empty:
                continue
            ov = inter.area / aoi_poly.area
            # Ephemeris from CMR granule UTC timestamp and AOI centroid (per spec)
            aoi_centroid = aoi_poly.centroid
            sun_alt, moon_alt, illum = astro(aoi_centroid, t + timedelta(minutes=3))
            pt = inter.centroid
            c = Cand(sat, k, t, night_id_of(t), ov, moon_index(illum, moon_alt), sun_alt,
                     vza_from_offset(cross_track_km(poly, pt)), g, geo_by[k], cld_by[k])
            if ov < C.MIN_OVERLAP:
                c.status = "reject: small AOI overlap"
            elif c.sun_alt > C.SUN_ALT_MAX:
                c.status = "reject: not astronomical night"
            elif c.moon > C.MOON_HARD:
                c.status = "reject: bright moon"
            by_night.setdefault(c.night, []).append(c)

        for nid, cands in sorted(by_night.items()):
            ok = sorted([c for c in cands if c.status == "candidate"], key=lambda c: -c.prelim())
            probe = ok[:C.CLOUD_PROBE_MAX]
            for c in ok[C.CLOUD_PROBE_MAX:]:
                c.status = "skip: not probed"
            if probe and not dry_run:
                folder = target_base / "cloud" / sat / str(nid)
                paths = fetch([c.g_cld for c in probe], folder)
                for c in probe:
                    p = paths.get(gname(c.g_cld))
                    c.clear = clear_fraction(p) if p else float("nan")
            for c in probe:
                if dry_run:
                    c.clear = 1.0
                if not np.isfinite(c.clear):
                    c.status = "reject: cloud mask unreadable"
                    continue
                c.score = c.overlap * c.clear * (1 - 0.7 * c.moon) * (0.6 + 0.4 * math.cos(math.radians(c.vza_est)))
                if c.clear < C.MIN_CLEAR:
                    c.status = "reject: cloudy"
            keep = sorted([c for c in probe if c.status == "candidate"], key=lambda c: -c.score)[:C.MAX_GRANULES_PER_NIGHT]
            for c in keep:
                c.status = "SELECTED"
            for c in probe:
                if c.status == "candidate":
                    c.status = "skip: over per-night cap"
            print(f"  {sat} night {nid}: {len(cands)} granules in window, {len(keep)} selected")

            if keep and not dry_run:
                dpaths = fetch([c.g_dnb for c in keep], target_base / "dnb" / sat / str(nid))
                gpaths = fetch([c.g_geo for c in keep], target_base / "geo" / sat / str(nid))
                cpaths = fetch([c.g_cld for c in keep], target_base / "cloud" / sat / str(nid))
                for c in keep:
                    d, g_, cl = (dpaths.get(gname(c.g_dnb)), gpaths.get(gname(c.g_geo)), cpaths.get(gname(c.g_cld)))
                    if not (d and g_ and cl):
                        c.status = "download failed"
                        continue
                    manifest_rows.append(dict(night=str(nid), sat=sat, key=c.key, t_utc=c.t_utc.isoformat(),
                                              dnb=str(d), geo=str(g_), cld=str(cl), overlap=round(c.overlap, 4),
                                              clear=round(c.clear, 3), moon=round(c.moon, 3),
                                              vza_est=round(c.vza_est, 1), score=round(c.score, 4)))
                # remove cloud probes we did not select
                kept = {local_name(c.g_cld) for c in keep}
                for f in (target_base / "cloud" / sat / str(nid)).glob("*.nc"):
                    if f.name not in kept:
                        f.unlink()
            for c in cands:
                log_rows.append([sat, c.night, c.key, round(c.overlap, 4), round(c.moon, 3), round(c.sun_alt, 1),
                                 round(c.vza_est, 1), round(c.clear, 3) if np.isfinite(c.clear) else "",
                                 round(c.score, 4), c.status])

        if with_fire and not dry_run:
            fire = search(P["fire"], t0, t1)
            by_night = {}
            for g in fire:
                t = acq_time(gname(g))
                if in_ist_night(t) and night_id_of(t) in nset:
                    by_night.setdefault(night_id_of(t), []).append(g)
            for nid, gl in by_night.items():
                fetch(gl, target_base / "fire" / sat / str(nid))
                print(f"  {sat} night {nid}: {len(gl)} fire granules")

    target_base.mkdir(parents=True, exist_ok=True)
    with open(target_base / "candidates_log.csv", "a", newline="") as f:
        w = csv.writer(f)
        if f.tell() == 0:
            w.writerow(["sat", "night", "key", "aoi_overlap", "moon_index", "sun_alt", "vza_est",
                        "clear_frac", "score", "status"])
        w.writerows(log_rows)
    update_manifest(manifest_rows, nights, manifest_path=target_base / "manifest.csv")
    elapsed = time.time() - t_start
    print(f"[download] completed in {elapsed:.1f}s")


def update_manifest(rows, nights, manifest_path=None):
    if manifest_path is None:
        manifest_path = C.MANIFEST
    manifest_path = Path(manifest_path)
    cols = ["night", "sat", "key", "t_utc", "dnb", "geo", "cld", "overlap", "clear", "moon", "vza_est", "score"]
    old = []
    if manifest_path.exists():
        try:
            with open(manifest_path, newline="") as f:
                old = [r for r in csv.DictReader(f) if r.get("night") not in {str(n) for n in nights}]
        except Exception:
            pass
    manifest_path.parent.mkdir(parents=True, exist_ok=True)

    written = False
    for attempt in range(3):
        try:
            with open(manifest_path, "w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
                w.writeheader()
                w.writerows(old + rows)
            written = True
            print(f"manifest: {len(rows)} new granule sets -> {manifest_path}")
            break
        except OSError as e:
            time.sleep(1)

    if not written:
        fallback = manifest_path.with_name(f"manifest_{int(time.time())}.csv")
        try:
            with open(fallback, "w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
                w.writeheader()
                w.writerows(old + rows)
            print(f"[warning] {manifest_path} was locked/busy; saved {len(rows)} granule sets to fallback -> {fallback}")
        except Exception as e2:
            print(f"[warning] Could not write manifest: {e2}")


def run_composites(nights, products, dry_run=False):
    """Download Black Marble monthly (VJ146A3) / yearly (VJ146A4) tiles for the AOI.
    Any composite whose period overlaps [first night, last night] is matched."""
    found = downloaded = 0
    t0 = datetime.combine(min(nights), datetime.min.time(), tzinfo=C.UTC)
    t1 = datetime.combine(max(nights), datetime.max.time().replace(microsecond=0), tzinfo=C.UTC)
    for key in products:
        if key not in COMPOSITE_PRODUCTS:
            continue
        short, label = COMPOSITE_PRODUCTS[key]
        print(f"[NOAA20] [{key.upper()}] Querying NASA CMR for {label} '{short}' {t0:%Y-%m-%d} -> {t1:%Y-%m-%d}...")
        try:
            granules = search(short, t0, t1)
        except Exception as e:
            print(f"  [error] Query failed for {short}: {e}")
            continue
        print(f"  [{short}] {len(granules)} tiles intersect the AOI")
        found += len(granules)
        if dry_run:
            print(f"[download-progress] status=preview total={found} completed=0 pending={found} errors=0 current={short}")
            continue
        if granules:
            print(f"[download-progress] status=downloading total={found} completed={downloaded} pending={found - downloaded} errors=0 current={short}")
            got = fetch(granules, C.RAW_DIR / "blackmarble" / short)
            downloaded += len(got)
            print(f"[download-progress] status=downloading total={found} completed={downloaded} pending={found - downloaded} errors={len(granules) - len(got)} current={short}")
    return found, downloaded


# --- LAADS archive fallback -----------------------------------------------------------------------------------------
# CMR sometimes indexes a product hours/days AFTER LAADS has archived it (seen for CLDMSK cloud masks and for the tail of the
# DNB granules). So after the normal CMR pass the LAADS archive listing is queried directly:
#   1. which granules of the night touch the AOI: bounding box read from each DNB file's header with small HTTP range
#      requests (no full download), united with the keys CMR already chose;
#   2. every product of those granules that is not on disk yet is downloaded (atomic .part -> rename, size-checked).
LAADS_COLLECTION = {"CLDMSK_L2_VIIRS_NOAA20": 5200, "CLDMSK_L2_VIIRS_NOAA21": 5110}
LAADS_COLLECTION.update({f"VJ{n}{p}": 5201 for n in ("102", "103", "202", "203") for p in ("DNB", "IMG", "MOD")})
LAADS_API = "https://ladsweb.modaps.eosdis.nasa.gov/api/v2/content/details/allData"


def _laads_token():
    return os.environ.get("EARTHDATA_TOKEN") or os.environ.get("LAADS_TOKEN") or ""


def laads_list(short, day):
    """[(name, size, download_url)] of one product for one UTC day, straight from the LAADS archive."""
    import requests
    coll = LAADS_COLLECTION[short]
    r = requests.get(f"{LAADS_API}/{coll}/{short}/{day:%Y}/{day.timetuple().tm_yday:03d}", timeout=90,
                     headers={"Authorization": f"Bearer {_laads_token()}", "Accept": "application/json", "User-Agent": "nightlight-pipeline"})
    r.raise_for_status()
    return [(x["name"], x.get("size"), x["downloadsLink"]) for x in r.json().get("content", [])
            if x.get("name", "").endswith(".nc") and x.get("downloadsLink")]


def laads_get(url, size, dest):
    """Download one archive file atomically (.part -> rename) and check its size when the listing gave one."""
    import requests
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    try:
        with requests.get(url, stream=True, timeout=180,
                          headers={"Authorization": f"Bearer {_laads_token()}", "User-Agent": "nightlight-pipeline"}) as r:
            r.raise_for_status()
            with open(part, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
        got = part.stat().st_size
        if got == 0:
            raise IOError(f"empty download for {dest.name}")
        if isinstance(size, int) and got != size:
            raise IOError(f"size mismatch for {dest.name}: got {got}, expected {size}")
        part.replace(dest)
    finally:
        part.unlink(missing_ok=True)


def laads_footprint(url, size):
    """Swath polygon of a granule from its HDF5 header (GRing corner points, same polygon CMR publishes); None if unreadable."""
    import io
    import h5py
    import requests

    class RangeFile(io.RawIOBase):
        def __init__(self):
            self.pos = 0
            self.s = requests.Session()
            self.s.headers.update({"Authorization": f"Bearer {_laads_token()}", "User-Agent": "nightlight-pipeline"})
        blk_start, blk = -1, b""                   # 1 MiB read-ahead cache: HDF5 asks for many small pieces

        def readable(self): return True
        def seekable(self): return True
        def tell(self): return self.pos
        def seek(self, off, whence=0):
            self.pos = off if whence == 0 else self.pos + off if whence == 1 else int(size) + off
            return self.pos
        def readinto(self, b):
            n = min(len(b), int(size) - self.pos)
            if n <= 0:
                return 0
            if not (self.blk_start >= 0 and self.blk_start <= self.pos and self.pos + n <= self.blk_start + len(self.blk)):
                end = min(int(size), self.pos + max(n, 1 << 20)) - 1
                r = self.s.get(url, headers={"Range": f"bytes={self.pos}-{end}"}, timeout=60)
                r.raise_for_status()
                self.blk_start, self.blk = self.pos, r.content
            off = self.pos - self.blk_start
            chunk = self.blk[off:off + n]
            b[:len(chunk)] = chunk
            self.pos += len(chunk)
            return len(chunk)

    try:
        with h5py.File(RangeFile(), "r") as h:
            lat = np.asarray(h.attrs["GRingPointLatitude"]).ravel().tolist()
            lon = np.asarray(h.attrs["GRingPointLongitude"]).ravel().tolist()
        coords = list(zip(lon, lat))
        if coords and coords[0] != coords[-1]:
            coords.append(coords[0])
        poly = shape({"type": "Polygon", "coordinates": [coords]})
        if not poly.is_valid:
            try:
                poly = shapely.make_valid(poly)
            except Exception:
                poly = poly.buffer(0)
        return poly
    except Exception:
        return None


def _poly_hits_aoi(poly, aoi_poly):
    """Exactly the test the CMR path applies: footprint intersects the AOI polygon."""
    try:
        return (not poly.intersection(aoi_poly).is_empty) if poly.intersects(aoi_poly) else False
    except Exception:
        try:
            poly = shapely.make_valid(poly)
            return poly.intersects(aoi_poly) and not poly.intersection(aoi_poly).is_empty
        except Exception:
            return False


def laads_night_keys(sat, nid, aoi_poly):
    """Acquisition keys (A2026330.1400) of the night's DNB granules whose swath polygon intersects the AOI polygon."""
    from concurrent.futures import ThreadPoolExecutor
    short = ALL_PRODUCTS[sat]["dnb"][0][1]
    t0, t1 = night_window_utc(nid)
    cand = {}
    for day in sorted({t0.date(), t1.date()}):
        for name, size, url in retry(laads_list, short, day):
            try:
                t = acq_time(name)
            except Exception:
                continue
            if in_ist_night(t) and night_id_of(t) == nid:
                cand[acq_key(name)] = (url, size)
    keys = set()
    with ThreadPoolExecutor(max_workers=8) as ex:
        res = list(ex.map(lambda kv: (kv[0], laads_footprint(*kv[1])), sorted(cand.items())))
    unreadable = sum(1 for _, b in res if b is None)
    for k, poly in res:
        if poly is not None and _poly_hits_aoi(poly, aoi_poly):
            keys.add(k)
    print(f"  [LAADS] [{sat}] Night {nid}: {len(cand)} DNB granules on LAADS, {len(keys)} touch the AOI"
          + (f" ({unreadable} headers unreadable)" if unreadable else ""))
    return keys


def laads_backfill(satellites, products, nights, sel_keys, aoi_poly, manifest_rows, log_rows, counters):
    """Fetch every granule of the given nights that touches the AOI straight from the LAADS archive (token auth).
    Returns the set of nights for which LAADS gave usable results (so the caller can fall back to CMR for the others)."""
    ok_nights = set()
    if not _laads_token():
        print("[LAADS] no EARTHDATA_TOKEN/LAADS_TOKEN set - LAADS source unavailable")
        return ok_nights
    for sat in satellites:
        for nid in nights:
            try:
                keys = set(sel_keys.get((sat, str(nid)), set())) | laads_night_keys(sat, nid, aoi_poly)
            except Exception as e:
                print(f"  [LAADS] [{sat}] Night {nid}: could not list the archive ({type(e).__name__}: {str(e)[:100]})")
                continue
            if not keys:
                continue
            ok_nights.add(nid)
            t0, t1 = night_window_utc(nid)
            for prod_key in products:
                for folder_sub, short in ALL_PRODUCTS.get(sat, {}).get(prod_key, []):
                    if short not in LAADS_COLLECTION:
                        continue
                    listing = {}
                    try:
                        for day in sorted({t0.date(), t1.date()}):
                            for name, size, url in retry(laads_list, short, day):
                                listing[name] = (size, url)
                    except Exception as e:
                        print(f"  [LAADS] listing failed for {short}: {type(e).__name__}: {str(e)[:100]}")
                        continue
                    target = C.RAW_DIR / folder_sub / sat / str(nid)
                    wanted, missing = [], []
                    for name, (size, url) in sorted(listing.items()):
                        k = acq_key(name)
                        try:
                            t = acq_time(name)
                        except Exception:
                            continue
                        if k not in keys or not in_ist_night(t) or night_id_of(t) != nid:
                            continue
                        have = target / name if (target / name).exists() else next(iter(target.glob(f"*.{k}.*.nc")), None) if target.is_dir() else None
                        wanted.append((name, size, url, k, t, have))
                        if have is None:
                            missing.append((name, size, url, k, t))
                    counters["found"] += len(wanted)
                    counters["done"] += len(wanted) - len(missing)

                    def add_row(path, k, t):
                        manifest_rows.append(dict(
                            night=str(nid), sat=sat, key=k, t_utc=t.isoformat(),
                            dnb=str(path) if "DNB" in short and "103" not in short and "203" not in short else "",
                            geo=str(path) if ("103" in short or "203" in short) else "",
                            cld=str(path) if "CLD" in short else "",
                            overlap=0.0, clear=1.0, moon=0.0, vza_est=0.0, score=0.0))
                    for name, size, url, k, t, have in wanted:
                        if have is not None:
                            add_row(have, k, t)
                    if missing:
                        print(f"  [LAADS] [{sat}] [{short}] Night {nid}: {len(missing)} of {len(wanted)} granule(s) to download from LAADS")
                    from concurrent.futures import ThreadPoolExecutor

                    def _one(item):
                        name, size, url, k, t = item
                        try:
                            retry(laads_get, url, size, target / name)
                            return item, None
                        except Exception as e:
                            return item, e

                    # 6 parallel streams: a single stream only reaches ~4 MB/s from LAADS
                    with ThreadPoolExecutor(max_workers=int(os.environ.get("LAADS_STREAMS", 6))) as ex:
                        for (name, size, url, k, t), err in ex.map(_one, missing):
                            ok = err is None
                            if ok:
                                counters["done"] += 1
                            else:
                                counters["errors"] = counters.get("errors", 0) + 1
                                print(f"  [LAADS] failed {name}: {type(err).__name__}: {str(err)[:100]}")
                            log_rows.append([sat, str(nid), k, 0.0, "", "", "", "", "", f"LAADS {'INGESTED' if ok else 'FAILED'} ({short})"])
                            if ok:
                                add_row(target / name, k, t)
                    print(f"[download-progress] status=downloading total={total_found_for(counters)} completed={counters['done'] + counters.get('base_done', 0)} pending={counters['found'] - counters['done']} errors={counters.get('errors', 0)} current={short}")
    return ok_nights


def total_found_for(counters):
    return counters["found"] + counters.get("base", 0)


RECENT_NIGHTS_DAYS = 7   # nights newer than this come from LAADS directly; older nights from CMR


def run_all_data(nights, dry_run=False, products=None, satellites=None, source="auto"):
    """Download ALL matching VIIRS nighttime granules intersecting the study AOI
    between IST 19:00 (7:00 PM) and 05:30 (5:30 AM next day).
    No astronomical night cutoffs, no lunar illumination rejections, no cloud mask filtering.
    """
    t_start = time.time()
    aoi_poly = get_aoi_polygon()

    # Source per night: recent nights -> LAADS directly (token); older nights -> CMR search (+ earthaccess download).
    today_ist = datetime.now(C.IST).date()
    if dry_run or source == "cmr":
        laads_nights = []
    elif source == "laads":
        laads_nights = list(nights)
    else:
        laads_nights = [n for n in nights if (today_ist - n).days <= RECENT_NIGHTS_DAYS]
    cmr_nights = [n for n in nights if n not in laads_nights]
    nset = set(cmr_nights)

    if not satellites:
        satellites = ["NOAA20", "NOAA21"]
    if not products:
        products = ["dnb", "cld", "img", "mod"]
    composites = [p for p in products if p in COMPOSITE_PRODUCTS]

    print(f"[all-data] ================================================================")
    print(f"[all-data] Starting Bulk Raw Granule Ingestion")
    print(f"[all-data] Target Nights: {[str(n) for n in nights]}")
    print(f"[all-data] Night Window IST: {C.NIGHT_START_IST.strftime('%H:%M')} -> {C.NIGHT_END_IST.strftime('%H:%M')} (next day)")
    print(f"[all-data] Source: LAADS direct for {[str(n) for n in laads_nights]} | CMR for {[str(n) for n in cmr_nights]} (CMR also covers any recent night LAADS cannot serve)")
    print(f"[all-data] Selected Satellites: {satellites} | Products: {products}")
    print(f"[all-data] Execution Mode: {'DRY RUN (Preview Only)' if dry_run else 'LIVE DOWNLOAD'}")
    print(f"[all-data] ================================================================")

    log_rows = []
    manifest_rows = []
    total_found = 0
    total_downloaded = 0
    total_errors = 0
    sel_keys = {}   # unused now: LAADS derives its own AOI granule list

    # --- 1. LAADS direct (daily data) ---
    if laads_nights:
        counters = {"found": 0, "done": 0}
        try:
            served = laads_backfill(satellites, products, laads_nights, sel_keys, aoi_poly, manifest_rows, log_rows, counters)
        except Exception as e:
            served = set()
            print(f"[LAADS] error, falling back to CMR: {type(e).__name__}: {str(e)[:120]}")
        total_found += counters["found"]
        total_downloaded += counters["done"]
        total_errors += counters.get("errors", 0)
        not_served = [n for n in laads_nights if n not in served]
        if not_served:
            print(f"[all-data] LAADS gave nothing for {[str(n) for n in not_served]} -> falling back to CMR for those nights")
            cmr_nights += not_served
            nset = set(cmr_nights)

    # --- 2. CMR (older nights, and the fallback) ---
    satellites_cmr = satellites if cmr_nights else []
    if cmr_nights:
        login()
        t0, t1 = night_window_utc(min(cmr_nights))[0], night_window_utc(max(cmr_nights))[1]
        print(f"[all-data] CMR temporal search UTC: {t0:%Y-%m-%d %H:%M} -> {t1:%Y-%m-%d %H:%M}")

    for sat in satellites_cmr:
        if sat not in ALL_PRODUCTS:
            continue
        sat_prods = ALL_PRODUCTS[sat]
        for prod_key in products:
            if prod_key not in sat_prods:
                continue
            for folder_sub, short_name in sat_prods[prod_key]:
                print(f"[{sat}] [{prod_key.upper()}] Querying NASA CMR for dataset '{short_name}'...")
                try:
                    granules = search(short_name, t0, t1)
                except Exception as e:
                    print(f"  [error] Query failed for {short_name}: {e}")
                    continue

                by_night = {}
                for g in granules:
                    name = gname(g)
                    try:
                        t = acq_time(name)
                    except Exception:
                        continue
                    if not in_ist_night(t) or night_id_of(t) not in nset:
                        continue
                    poly = footprint(g)
                    if poly is None:
                        continue
                    try:
                        if not poly.intersects(aoi_poly):
                            continue
                        inter = poly.intersection(aoi_poly)
                    except Exception:
                        try:
                            poly = shapely.make_valid(poly)
                            if not poly.intersects(aoi_poly):
                                continue
                            inter = poly.intersection(aoi_poly)
                        except Exception:
                            continue
                    if inter.is_empty:
                        continue
                    overlap = inter.area / aoi_poly.area
                    k = acq_key(name) or name
                    by_night.setdefault(night_id_of(t), []).append((g, name, k, t, overlap))

                for nid, glist in sorted(by_night.items()):
                    sel_keys.setdefault((sat, str(nid)), set()).update(k for _, _, k, _, _ in glist)
                    print(f"  [{sat}] [{short_name}] Night {nid}: {len(glist)} intersecting granules in 19:00-05:30 window")
                    total_found += len(glist)
                    target_dir = C.RAW_DIR / folder_sub / sat / str(nid)
                    if dry_run:
                        for g, name, k, t, ov in glist:
                            log_rows.append([sat, str(nid), k, round(ov, 4), "", "", "", "", "", f"ALL-DATA PREVIEW ({short_name})"])
                        print(f"[download-progress] status=preview total={total_found} completed=0 pending={total_found} errors=0 current={short_name}")
                    else:
                        print(f"[download-progress] status=downloading total={total_found} completed={total_downloaded} pending={total_found - total_downloaded} errors=0 current={short_name}")
                        downloaded = fetch([g for g, _, _, _, _ in glist], target_dir)
                        total_downloaded += len(downloaded)
                        failed_in_batch = len(glist) - len(downloaded)
                        total_errors += failed_in_batch
                        for g, name, k, t, ov in glist:
                            loc_p = downloaded.get(name)
                            status_str = f"ALL-DATA INGESTED ({short_name})" if loc_p else "DOWNLOAD FAILED"
                            log_rows.append([sat, str(nid), k, round(ov, 4), "", "", "", "", "", status_str])
                            if loc_p:
                                manifest_rows.append(dict(
                                    night=str(nid),
                                    sat=sat,
                                    key=k,
                                    t_utc=t.isoformat(),
                                    dnb=str(loc_p) if "DNB" in short_name else "",
                                    geo=str(loc_p) if ("GEO" in short_name or "103" in short_name or "203" in short_name) else "",
                                    cld=str(loc_p) if "CLD" in short_name else "",
                                    overlap=round(ov, 4),
                                    clear=1.0,
                                    moon=0.0,
                                    vza_est=0.0,
                                    score=round(ov, 4),
                                ))
                        print(f"[download-progress] status=downloading total={total_found} completed={total_downloaded} pending={total_found - total_downloaded} errors={failed_in_batch} current={short_name}")

    if composites:
        cf, cd = run_composites(nights, composites, dry_run=dry_run)
        total_found += cf
        total_downloaded += cd
        total_errors += 0 if dry_run else max(0, cf - cd)

    if log_rows:
        C.RAW_DIR.mkdir(parents=True, exist_ok=True)
        with open(C.RAW_DIR / "candidates_log.csv", "a", newline="") as f:
            w = csv.writer(f)
            if f.tell() == 0:
                w.writerow(["sat", "night", "key", "aoi_overlap", "moon_index", "sun_alt", "vza_est",
                            "clear_frac", "score", "status"])
            w.writerows(log_rows)

    if manifest_rows and not dry_run:
        update_manifest(manifest_rows, nights, manifest_path=C.RAW_DIR / "manifest.csv")

    elapsed = time.time() - t_start
    print(f"[all-data] Ingestion finished in {elapsed:.1f}s.")
    print(f"[all-data] Total Granules Matched: {total_found} | Total Files Ingested: {total_downloaded}")
    print(f"[all-data] Failed: {total_errors}")
    print(f"[download-progress] status=completed total={total_found} completed={total_downloaded} pending={max(0, total_found - total_downloaded)} errors={total_errors}")


def parse_nights(args):
    if args.latest:
        cutoff = datetime.now(C.UTC) - timedelta(hours=C.LATENCY_HOURS)
        # latest night whose window ended before the cutoff
        nid = night_id_of(cutoff)
        if night_window_utc(nid)[1] > cutoff:
            nid -= timedelta(days=1)
        return [nid]
    s = date.fromisoformat(args.start)
    e = date.fromisoformat(args.end or args.start)
    if e < s:
        raise SystemExit(f"--end ({e}) is before --start ({s})")
    return [s + timedelta(days=i) for i in range((e - s).days + 1)]


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="NASA VIIRS NightLight Granule Ingestion & Downloader")
    ap.add_argument("--start", help="Start night date (YYYY-MM-DD)")
    ap.add_argument("--end", help="End night date (YYYY-MM-DD)")
    ap.add_argument("--latest", action="store_true", help="Download latest night (>= 48h latency)")
    ap.add_argument("--dry-run", action="store_true", help="Screen & score candidates without downloading")
    ap.add_argument("--no-fire", action="store_true", help="Skip 375m active fire granules (preprocessed mode)")
    ap.add_argument("--all-data", action="store_true", help="All Data Downloader: Ingest all granules in 19:00-05:30 IST window")
    ap.add_argument("--products", default="dnb,cld,img,mod", help="Comma-separated products (dnb,cld,img,mod,bm_monthly,bm_yearly)")
    ap.add_argument("--source", choices=["auto", "laads", "cmr"], default="auto",
                    help="auto = LAADS direct for nights from the last 7 days, CMR for older nights (and as fallback); laads / cmr force one source")
    ap.add_argument("--satellites", default="NOAA20,NOAA21", help="Comma-separated satellites (NOAA20,NOAA21)")
    ap.add_argument("--aoi", nargs=4, type=float, help="Custom AOI: west south east north (default: 24.1 -26.7 208.6 79.2)")
    ap.add_argument("--polygon", help="JSON string or file of polygon coordinates [[lat, lon], ...] or GeoJSON")
    a = ap.parse_args()

    if a.polygon:
        set_user_polygon(a.polygon)
    elif a.aoi:
        C.configure(aoi=tuple(a.aoi))

    if not (a.latest or a.start):
        ap.error("give --start [--end] or --latest")

    nights = parse_nights(a)
    if a.all_data:
        prods = [p.strip().lower() for p in a.products.split(",") if p.strip()]
        sats = [s.strip() for s in a.satellites.split(",") if s.strip()]
        run_all_data(nights, dry_run=a.dry_run, products=prods, satellites=sats, source=a.source)
    else:
        run(nights, dry_run=a.dry_run, with_fire=not a.no_fire)
