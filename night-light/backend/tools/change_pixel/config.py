"""Pixel change detection (method: 'Night-light pixel change detection: methodology and evidence', 26 Nov 2026).
Every threshold here is a STARTING VALUE from that document, to be calibrated by the validation tests (06_validate), not a published constant.
Paths and numbers can be overridden with CP_* environment variables."""
import math, os, sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT / "service")); sys.path.insert(0, str(PROJECT / "tools"))

WORK_DIR = Path(os.environ.get("CP_WORK_DIR", PROJECT / "data" / "change_pixel"))     # cached per-night rasters (heavy, rebuildable)
WEB_DIR = Path(os.environ.get("CP_WEB_DIR", PROJECT / "outputs" / "change_pixel"))     # light, web-facing results (tiles, json, evidence)

# ---- Step 1: fixed grid at the DNB pixel size --------------------------------------------------------------------------------
CELL_M = float(os.environ.get("CP_CELL_M", 742.0))        # VIIRS DNB nominal pixel (nadir); the grid is fixed, pixels grow toward the swath edge
CONTEXT_HALF_KM = 50.0                                    # cache 50 km half-width around every region: the UI bbox (5-50 km radius) only clips this
M_PER_DEG = 111320.0

# ---- Step 2: night quality ---------------------------------------------------------------------------------------------------
SZA_NIGHT_MIN = 108.0       # solar zenith below this = twilight / day, dropped
VZA_EDGE = 60.0             # sensor zenith above this: out of the baseline, half weight in scoring
VZA_EDGE_WEIGHT = 0.5
# ADDITION (not in the method doc): a cell whose DNB pixels are mostly flagged by the product (calibration / saturation / fill) is unobserved.
# 3.9 % of cells are affected. Set CP_QUALITY_FLAG_DROP=0 to follow the document literally.
QUALITY_FLAG_DROP = os.environ.get("CP_QUALITY_FLAG_DROP", "1") == "1"
QUALITY_FLAG_FRAC = 0.5

# ---- Step 3: masks -----------------------------------------------------------------------------------------------------------
CLOUD_WIDEN_CELLS = 1
CLOUD_CLASSES_MASKED = (0,)     # Integer_Cloud_Mask: 0 cloudy, 1 probably cloudy, 2 probably clear, 3 clear. Only CONFIDENT cloud is masked: class 1 is just ~1.4 K colder
                                # than clear sky and covers 30-45 % of desert cells on ordinary nights (the project's alerts also mask class 0 only). Thin cloud / haze
                                # is left to the Step-4 tile gain+offset; the class-1 share is kept as layer cloud_prob (confidence).
CLOUDY_CELL_FRAC = 0.5          # a cell is cloudy when >= this share of its cloud-mask pixels is masked
CLOUD_FILL_CELLS = 2            # an empty cell (M-band pixels are coarser than 742 m at the swath edge) takes the NEAREST cloud-mask pixel within this many cells
CLOUD_UNKNOWN_IS_UNOBSERVED = True   # no cloud-mask pixel in the cell (mask missing / gap): cloud cannot be judged -> unobserved (conservative)
# IMG (I05 11 um) places the cloud edge: a clear cell within IMG_EDGE_CELLS of cloud that is colder than the local clear-sky level is cloud the 750 m mask missed
IMG_EDGE_CELLS, I05_COLD_K = 3, 6.0
# Thermal sources (Nightfire-style roles: M10 detects, M7/M8/M12/M13 confirm, I04/I05 is the finer check). STARTING values, calibrated on data:
M10_Z, M10_SIGMA_FLOOR_DN, M10_MIN_DN = 5.0, 3.0, 10          # M10 DN above granule-box background by Z sigma (night M10 is noise except for hot sources)
M7_Z, M7_FLOOR_DN, M8_Z, M8_FLOOR_DN = 4.0, 1.0, 4.0, 2.0     # confirmation in the NIR bands
M12_Z, M13_Z, BT_SIGMA_FLOOR_K = 4.0, 3.0, 1.5                # confirmation in the mid-IR (brightness-temperature excess over the local background)
M_CONFIRM_MIN = 2                                             # at least 2 of M7, M8, M12, M13 must confirm an M10 detection
I_HOT_K = 15.0                                                # IMG: (I04 - I05) local excess >= this = hot pixel. TUNED on Nov nights: at 8 K only 23 % of hot cells were confirmed by the other satellite (mostly noise), at 15 K 68 % are and 79 % lie within 2 cells of a catalogued hot source (chance 0.3 %)

# ---- Step 4: tile normalization ----------------------------------------------------------------------------------------------
TILE_KM = 25.0
GAIN_RANGE = (0.5, 1.5)
TILE_CELLS = int(round(TILE_KM * 1000.0 / CELL_M))        # 34 cells = 25 km
NOCHANGE_Z = 2.5                  # robust no-change test: |z| of the residual against night = a*baseline + b (z uses the Step-6 noise model)
NOCHANGE_ITERS = 5
TILE_MIN_CELLS = 300              # fewer fit-eligible cells (clear, night, not edge, not thermal, with a baseline) -> tile unobserved that night
NOCHANGE_MIN_FRAC = 0.5           # fewer than half of the eligible cells judged 'no change' -> poor fit (change everywhere / unstable) -> unobserved
FIT_RESID_Z_MAX = 2.0             # robust sigma of z on the no-change cells above this -> poor fit
GAIN_MIN_BRIGHT_CELLS = 30        # gain a is fitted only with >= 30 no-change cells whose baseline >= 1 nW; otherwise offset-only (a = 1): a dark tile has no dynamic range
# ADDITIONS (not in the method doc, needed because the project has multi-month gaps between nights):
BASELINE_MAX_AGE_DAYS = 45        # a baseline night must be at most this old
NORM_REF_MIN_NIGHTS = 7           # nights needed in the reference for the Step-4 fit (the final Step-5 baseline still needs 10); also the burn-in group size
NORM_REF_CELL_MIN = 4             # a cell needs at least this many clear earlier nights to have a reference value in the Step-4 fit (cloud makes each cell miss some nights)
NO_CLOUD_MASK_SKIP_FRAC = 0.9          # a satellite-night with cloud-mask information for fewer than 10 % of its cells (mask file missing, e.g. NOAA-21 on 1-3 Nov) is skipped from the series and logged
MIN_NIGHT_CAND_FRAC = 0.3             # a satellite-night with fewer than 30 % clear, night, non-edge, non-thermal cells is skipped (TOO_CLOUDY): it cannot support a fit and would only dilute the reference pool

# ---- Steps 5-8: baseline, score, confirmation, hysteresis --------------------------------------------------------------------
BASELINE_NIGHTS, BASELINE_MIN_NIGHTS = 30, 10
SIGMA_REL, SIGMA_ABS_NW = 0.15, 0.3
FLOOR_NW = 1.0
CONFIRM_OF, CONFIRM_WINDOW, CONFIRM_MIN_VALID = 3, 5, 3
CONFIRM_MAX_SPAN_DAYS = 10      # ADDITION: the 'last 5 valid nights' must all lie within this many days of night T (a gap of weeks is not 'recent')
SEED_Z, SEED_DELTA_NW, GROW_Z = 4.0, 2.0, 2.5
ALERT_MIN_CELLS = 4
ALERT_FROM = os.environ.get("CP_ALERT_FROM", "2026-11-15"); ALERT_TO = os.environ.get("CP_ALERT_TO", "2026-11-23")   # USER REQUEST: changes of this window are identified and shown as alerts
ALERT_BBOX_KM = float(os.environ.get("CP_ALERT_BBOX_KM", 20))     # USER REQUEST: changes are identified / shown only INSIDE the monitored box (20 km half-width, the page's default BBOX); the 50 km context is for baselines only
CHANGE_MIN_CELLS = 1            # USER REQUEST: confirmed clusters smaller than ALERT_MIN_CELLS are shown as 'Change' (small) inside the window instead of being dropped
FAST_Z, FAST_MIN_CELLS = 7.0, 9
ESCALATE_X, RESOLVE_SUPPRESS_NIGHTS = 1.5, 7


# ---- user-defined AOIs (Change Detection > Custom Draw) -------------------------------------------------------------------------
# data/aoi_monitors.json: {"aois": [{id, name, monitor, polygon [[lat, lon]..], bounds [s, w, n, e], center [lat, lon], area_km2, created}]}
# A DRAFT (monitor = false) is a heat map built on request, without alerts. A MONITOR (monitor = true) is part of the daily run: its grid / masks / heat map are
# built for every new night (the daily chain calls the scripts without --regions) and its alerts are written to the dashboard feed.
AOI_FILE = Path(os.environ.get("CP_AOI_FILE", PROJECT / "data" / "aoi_monitors.json"))
AOI_MAX_HALF_KM = 48.0      # the cached grid is 2 x CONTEXT_HALF_KM wide: a user AOI must fit inside it


def aoi_entries():
    import json
    try:
        return list(json.loads(AOI_FILE.read_text(encoding="utf-8")).get("aois", []))
    except (OSError, ValueError):
        return []


def aoi_info(region):
    return next((e for e in aoi_entries() if e.get("id") == region), None)


def monitored_regions():
    """The monitored regions (name, lat, lon): the 20 of the dashboard + the user's AOI monitors (+ drafts when CP_INCLUDE_DRAFTS=1, used by the on-demand build)."""
    import region_night_quality as rq
    regs = list(rq.REGIONS)
    drafts = os.environ.get("CP_INCLUDE_DRAFTS") == "1"
    for e in aoi_entries():
        if e.get("monitor") or drafts:
            regs.append((e["id"], float(e["center"][0]), float(e["center"][1])))
    return regs


def grid_def(lat0, lon0):
    """Fixed grid for one region: square-in-metres cells (lat step fixed, lon step widened by 1/cos(lat)), 2*CONTEXT_HALF_KM wide."""
    dlat = CELL_M / M_PER_DEG
    dlon = dlat / math.cos(math.radians(lat0))
    n = int(math.ceil(2 * CONTEXT_HALF_KM * 1000.0 / CELL_M))
    return dict(lat0=lat0, lon0=lon0, dlat=dlat, dlon=dlon, nrow=n, ncol=n,
                west=lon0 - n / 2 * dlon, north=lat0 + n / 2 * dlat)


def grid_bounds(g):
    return g["north"] - g["nrow"] * g["dlat"], g["west"], g["north"], g["west"] + g["ncol"] * g["dlon"]     # south, west, north, east

THERMAL_EXCLUDE_CLOUD = os.environ.get('CP_THERMAL_EXCLUDE_CLOUD', '0') == '1'   # OFF: tested - it removes real hot sources (the cloud mask itself flags hot pixels as cloud) and lowers satellite agreement

# ---- Step 6: moon-aware noise (ADDITION to the method doc; calibrated by 06_score.py --calibrate, see score/moon_noise_calibration.json) ----
# sigma_used^2 = sigma_doc^2 + (MOON_KAPPA * b)^2 + (MOON_RHO * b * mu)^2     b = the night's tile offset from Step 4 (nW, clipped at >= 0)
# b measures how much moonlight / haze the night carries; the leftover moonlight structure inside a tile adds noise that grows with b (absolute) and with mu (relative).
MOON_KAPPA = float(os.environ.get("CP_MOON_KAPPA", 0.5))    # calibrated 06_score.py --calibrate: all 3 leave-one-night-out folds give 0.5 / 0
MOON_RHO = float(os.environ.get("CP_MOON_RHO", 0.0))      # the moonlit tail is 75 % dim cells (baseline < 0.5 nW): no relative term needed

# ---- BBOX heat-map approach (13_heat.py) - USER SPEC: everything is computed inside the selected BBOX only ----
HEAT_RADII_KM = list(range(5, 55, 5))     # the page's BBOX radius (5-60 km); the cache holds 50 km, larger boxes use 50
HEAT_NO_LIGHT_NW = 0.7                    # below this = no intensity -> black (rural background noise is 0.3-0.7 nW)
HEAT_CLEAR_MAX = 0.10                     # a night is USABLE when at most this share of the box is (confident) cloud; no strict number was asked for, this is the default
HEAT_FULL_CLOUD = 0.50                    # cloud share at/above this: "Fully cloudy" (skipped); between: "Partly cloudy" (not used)
HEAT_MIN_COVER = 0.50                     # the swath must cover at least this share of the box
HEAT_MAX_UNKNOWN = 0.30                   # more cloud-mask gaps than this: cloud cannot be judged, night not used
HEAT_FLAG_X = 2.0                         # box mean >= this x the median of the other usable nights -> FLAG the date (check quality + cloud masks)
HEAT_DIFF_MIN_NW, HEAT_DIFF_SIGMA = 2.0, 4.0     # a pixel changed only when |after - before - offset| >= 2 nW AND >= 4 sigma, sigma = robust RELATIVE night-to-night noise of the box x the pixel brightness
HEAT_PATTERN_R, HEAT_PATTERN_SHIFT_KM, HEAT_PATTERN_LIT = 0.6, 2.0, 0.50   # pattern change: before/after correlation below 0.6 or lit area changed more than 50 % (the peak shift is reported, not a trigger: the peak pixel jumps in every city)
HEAT_MIN_PX, HEAT_SINGLE_Z, HEAT_SINGLE_NW = 2, 8.0, 10.0   # an alert needs >= 2 connected changed pixels (~1 km2); a single pixel only when it is extreme (>= 8 sigma and >= 10 nW)
HEAT_MAX_GAP_DAYS = 7      # the 'before' night must be at most this many days older than the 'after' night
