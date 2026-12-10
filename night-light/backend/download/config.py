"""Central configuration for the VIIRS night-light pipeline (NOAA-20 / NOAA-21).

Every threshold lives here so the team can tune it in one place.
Values marked [HEURISTIC] are engineering choices, not published standards;
validate them against your own ground truth before relying on alerts.
"""
import math
import os
from datetime import time, timedelta, timezone
from pathlib import Path


def _load_env():
    """Load credentials from .env file if present so users don't have to enter them repeatedly."""
    candidates = [
        Path.cwd() / ".env",
        Path(__file__).resolve().parent / ".env",
        Path(__file__).resolve().parents[1] / ".env",
    ]
    for p in candidates:
        if p.is_file():
            try:
                with open(p, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if line and not line.startswith("#") and "=" in line:
                            k, v = line.split("=", 1)
                            k, v = k.strip(), v.strip().strip("'\"")
                            if k and k not in os.environ:
                                os.environ[k] = v
                break
            except Exception:
                pass


_load_env()

IST = timezone(timedelta(hours=5, minutes=30))
UTC = timezone.utc

# ----------------------------------------------------------------- area / time
# System Configured Default BBOX: India Domain (West: 67.5, South: 5.5, East: 98.5, North: 38.0)
DEFAULT_AOI = (67.5, 5.5, 98.5, 38.0)
try:
    import yaml
    _cfg_path = Path(__file__).resolve().parents[1] / "service" / "config" / "config.yaml"
    if _cfg_path.is_file():
        with open(_cfg_path, "r", encoding="utf-8") as _f:
            _ycfg = yaml.safe_load(_f) or {}
            _dom = _ycfg.get("domain", {})
            if "lon_min" in _dom and "lat_min" in _dom:
                DEFAULT_AOI = (float(_dom["lon_min"]), float(_dom["lat_min"]), float(_dom["lon_max"]), float(_dom["lat_max"]))
except Exception:
    pass

if "AOI" in os.environ:
    try:
        raw_parts = [float(x.strip()) for x in os.environ["AOI"].split(",")]
        if len(raw_parts) == 4:
            if raw_parts[2] > 180.0:
                raw_parts[2] -= 360.0
            AOI = tuple(raw_parts)
        else:
            AOI = DEFAULT_AOI
    except Exception:
        AOI = DEFAULT_AOI
else:
    AOI = DEFAULT_AOI
NIGHT_START_IST = time(19, 0)           # IST night window: 19:00 -> 05:30 next day
NIGHT_END_IST = time(5, 30)
LATENCY_HOURS = 0                       # live mode: --latest = most recent night that has already ended (yesterday's night)

# ------------------------------------------------------------------- NAS / folders
NAS_UNC_PATH = r"\\10.10.180.51\nets_2\Medium_Satellite_Image\Common_Team\Night_Light_data"
NAS_MOUNT_PATH = Path("/mnt/satellite_nets_2/Medium_Satellite_Image/Common_Team/Night_Light_data")


def resolve_nas_path(p):
    """Map Windows UNC paths or SMB shares to the local mounted Linux path."""
    if not p:
        return p
    s = str(p).replace("/", "\\")
    if s.lower().startswith(r"\\10.10.180.51\nets_2") or s.lower().startswith(r"//10.10.180.51/nets_2"):
        sub = s[len(r"\\10.10.180.51\nets_2"):].lstrip(r"\/").replace("\\", "/")
        return Path("/mnt/satellite_nets_2") / sub
    elif s.lower().startswith(r"\\10.10.180.51\nets") or s.lower().startswith(r"//10.10.180.51/nets"):
        sub = s[len(r"\\10.10.180.51\nets"):].lstrip(r"\/").replace("\\", "/")
        return Path("/mnt/satellite_nets") / sub
    return Path(p)


DEFAULT_DATA_DIR = Path("./nightlight_data")
DATA_DIR = resolve_nas_path(os.environ.get("DATA_DIR", DEFAULT_DATA_DIR))
RAW_DIR = DATA_DIR / "raw"
PREPROCESSED_DIR = DATA_DIR / "preprocessed"
OUT_DIR = DATA_DIR / "out"
ROI_DIR = DATA_DIR / "roi"              # optional *.geojson (border strip, refineries, ports...)
MANIFEST = PREPROCESSED_DIR / "manifest.csv"
RAW_MANIFEST = RAW_DIR / "manifest.csv"

# ------------------------------------------------------ granule selection (download.py)
MIN_OVERLAP = 0.02          # granule must cover >= 2 % of the AOI
MOON_HARD = 0.60            # drop granules whose moon index exceeds this [HEURISTIC]
MIN_CLEAR = 0.15            # drop granules with < 15 % clear sky inside AOI
CLOUD_PROBE_MAX = 14        # cloud masks downloaded per night+satellite for ranking
MAX_GRANULES_PER_NIGHT = 10 # per satellite
SUN_ALT_MAX = -18.0         # astronomical night at granule centre (deg)

# ------------------------------------------------------ per-pixel QC (preprocess.py)
SZA_MIN = 108.0             # solar zenith >= 108 deg  (same as team spec)
VZA_MAX = 60.0              # sensor zenith <= 60 deg  (same as team spec)
MOON_PERSIST = 0.15         # persistent-light product: moon index <= this [HEURISTIC]
MOON_ANOMALY = 0.60         # anomaly product (boats/flares/events): moon index <= this [HEURISTIC]
CLOUD_MATCH_KM = 2.0        # max DNB<->cloud-mask distance (same as team spec)
CLOUD_BUFFER_PIX = 1        # reject clear pixels within N cloud-mask pixels (750 m) of cloud
QF_STRICT = True            # reject any non-zero DNB_quality_flags
LIT_MIN_NW = 0.5            # nW/cm2/sr, floor for "lit" (flag only - never subtracted)
NOISE_MAX_SAMPLES = 5000

# ------------------------------------------------------------------- gridding
GRID_RES = 15.0 / 3600.0    # 15 arc-seconds (~463 m), EPSG:4326
MAX_SNAP_KM = 0.65          # output cell takes nearest swath pixel within this distance
EARTH_R_KM = 6371.0088

# --------------------------------------------------------------- detection
LIT_NOISE_SIGMAS = 3.0          # lit if > median + 3 robust-sigma of dark-water noise
CLASS_EDGES_NW = (0.5, 2, 10, 50, 200)   # dim / moderate / bright / very bright / extreme
BASELINE_NIGHTS = 30
BASELINE_REFRESH_DAYS = 7
MIN_BASELINE_NIGHTS = 7
CHANGE_Z = 4.0                  # robust z-score for brightening/dimming [HEURISTIC]
CHANGE_MIN_DELTA_NW = 2.0
OUTAGE_MIN_BASE_NW = 2.0
OUTAGE_MIN_DROP_FRAC = 0.5
SIGMA_FLOOR_NW = 0.3
ALERT_MIN_CELLS = 4             # ~1 km2 at 15 arc-sec
BOAT_Z = 6.0                    # spike z-score for offshore candidates [HEURISTIC]
BOAT_MIN_NW = 1.5
BOAT_MAX_CELLS = 12
BOAT_BLOCK = 16                 # background block (cells) ~ 7 km
FIXED_STRUCTURE_FRAC = 0.5      # seen on >= 50 % of previous nights -> platform/fixed light
PERSISTENCE_NIGHTS = 30
PERSISTENCE_MIN_NIGHTS = 10
HOTSPOT_MATCH_KM = 0.6
FLARE_MIN_FRAC = 0.5            # thermal source on >= 50 % of nights -> flare/industrial
LAND_WATER_WATER = (0, 3, 4, 5, 6, 7)

# derived grid (call configure() after changing AOI / GRID_RES)
LON0 = LAT0 = 0.0
WIDTH = HEIGHT = 0


def configure(aoi=None, res=None, data_dir=None):
    """Change AOI / resolution / data folder at runtime and recompute the grid."""
    global AOI, GRID_RES, LON0, LAT0, WIDTH, HEIGHT
    global DATA_DIR, RAW_DIR, PREPROCESSED_DIR, OUT_DIR, ROI_DIR, MANIFEST, RAW_MANIFEST
    if aoi is not None:
        parts = list(aoi)
        if len(parts) == 4:
            if parts[2] > 180.0:
                parts[2] -= 360.0
            AOI = tuple(parts)
    if res is not None:
        GRID_RES = float(res)
    if data_dir is not None:
        DATA_DIR = resolve_nas_path(data_dir)
        RAW_DIR = DATA_DIR / "raw"
        PREPROCESSED_DIR = DATA_DIR / "preprocessed"
        OUT_DIR = DATA_DIR / "out"
        ROI_DIR = DATA_DIR / "roi"
        MANIFEST = PREPROCESSED_DIR / "manifest.csv"
        RAW_MANIFEST = RAW_DIR / "manifest.csv"
    LON0 = math.floor(AOI[0] / GRID_RES) * GRID_RES
    LAT0 = math.ceil(AOI[3] / GRID_RES) * GRID_RES
    east_span = AOI[2] if AOI[2] >= AOI[0] else (AOI[2] + 360.0)
    WIDTH = int(math.ceil((east_span - LON0) / GRID_RES))
    HEIGHT = int(math.ceil((LAT0 - AOI[1]) / GRID_RES))


configure()
