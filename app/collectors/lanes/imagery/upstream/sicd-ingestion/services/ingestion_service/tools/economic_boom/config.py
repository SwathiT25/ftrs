"""Economic Boom (Asia, VJ146A4 annual Black Marble 2019-2025): shared settings.
Every path / parameter can be overridden with an environment variable (EB_*)."""
import os
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]

RAW_DIR = Path(os.environ.get(
    "EB_RAW_DIR",
    "/mnt/satellite_nets_2/Medium_Satellite_Image/Common_Team/Night_Light_data/raw/blackmarble/VJ146A4"))
# heavy intermediate data (cleaned tiles, zone rasters, trend COGs): tens of GB
WORK_DIR = Path(os.environ.get("EB_WORK_DIR", PROJECT / "data" / "economic_boom"))
# light, web-facing results (tiles, json, figures). Already served by the API at /outputs/...
WEB_DIR = Path(os.environ.get("EB_WEB_DIR", PROJECT / "outputs" / "economic_boom"))

YEARS = list(range(2019, 2026))
GRID_LAYER = "NearNadir_Composite_Snow_Free"          # same layer, all years
QUALITY_LAYER = GRID_LAYER + "_Quality"
LANDWATER_LAYER = "Land_Water_Mask"
H5_GROUP = "HDFEOS/GRIDS/VIIRS_Grid_DNB_2d/Data Fields"
TILE_PX = 2400                                       # 10 deg x 10 deg tile, 15 arc-second pixels
TILE_DEG = 10.0

# ---- quality rules (VJ146A4 product, checked against the files) ----
FILL_RADIANCE = -999.9                               # radiance fill (65535 is only used by the *_Num layer)
QUALITY_KEEP = (0,)                                  # 0 good, 1 poor, 2 gap-filled, 255 fill
LAND_CODES = (0, 1, 5)                               # 0 land&desert, 1 land, 5 coastal   (2 inland water, 3 sea water dropped)
MIN_RADIANCE = 0.5                                   # nW/cm2/sr: below this a pixel is "not lit"

# ---- gas flare heuristic (no flare catalogue is supplied) ----
# Oil / gas provinces [west, south, east, north]. Inside them, an isolated very bright pixel is treated as a flare.
OIL_GAS_BOXES = {
    "Persian Gulf / Arabia":      (44.0, 22.0, 58.0, 33.0),
    "Northern Iraq / Kurdistan":  (42.0, 33.0, 50.0, 37.5),
    "Caspian / Turkmenistan / W Kazakhstan": (49.0, 36.0, 62.0, 48.0),
    "Volga-Urals":                (55.0, 50.0, 62.0, 58.0),
    "West Siberia":               (60.0, 56.0, 86.0, 70.0),
    "East Siberia / Yakutia":     (100.0, 58.0, 125.0, 64.0),
    "Sakhalin":                   (141.0, 50.0, 144.5, 54.5),
}
FLARE_MIN_NW = 15.0          # pixel must be at least this bright ...
FLARE_CONTRAST = 6.0         # ... and this many times brighter than the mean of its 7x7 surroundings
FLARE_DILATE_PX = 1

# ---- trend ----
MIN_VALID_YEARS = 5          # Mann-Kendall / Sen need at least this many observed years (dark-but-valid years count as 0)
MIN_MEAN_FOR_REL = 0.5       # relative slope only where mean radiance >= this (avoids divide-by-~0)
ALPHA = 0.05                 # "strong" trend: Mann-Kendall p < 0.05
ALPHA_WEAK = 0.10            # "weak" trend: 0.05 <= p < 0.10 ; p >= 0.10 is not significant (transparent on the map)
REL_CAP_PCT = 100.0          # relative Sen slope is capped at +-100 %/yr for classification (newly-lit pixels would otherwise explode)

# ---- classes ----
JENKS_SAMPLE = 1_000_000     # pixels per year, pooled over all years
FIXED_THRESHOLDS = (5.0, 30.0)   # project's fixed Low/Avg/High thresholds, reported for comparison
CLASS_NAMES = ("Low", "Mid", "High")
CLASS_COLORS = ("#3b82f6", "#facc15", "#ef4444")

# ---- trend classes on the map (Fix 2 / 4) ----
# code: 0 transparent | 1 newly lit | 2-4 strong increase Low/Mid/High | 5 strong decrease | 6-8 weak increase Low/Mid/High | 9 weak decrease
# (Low/Mid/High = Jenks natural breaks on the capped relative slope of the significant, not newly-lit, increasing pixels)
TREND_CLASSES = [
    dict(code=1, key="newly_lit",   label="Newly lit (dark 2019, lit 2025)", color="#a855f7"),
    dict(code=2, key="inc_low_s",   label="Increase Low (strong, p<0.05)",   color="#7bc96f"),
    dict(code=3, key="inc_mid_s",   label="Increase Mid (strong, p<0.05)",   color="#fd8d3c"),
    dict(code=4, key="inc_high_s",  label="Increase High (strong, p<0.05)",  color="#d7191c"),
    dict(code=5, key="dec_s",       label="Decrease (strong, p<0.05)",       color="#2166ac"),
    dict(code=6, key="inc_low_w",   label="Increase Low (weak, 0.05<=p<0.10)",  color="#d9f0b8"),
    dict(code=7, key="inc_mid_w",   label="Increase Mid (weak, 0.05<=p<0.10)",  color="#fdd0a2"),
    dict(code=8, key="inc_high_w",  label="Increase High (weak, 0.05<=p<0.10)", color="#f4a6a6"),
    dict(code=9, key="dec_w",       label="Decrease (weak, 0.05<=p<0.10)",      color="#9ecae1"),
]
FLARE_LAYER_COLOR = "#ff2bd6"

# ---- ranking ----
RANK_MIN_START_PERCENTILE = 25   # region's first-year total light must be above this percentile of all regions (same level)
LOW_BASE_MEAN_NW = 1.0           # first-year mean radiance (nW/cm2/sr per lit pixel) below this -> flagged "low-base growth"
MIN_LIT_PX_FIRST_YEAR = 500  # a region needs this many lit pixels in the first year to be ranked
TOP_N = 20

# ---- maps ----
OVERVIEW_PX = 6              # block-average 6x6 pixels -> 0.025 deg (~2.8 km) overviews for figures
TILE_YEARS = list(YEARS)        # every year gets a class tile layer on the web map (2019-2025), used by the year chips and the swipe compare
WEB_ZOOM = "2-8"
TREND_RAMP = [(-15, (33, 102, 172)), (-5, (103, 169, 207)), (0, (230, 230, 230)),
              (5, (253, 174, 97)), (15, (178, 24, 43))]   # relative Sen slope %/yr (significant pixels only)

HOTSPOTS = {  # name: (west, south, east, north)
    "Pearl River Delta":   (112.6, 22.0, 114.8, 23.9),
    "Yangtze River Delta": (120.2, 30.2, 122.4, 32.4),
    "Delhi-NCR":           (76.4, 27.8, 78.0, 29.4),
    "Mumbai-Pune":         (72.6, 18.3, 74.6, 19.8),
    "Jakarta":             (106.3, -6.8, 107.5, -5.9),
    "Bangkok":             (100.1, 13.4, 101.1, 14.3),
}
