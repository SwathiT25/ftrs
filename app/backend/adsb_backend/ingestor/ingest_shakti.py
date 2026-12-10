"""
Military flight ingestion V3 Enhanced — FlightRadar24 Worldwide Integration

Sources  : adsb.lol/v2/mil, airplanes.live/v2/mil, adsb.lol/v2/ladd, OpenSky API,
           adsb.fi (5 regional zones, free/open), FlightRadar24 (worldwide, 9-zone sweep)
Enrichment: hexdb.io (aircraft metadata + route + airport)
Prediction: iTransformer model (5-min, 10-min, 15-min horizons)
DB        : ShaktiDB with persistent history + auto-cleanup of live data

Poll cadence:
  ADSB sources : 5s
  OpenSky      : every 90s (rate-limited, India bbox) — 960 req/day, safely under 1000 daily limit
  FlightRadar24: every 60s, 9-zone worldwide sweep [NEW]

Deduplication:
  Level 1: Source priority (ADSB > OpenSky > FR24)
  Level 2: MD5 fingerprint (hex+lat+lon+alt+speed, 5s window)
  Level 3: FR24-specific (fr24_id anchor)

Auto-cleanup: tactical_flights data older than 120 minutes deleted
"""

import asyncio
import hashlib
import json
import os
import math
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import re
from datetime import datetime, timezone, timedelta
import psycopg2
import psycopg2.extras
import requests
import sys
_adsb_backend_path = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if _adsb_backend_path not in sys.path:
    sys.path.insert(0, _adsb_backend_path)

from realtime_trajectory_predictor import RealtimeTrajectoryPredictor

try:
    import rules
except Exception:
    rules = None

try:
    import mil_rules
except Exception:
    mil_rules = None

try:
    import live_path_rules
except Exception:
    live_path_rules = None

try:
    import target_watch
except Exception:
    target_watch = None

try:
    import watchlist_schema
except Exception:
    watchlist_schema = None

try:
    import tracking_scope
except Exception as _ts_err:
    tracking_scope = None
    print(f"tracking scope unavailable: {_ts_err}", flush=True)

try:
    import area_tracker
except Exception as _at_err:
    area_tracker = None
    print(f"area tracker unavailable: {_at_err}", flush=True)

try:
    import zone_alerts
    import zone_alerts_schema
    import zones_data
except Exception as _zone_import_err:
    zone_alerts = zone_alerts_schema = zones_data = None
    print(f"zone alerts unavailable: {_zone_import_err}", flush=True)

try:
    import flight_summary
except Exception as _fs_import_err:
    flight_summary = None
    print(f"flight summary unavailable: {_fs_import_err}", flush=True)

try:
    import emergency_watch as emg
except Exception as _emg_import_err:
    emg = None
    print(f"emergency watch unavailable: {_emg_import_err}", flush=True)

try:
    import geofence_schedule
    import user_areas
    import user_areas_schema
except Exception as _ua_import_err:
    user_areas = user_areas_schema = geofence_schedule = None
    print(f"user areas unavailable: {_ua_import_err}", flush=True)

try:
    import rule_variants
    import alert_config as _alert_config
except Exception as _rv_err:
    rule_variants = _alert_config = None
    print(f"personal rule versions unavailable: {_rv_err}", flush=True)

try:
    import alert_config_schema
    import alert_delivery
except Exception as _ad_err:
    alert_config_schema = alert_delivery = None
    print(f"alert delivery v2 unavailable: {_ad_err}", flush=True)

try:
    import notifications
except Exception:
    notifications = None

try:
    from nationality import valid_icao_hex, registry_country_corroborated, trusted_country, trusted_military, MIL_TRUST_TYPES
except Exception:  # pragma: no cover - nationality is part of the same package
    valid_icao_hex = lambda h: len(str(h or "").strip()) == 6  # noqa: E731
    registry_country_corroborated = lambda h, c: False  # noqa: E731
    trusted_country = lambda r: None  # noqa: E731
    trusted_military = lambda r: False  # noqa: E731
    MIL_TRUST_TYPES = frozenset()

import warnings
warnings.filterwarnings("ignore", category=FutureWarning, module="torch")
warnings.filterwarnings("ignore", category=UserWarning, module="torch.nn.modules.transformer")

# ═══════════════════════════════════════════════════════════════════════════════
# CONFIGURATION
# ═══════════════════════════════════════════════════════════════════════════════

# ── ShaktiDB (local) connection ───────────────────────────────────────────────
# SHAKTI_DB_URL takes priority; falls back to DATABASE_URL. No hardcoded
# default -- this is a standalone ingestion script run manually, not the
# live API, but it still must not ship a real credential in source.
# Never touches the remote production fortress_ntxx_db from this copy.
DB_URL = os.getenv("SHAKTI_DB_URL") or os.getenv("DATABASE_URL")
if not DB_URL:
    raise SystemExit("SHAKTI_DB_URL (or DATABASE_URL) must be set; there is no default credential (G-54)")
def _resolve_model_dir():
    env_dir = os.getenv("TRAJECTORY_MODEL_RUN_DIR")
    if env_dir and os.path.exists(os.path.join(env_dir, "config.json")):
        return env_dir
    container_dir = "/app/models/itransformer_v3"
    if os.path.exists(os.path.join(container_dir, "config.json")):
        return container_dir
    local_dir = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "backend", "models", "itransformer_v3"))
    if os.path.exists(os.path.join(local_dir, "config.json")):
        return local_dir
    return container_dir

MODEL_DIR = _resolve_model_dir()

# OpenSky API Configuration
OPENSKY_USERNAME = os.getenv("OPENSKY_USERNAME", "")
OPENSKY_PASSWORD = os.getenv("OPENSKY_PASSWORD", "")
OPENSKY_AUTHENTICATED = bool(OPENSKY_USERNAME and OPENSKY_PASSWORD)
OPENSKY_ENABLED = True  # Always enabled; uses auth when credentials available
OPENSKY_BASE_URL = "https://opensky-network.org/api/states/all"
OPENSKY_TIER = os.getenv("OPENSKY_TIER", "standard").lower().strip() # "standard", "feeder", "licensed"
OPENSKY_POLL_INTERVAL_SEC = int(os.getenv("OPENSKY_POLL_INTERVAL_SEC", "90"))
OPENSKY_CUSTOM_DAILY_BUDGET = int(os.getenv("OPENSKY_CUSTOM_DAILY_BUDGET", "0"))
OPENSKY_PROXY = os.getenv("OPENSKY_PROXY", "").strip()

# OpenSky geographic bounding box (India + neighbors)
# Format: [min_lat, max_lat, min_lon, max_lon]
OPENSKY_BBOX = [6.0, 38.0, 65.0, 100.0]  # Expanded for regional monitoring

def calculate_opensky_cadence():
    """Calculate the required polling cadence to stay within OpenSky rate limit budget."""
    # Determine credit limit based on tier
    if OPENSKY_TIER == "licensed":
        budget = 345600  # 14,400 credits/hour * 24 hours
        tier_label = "Licensed (14,400 credits/hr)"
    elif OPENSKY_TIER == "feeder":
        budget = 8000
        tier_label = "Active Feeder (8,000 credits/day)"
    else:
        budget = 4000
        tier_label = "Standard User (4,000 credits/day)"
    
    if OPENSKY_CUSTOM_DAILY_BUDGET > 0:
        budget = OPENSKY_CUSTOM_DAILY_BUDGET
        tier_label = f"Custom ({budget} credits/day)"

    # Calculate cost per request based on bounding box size
    lat_range = abs(OPENSKY_BBOX[1] - OPENSKY_BBOX[0])
    lon_range = abs(OPENSKY_BBOX[3] - OPENSKY_BBOX[2])
    area = lat_range * lon_range

    if area <= 25.0:
        cost = 1
    elif area <= 100.0:
        cost = 2
    elif area <= 400.0:
        cost = 3
    else:
        cost = 4

    # Daily requests we can make
    max_req_per_day = budget / cost
    # Minimum safe interval in seconds to distribute requests evenly
    min_safe_interval = 86400.0 / max_req_per_day

    # Desired interval is the maximum of the safe interval and user's requested interval
    actual_interval = max(min_safe_interval, OPENSKY_POLL_INTERVAL_SEC)
    
    # Convert to main poll loop multiplier (POLL_INTERVAL_SEC is 5s)
    poll_every = max(1, round(actual_interval / 5))
    
    return poll_every, cost, budget, tier_label

OPENSKY_POLL_EVERY, OPENSKY_CREDIT_COST, OPENSKY_DAILY_BUDGET, OPENSKY_TIER_LABEL = calculate_opensky_cadence()

# ──────────────────────────────────────────────────────────────────────────────
# FlightRadar24 Configuration (NEW)
# ──────────────────────────────────────────────────────────────────────────────
FR24_API_TOKEN = os.getenv("FR24_API_TOKEN", "")
FR24_ENABLED = True  # Scraper runs without token requirement via fr24_scraper.py
FR24_BASE_URL = "https://fr24api.flightradar24.com/api/live/flight-positions/full"
FR24_POLL_EVERY = 3   # Poll FR24 every 3rd main poll (~15s)

# 9 worldwide zones covering Earth's major flight regions
# Format: "north,south,west,east" (lat/lon degrees)
FR24_ZONES = {
    "North_America_East": "85.0,15.0,-100.0,-50.0",
    "North_America_West": "85.0,15.0,-170.0,-100.0",
    "South_America":      "15.0,-60.0,-90.0,-30.0",
    "Europe":             "75.0,35.0,-15.0,40.0",
    "Middle_East_Africa_North": "35.0,5.0,10.0,60.0",
    "Africa_Central_South":     "5.0,-45.0,-20.0,55.0",
    "India_Indian_Ocean": "35.0,-10.0,60.0,100.0",
    "Asia_China":         "75.0,15.0,70.0,140.0",
    "Australia_SE_Asia":  "15.0,-45.0,90.0,175.0",
}

# Sampling & Cleanup Configuration
POLL_INTERVAL_SEC = 5          # Fetch & upsert tactical_flights every 5s
HISTORY_SAMPLE_INTERVAL_SEC = 15  # Store to history table every 15s
TACTICAL_TTL_MINUTES = 120     # Auto-delete tactical_flights after 120 min
CLEANUP_EVERY_POLLS = 24       # Run cleanup every Nth poll (~120s)
DEDUP_WINDOW_SEC = 5           # Dedup cache retention

# Rate-limit protection
LADD_POLL_EVERY = 3        # adsb.lol/ladd also rate-limited; poll every 3rd (~15s)
REGIONAL_POLL_EVERY = 2    # adsb.lol/regional covers India; poll every 2nd (~10s)

# Geographic Configuration
CENTER_LAT = 21.15
CENTER_LON = 79.09
SEARCH_RADIUS = 250  # kilometers
INDIA_GEOJSON_URL = "https://raw.githubusercontent.com/datasets/geo-countries/master/data/countries.geojson"
HEXDB_BASE_URL = "https://hexdb.io/api/v1"
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

# OpenSky geographic bounding box (India + neighbors)
# Format: [min_lat, max_lat, min_lon, max_lon]
OPENSKY_BBOX = [6.0, 38.0, 65.0, 100.0]  # Expanded for regional monitoring

# All military / government ADS-B feeds (original sources) + Regional Indian coverage
# adsb.fi is a free, open, no-auth, no-rate-limit source (same ac/lat/lon field names)
# Border zones cover the same geographic area as OPENSKY_BBOX [6-38°N, 65-100°E]
FETCH_SOURCES = [
    # ── Military / LADD feeds ──────────────────────────────────────────────
    ("adsb.lol/mil",                    "https://api.adsb.lol/v2/mil"),
    ("airplanes.live/mil",              "https://api.airplanes.live/v2/mil"),
    ("adsb.lol/ladd",                   "https://api.adsb.lol/v2/ladd"),
    ("airplanes.live/ladd",             "https://api.airplanes.live/v2/ladd"),
    # ── Regional India core (airplanes.live + adsb.lol) ───────────────────
    ("adsb.lol/regional",               "https://api.adsb.lol/v2/lat/21.15/lon/79.09/dist/1500"),
    ("airplanes.live/regional_north",   "https://api.airplanes.live/v2/point/28.61/77.20/250"),
    ("airplanes.live/regional_central", "https://api.airplanes.live/v2/point/21.15/79.09/250"),
    ("airplanes.live/regional_south",   "https://api.airplanes.live/v2/point/12.97/77.59/250"),
    ("airplanes.live/regional_east",    "https://api.airplanes.live/v2/point/22.57/88.36/250"),
    ("airplanes.live/regional_west",    "https://api.airplanes.live/v2/point/19.07/72.87/250"),
    # ── Border / Neighbour zones (covers OpenSky India bbox gaps) ─────────
    # Pakistan + NW frontier (lat=30.37, lon=69.34) — high traffic corridor
    ("airplanes.live/pakistan",         "https://api.airplanes.live/v2/point/30.37/69.34/400"),
    # Bangladesh + Northeast India (lat=23.68, lon=90.35)
    ("airplanes.live/bangladesh",       "https://api.airplanes.live/v2/point/23.68/90.35/350"),
    # Sri Lanka + Maldives corridor (lat=7.87, lon=80.77)
    ("airplanes.live/srilanka",         "https://api.airplanes.live/v2/point/7.87/80.77/350"),
    # Arabian Sea western routes (lat=18.00, lon=65.00)
    ("airplanes.live/arabian_sea",      "https://api.airplanes.live/v2/point/18.00/65.00/400"),
    # Bay of Bengal eastern routes (lat=13.00, lon=86.00)
    ("airplanes.live/bay_of_bengal",    "https://api.airplanes.live/v2/point/13.00/86.00/400"),
    # ── adsb.fi — free open data, no auth, no rate limits (same format) ───
    ("adsbfi/north",                    "https://opendata.adsb.fi/api/v3/lat/28.61/lon/77.20/dist/250"),
    ("adsbfi/central",                  "https://opendata.adsb.fi/api/v3/lat/21.15/lon/79.09/dist/250"),
    ("adsbfi/south",                    "https://opendata.adsb.fi/api/v3/lat/12.97/lon/77.59/dist/250"),
    ("adsbfi/east",                     "https://opendata.adsb.fi/api/v3/lat/22.57/lon/88.36/dist/250"),
    ("adsbfi/west",                     "https://opendata.adsb.fi/api/v3/lat/19.07/lon/72.87/dist/250"),
    # ── PLAAF VIP Fleet Targeted Sweep (adsb.lol + airplanes.live + adsb.fi) ──
    ("adsb.lol/vip_fleet",              "https://api.adsb.lol/v2/hex/7a385c,7b0b31,79c7d0,7bb038,7bb037,7bb0e1,7a385d,78042a,7a385e,780445,780448,7a385f,7a3860,780485,78048d,7803ce,780074,780075,7800c9,7800ca"),
    ("airplanes.live/vip_fleet",        "https://api.airplanes.live/v2/hex/7a385c,7b0b31,79c7d0,7bb038,7bb037,7bb0e1,7a385d,78042a,7a385e,780445,780448,7a385f,7a3860,780485,78048d,7803ce,780074,780075,7800c9,7800ca"),
]


# ═══════════════════════════════════════════════════════════════════════════════
# ANOMALY DETECTION CONFIGURATION
# ═══════════════════════════════════════════════════════════════════════════════

ANOMALY_RULES = {
    "emergency_squawk": {
        "codes": ["7700", "7500"],
        "severity": "critical",
    },
    "unauthorized_boundary_crossing": {
        "zone": "india",
        "severity": "high",
    },
    "parallel_movement": {
        "heading_stability_deg": 10,
        "duration_samples": 5,
        "severity": "medium",
    },
    "circling_pattern": {
        "heading_change_per_5s_deg": 20,
        "min_circle_radius_m": 500,
        "severity": "medium",
    },
    "unknown_operator": {
        "registered_owner_null": True,
        "reg_country_null": True,
        "severity": "medium",
    },
    "non_india_origin_to_india": {
        "origin_country_not_india": True,
        "destination_india": True,
        "severity": "high",
    },
}

# ═══════════════════════════════════════════════════════════════════════════════
# GLOBAL STATE & CACHES
# ═══════════════════════════════════════════════════════════════════════════════

session = requests.Session()
session.headers.update({"User-Agent": USER_AGENT})

india_boundary_feature = None
aircraft_enrichment_cache = {}

_WATCHLIST_CACHE = {"hex_set": set(), "callsign_set": set(), "last_updated": 0}

def refresh_watchlist_cache(cur):
    """Periodically refresh active watchlist items cache (every 30 seconds)."""
    now = time.time()
    if now - _WATCHLIST_CACHE["last_updated"] < 30:
        return
    try:
        cur.execute("SELECT LOWER(icao_hex), UPPER(callsign) FROM flight_tracking_adsb.adsb_watchlist WHERE is_active = TRUE")
        rows = cur.fetchall()
        hex_set = set()
        callsign_set = set()
        for r_hex, r_cs in rows:
            if r_hex and r_hex.strip():
                hex_set.add(r_hex.strip().upper())
            if r_cs and r_cs.strip():
                callsign_set.add(r_cs.strip().upper())
        _WATCHLIST_CACHE["hex_set"] = hex_set
        _WATCHLIST_CACHE["callsign_set"] = callsign_set
        _WATCHLIST_CACHE["last_updated"] = now
    except Exception as e:
        print(f"[{_ts()}] Error refreshing watchlist cache: {e}", flush=True)
route_cache = {}
airport_cache = {}

# Track aircraft state for anomaly detection
aircraft_state = {}  # hex → {was_inside, last_seen, heading_history, position_history, …}
dedup_cache = {}  # hash_value → {hex, count, timestamp}
last_history_write = {}  # hex → last timestamp written to history

# OpenSky response cache — holds last successful result between rate-limited polls
_opensky_cache: list = []   # list of (ac_dict, 'opensky') tuples from last successful fetch
_opensky_blocked_until: float = 0.0
_opensky_daily_requests: int = 0         # requests made today (resets at UTC midnight)
_opensky_daily_reset_date: str = ""      # YYYY-MM-DD of last reset

# FlightRadar24 response cache (NEW)
_fr24_cache: list = []           # list of (ac_dict, 'flightradar24') tuples from last sweep
_fr24_last_fetch = None          # datetime of last successful FR24 sweep
_fr24_blocked_until: float = 0.0

# ADSB response cache (staggered fetching)
_adsb_cache: dict = {}           # source_name -> list of (ac_dict, source_name) tuples


# Trajectory predictor (decoupled — running separately on GPU in backend)
predictor = None

# Database connection
_conn = None


# ═══════════════════════════════════════════════════════════════════════════════
# UTILITY FUNCTIONS
# ═══════════════════════════════════════════════════════════════════════════════

def get_conn():
    """Get or create persistent DB connection."""
    global _conn
    try:
        if _conn is None or _conn.closed:
            raise psycopg2.OperationalError
        _conn.isolation_level
    except Exception:
        _conn = psycopg2.connect(DB_URL)
    return _conn


def _ts():
    """Formatted timestamp for logging."""
    return datetime.now(timezone.utc).strftime("%H:%M:%S")


def _compute_record_hash(ac_dict):
    """Compute hash of key fields for deduplication."""
    key_fields = f"{ac_dict.get('hex')}{ac_dict.get('lat')}{ac_dict.get('lon')}{ac_dict.get('alt_baro')}{ac_dict.get('ground_speed')}"
    return hashlib.md5(key_fields.encode()).hexdigest()


# ═══════════════════════════════════════════════════════════════════════════════
# GEOPOLITICAL BORDERSurveillance & MIGRATIONS
# ═══════════════════════════════════════════════════════════════════════════════

neighbor_boundary_features = {}  # country_name -> geometry dict
neighbor_boundary_bboxes = {}    # country_name -> (min_lat, max_lat, min_lon, max_lon)

def compute_geometry_bbox(geom):
    """Compute (min_lat, max_lat, min_lon, max_lon) bounding box for GeoJSON geometry."""
    if not geom:
        return None
    coords = geom.get("coordinates", [])
    gtype = geom.get("type")
    min_lat, max_lat = 90.0, -90.0
    min_lon, max_lon = 180.0, -180.0

    def process_ring(ring):
        nonlocal min_lat, max_lat, min_lon, max_lon
        for pt in ring:
            if not pt or len(pt) < 2: continue
            lon, lat = pt[0], pt[1]
            if lat < min_lat: min_lat = lat
            if lat > max_lat: max_lat = lat
            if lon < min_lon: min_lon = lon
            if lon > max_lon: max_lon = lon

    if gtype == "Polygon":
        for ring in coords: process_ring(ring)
    elif gtype == "MultiPolygon":
        for poly in coords:
            for ring in poly: process_ring(ring)

    if min_lat > max_lat or min_lon > max_lon:
        return None
    return (min_lat, max_lat, min_lon, max_lon)

def run_migrations():
    """Run database migrations to add border tracking tables and columns if not present."""
    print(f"[{_ts()}] Running border-tracking schema migrations...", flush=True)
    try:
        conn = get_conn()
        with conn.cursor() as cur:
            # 1. Add columns to tactical_flights
            cur.execute("""
                ALTER TABLE flight_tracking_adsb.tactical_flights
                ADD COLUMN IF NOT EXISTS border_proximity_km DOUBLE PRECISION,
                ADD COLUMN IF NOT EXISTS border_zone VARCHAR(10) DEFAULT 'NONE',
                ADD COLUMN IF NOT EXISTS nearest_border_country VARCHAR(100),
                ADD COLUMN IF NOT EXISTS zone_entered_at TIMESTAMP WITH TIME ZONE,
                ADD COLUMN IF NOT EXISTS is_foreign_military BOOLEAN DEFAULT FALSE,
                ADD COLUMN IF NOT EXISTS border_closing_speed DOUBLE PRECISION,
                ADD COLUMN IF NOT EXISTS current_airspace VARCHAR(100),
                ADD COLUMN IF NOT EXISTS is_country_predicted BOOLEAN DEFAULT FALSE;
            """)
            
            # 2. Add columns to tactical_flight_history
            cur.execute("""
                ALTER TABLE flight_tracking_adsb.tactical_flight_history
                ADD COLUMN IF NOT EXISTS border_proximity_km DOUBLE PRECISION,
                ADD COLUMN IF NOT EXISTS border_zone VARCHAR(10) DEFAULT 'NONE',
                ADD COLUMN IF NOT EXISTS nearest_border_country VARCHAR(100),
                ADD COLUMN IF NOT EXISTS zone_entered_at TIMESTAMP WITH TIME ZONE,
                ADD COLUMN IF NOT EXISTS is_foreign_military BOOLEAN DEFAULT FALSE,
                ADD COLUMN IF NOT EXISTS border_closing_speed DOUBLE PRECISION,
                ADD COLUMN IF NOT EXISTS current_airspace VARCHAR(100),
                ADD COLUMN IF NOT EXISTS is_country_predicted BOOLEAN DEFAULT FALSE;
            """)
            
            # 2b. MIL-001/002/003: registry provenance + per-aircraft sortie state
            cur.execute("""
                ALTER TABLE flight_tracking_adsb.classification_master_aircraft_registry
                ADD COLUMN IF NOT EXISTS category_source TEXT,
                ADD COLUMN IF NOT EXISTS category_updated_at TIMESTAMP WITH TIME ZONE;
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS flight_tracking_adsb.mil_track_state (
                    hex TEXT PRIMARY KEY,
                    state JSONB NOT NULL,
                    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
                );
            """)

            # 2c. per-user watchlist ownership + on-task history (shared with the API's init_watchlist_db)
            if watchlist_schema:
                cur.execute("CREATE TABLE IF NOT EXISTS flight_tracking_adsb.adsb_watchlist (id SERIAL PRIMARY KEY, icao_hex VARCHAR(20), callsign VARCHAR(30), category VARCHAR(150) DEFAULT 'Commercial', sub_category VARCHAR(255) DEFAULT 'Passenger', aircraft_type VARCHAR(150), country VARCHAR(100), notes TEXT, added_by VARCHAR(100) DEFAULT 'System', is_active BOOLEAN DEFAULT TRUE, created_at TIMESTAMPTZ DEFAULT NOW())")
                watchlist_schema.apply_sync(cur)

            # 2d. user-specific zone alert rules + per-rule aircraft state
            if zone_alerts_schema:
                zone_alerts_schema.apply_sync(cur)
            if user_areas_schema and zone_alerts_schema:        # user-drawn/imported areas + per-user AIR-001 airports
                user_areas_schema.apply_sync(cur)
            if emg:                                             # hijack (7500) episodes + their observations
                emg.apply_sync(cur)
            if flight_summary:                                  # per-day roll-up the Statistics page reads
                flight_summary.apply_sync(cur)

            # 2f. area visits (who was in which country): fast lookup for the area search
            if area_tracker:
                area_tracker.apply_sync(cur)

            # 2e. per-user alert configuration (subscriptions, channels, extra e-mails, custom-rule owners)
            if alert_config_schema:
                alert_config_schema.apply_sync(cur)

            # 3. Create border_zone_events table
            cur.execute("""
                CREATE TABLE IF NOT EXISTS flight_tracking_adsb.border_zone_events (
                    id SERIAL PRIMARY KEY,
                    hex VARCHAR(10) NOT NULL,
                    zone VARCHAR(10) NOT NULL,
                    distance_km DOUBLE PRECISION NOT NULL,
                    entered_at TIMESTAMP WITH TIME ZONE NOT NULL,
                    exited_at TIMESTAMP WITH TIME ZONE,
                    resolved_by VARCHAR(50),
                    resolution_notes TEXT,
                    status VARCHAR(20) DEFAULT 'OPEN'
                );
            """)
            
            # 4. Create indices for border_zone_events
            cur.execute("CREATE INDEX IF NOT EXISTS idx_border_events_hex ON flight_tracking_adsb.border_zone_events(hex);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_border_events_status ON flight_tracking_adsb.border_zone_events(status);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_border_events_zone ON flight_tracking_adsb.border_zone_events(zone);")
            
            # 5. Create index on master_airport_locations coordinates for proximity search
            cur.execute("CREATE INDEX IF NOT EXISTS idx_mal_coords ON flight_tracking_adsb.master_airport_locations(latitude_deg, longitude_deg);")
            
            # 6. Recreate public.tactical_flights view dynamically to expose the new columns
            cur.execute("CREATE OR REPLACE VIEW public.tactical_flights AS SELECT * FROM flight_tracking_adsb.tactical_flights;")

            # 7. Diode consumer idempotency log (tracks ingested JSON batch IDs)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS flight_tracking_adsb.diode_ingest_log (
                    batch_id TEXT PRIMARY KEY,
                    feed_type VARCHAR(64) NOT NULL,
                    filename TEXT,
                    collected_at TIMESTAMPTZ,
                    record_count INTEGER NOT NULL DEFAULT 0,
                    processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS idx_diode_ingest_log_processed ON flight_tracking_adsb.diode_ingest_log(processed_at DESC);")

            conn.commit()
            print(f"[{_ts()}] Database migrations applied successfully.", flush=True)
    except Exception as e:
        print(f"[{_ts()}] Error during schema migration: {e}", flush=True)

def _parse_boundary_features(features):
    """Extract India + neighbor geometries from GeoJSON features."""
    global india_boundary_feature
    neighbors_set = {"Pakistan", "China", "Nepal", "Bhutan", "Bangladesh", "Myanmar", "Sri Lanka", "Iran", "Turkey"}
    for feat in features:
        p = feat.get("properties", {})
        name = p.get("ADMIN") or p.get("name") or p.get("n")
        if name == "India" or p.get("ISO_A3") == "IND" or p.get("ISO3166_1_Alpha_3") == "IND":
            india_boundary_feature = feat
        elif name in neighbors_set:
            geom = feat.get("geometry", {})
            neighbor_boundary_features[name] = geom
            neighbor_boundary_bboxes[name] = compute_geometry_bbox(geom)


def load_india_boundary():
    """Load India geopolitical boundary and neighboring countries (local fallback when offline)."""
    global india_boundary_feature, neighbor_boundary_features, neighbor_boundary_bboxes
    if india_boundary_feature is not None:
        return india_boundary_feature

    offline = os.getenv("ADSB_DIODE_OFFLINE", "false").strip().lower() in ("1", "true", "yes", "on")
    local_geo = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "geo", "world_countries.geojson"))

    if not offline:
        try:
            print(f"[{_ts()}] Fetching geopolitical boundary data from {INDIA_GEOJSON_URL}...", flush=True)
            resp = session.get(INDIA_GEOJSON_URL, timeout=3)
            resp.raise_for_status()
            _parse_boundary_features(resp.json().get("features", []))
            if india_boundary_feature is not None:
                print(f"[{_ts()}] Boundaries loaded successfully. India + {len(neighbor_boundary_features)} neighboring countries cached.", flush=True)
                return india_boundary_feature
        except Exception as e:
            print(f"[{_ts()}] Warning: Online boundary fetch failed ({e}); checking local GeoJSON fallback...", flush=True)

    try:
        if os.path.exists(local_geo):
            with open(local_geo, "r", encoding="utf-8") as fh:
                _parse_boundary_features(json.load(fh).get("features", []))
            if india_boundary_feature is not None:
                print(f"[{_ts()}] Boundaries loaded from local GeoJSON ({len(neighbor_boundary_features)} neighbors).", flush=True)
                return india_boundary_feature
    except Exception as e:
        print(f"[{_ts()}] Warning: Could not load local geopolitical boundaries: {e}", flush=True)
    return None

def point_to_segment_distance_km(lat_p, lon_p, lat_a, lon_a, lat_b, lon_b):
    """Calculate the minimum distance in kilometers from point P to line segment AB."""
    lat_mid = (lat_a + lat_b) / 2.0
    cos_lat = math.cos(math.radians(lat_mid))
    
    # Degrees to flat Cartesian space (in km)
    px = lon_p * 111.12 * cos_lat
    py = lat_p * 111.12
    ax = lon_a * 111.12 * cos_lat
    ay = lat_a * 111.12
    bx = lon_b * 111.12 * cos_lat
    by = lat_b * 111.12
    
    abx = bx - ax
    aby = by - ay
    apx = px - ax
    apy = py - ay
    
    ab_len_sq = abx * abx + aby * aby
    if ab_len_sq == 0:
        return math.sqrt(apx*apx + apy*apy)
        
    t = (apx * abx + apy * aby) / ab_len_sq
    t = max(0.0, min(1.0, t))
    
    cx = ax + t * abx
    cy = ay + t * aby
    
    dx = px - cx
    dy = py - cy
    return math.sqrt(dx*dx + dy*dy)

def point_to_segment_closest_point(lat_p, lon_p, lat_a, lon_a, lat_b, lon_b):
    """Calculate the minimum distance and the coordinates of the closest point on segment AB."""
    lat_mid = (lat_a + lat_b) / 2.0
    cos_lat = math.cos(math.radians(lat_mid))
    
    px = lon_p * 111.12 * cos_lat
    py = lat_p * 111.12
    ax = lon_a * 111.12 * cos_lat
    ay = lat_a * 111.12
    bx = lon_b * 111.12 * cos_lat
    by = lat_b * 111.12
    
    abx = bx - ax
    aby = by - ay
    apx = px - ax
    apy = py - ay
    
    ab_len_sq = abx * abx + aby * aby
    if ab_len_sq == 0:
        return math.sqrt(apx*apx + apy*apy), lat_a, lon_a
        
    t = (apx * abx + apy * aby) / ab_len_sq
    t = max(0.0, min(1.0, t))
    
    cx = ax + t * abx
    cy = ay + t * aby
    
    dx = px - cx
    dy = py - cy
    dist = math.sqrt(dx*dx + dy*dy)
    
    closest_lon = cx / (111.12 * cos_lat) if cos_lat != 0 else cx / 111.12
    closest_lat = cy / 111.12
    
    return dist, closest_lat, closest_lon

def distance_to_geometry_boundary_km(lat, lon, geom):
    """Compute the minimum distance in kilometers from a point to a GeoJSON geometry boundary."""
    dist, _, _ = distance_and_closest_point_km(lat, lon, geom)
    return dist

def distance_and_closest_point_km(lat, lon, geom):
    """Compute the minimum distance and the coordinates of the closest point to a GeoJSON geometry boundary."""
    if not geom:
        return 999.0, 0.0, 0.0
    gtype = geom.get("type")
    coords = geom.get("coordinates", [])
    min_dist = 999.0
    best_lat, best_lon = 0.0, 0.0
    
    if gtype == "Polygon":
        for ring in coords:
            for i in range(len(ring) - 1):
                lon_a, lat_a = ring[i]
                lon_b, lat_b = ring[i+1]
                dist, clat, clon = point_to_segment_closest_point(lat, lon, lat_a, lon_a, lat_b, lon_b)
                if dist < min_dist:
                    min_dist = dist
                    best_lat, best_lon = clat, clon
    elif gtype == "MultiPolygon":
        for poly in coords:
            for ring in poly:
                for i in range(len(ring) - 1):
                    lon_a, lat_a = ring[i]
                    lon_b, lat_b = ring[i+1]
                    dist, clat, clon = point_to_segment_closest_point(lat, lon, lat_a, lon_a, lat_b, lon_b)
                    if dist < min_dist:
                        min_dist = dist
                        best_lat, best_lon = clat, clon
    return min_dist, best_lat, best_lon

def is_coastline_point(lat, lon):
    """Classify if a given boundary point lies on India's coastline (water border)."""
    # Andaman & Nicobar Islands
    if lon > 92.0 and lat < 14.0:
        return True
    # Mainland West, South, East coasts
    if lat < 23.0 and 68.0 <= lon <= 88.3:
        return True
    # Arabian Sea west of Gujarat
    if lat < 23.6 and lon < 68.5:
        return True
    return False



def _in_ring(lat, lon, ring) -> bool:
    """Point-in-polygon test using ray casting."""
    inside = False
    n = len(ring)
    for i in range(n):
        j = n - 1 if i == 0 else i - 1
        xi, yi = ring[i]
        xj, yj = ring[j]
        if ((yi > lat) != (yj > lat)) and (lon < ((xj - xi) * (lat - yi)) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
    return inside


def is_inside_country(lat, lon, geom, bbox=None) -> bool:
    """Check if coordinates are inside a neighbor country using GeoJSON geometry with fast bbox check."""
    if not geom:
        return False
    if bbox is not None:
        min_lat, max_lat, min_lon, max_lon = bbox
        if not (min_lat <= lat <= max_lat and min_lon <= lon <= max_lon):
            return False
    gtype = geom.get("type")
    coords = geom.get("coordinates", [])
    if gtype == "Polygon":
        return _in_ring(lat, lon, coords[0]) and all(not _in_ring(lat, lon, h) for h in coords[1:])
    if gtype == "MultiPolygon":
        return any(
            _in_ring(lat, lon, poly[0]) and all(not _in_ring(lat, lon, h) for h in poly[1:])
            for poly in coords
        )
    return False

def is_inside_india(lat, lon, feature) -> bool:
    """Check if coordinates are inside India using GeoJSON or bounding box with fast BBox pre-check."""
    # Fast Bounding Box pre-filtering (lat 6.0-37.5, lon 68.0-97.5)
    if not (6.0 <= lat <= 37.5 and 68.0 <= lon <= 97.5):
        return False
    if not feature:
        return True
    
    geom = feature.get("geometry", {})
    gtype = geom.get("type")
    coords = geom.get("coordinates", [])
    
    if gtype == "Polygon":
        return _in_ring(lat, lon, coords[0]) and all(not _in_ring(lat, lon, h) for h in coords[1:])
    if gtype == "MultiPolygon":
        return any(
            _in_ring(lat, lon, poly[0]) and all(not _in_ring(lat, lon, h) for h in poly[1:])
            for poly in coords
        )
    return True


def _haversine_m(lat1, lon1, lat2, lon2) -> float:
    """Calculate distance in meters between two coordinates."""
    R = 6_371_000
    φ1, φ2 = math.radians(lat1), math.radians(lat2)
    dφ = math.radians(lat2 - lat1)
    dλ = math.radians(lon2 - lon1)
    a = math.sin(dφ/2)**2 + math.cos(φ1)*math.cos(φ2)*math.sin(dλ/2)**2
    c = 2 * math.asin(math.sqrt(a))
    return R * c


def is_near_center(lat, lon) -> bool:
    """Check if coordinates are within search radius of center."""
    return _haversine_m(CENTER_LAT, CENTER_LON, lat, lon) <= (SEARCH_RADIUS * 1000)


# ═══════════════════════════════════════════════════════════════════════════════
# DEDUPLICATION LOGIC
# ═══════════════════════════════════════════════════════════════════════════════

def check_and_register_dedup(record) -> bool:
    """
    Check if record is a duplicate and register it in dedup cache.
    Returns True if unique, False if duplicate.
    """
    h = _compute_record_hash(record)
    now = datetime.now(timezone.utc)
    
    if h in dedup_cache:
        cache_entry = dedup_cache[h]
        if (now - cache_entry["timestamp"]).total_seconds() < DEDUP_WINDOW_SEC:
            cache_entry["count"] += 1
            record["duplicate_count"] = cache_entry["count"]
            return False  # Duplicate
        else:
            del dedup_cache[h]  # Expired, treat as new
    
    dedup_cache[h] = {
        "hex": record.get("hex"),
        "count": 1,
        "timestamp": now,
    }
    record["duplicate_count"] = 1
    return True  # Unique


# ═══════════════════════════════════════════════════════════════════════════════
# DATA SOURCE FETCHING - PARALLEL
# ═══════════════════════════════════════════════════════════════════════════════

def fetch_adsb_sources(poll_count: int = 0):
    """
    Fetch ADSB aircraft positions using scrapers/adsb_scraper.py (32-point global sweep via api.adsb.lol).
    """
    global _adsb_cache
    
    if poll_count % 6 == 0 or not _adsb_cache:
        try:
            from scrapers.adsb_scraper import fetch_adsb_exchange_flights
            adsb_map = {}
            abort = {'active': True}
            loop = asyncio.new_event_loop()
            loop.run_until_complete(fetch_adsb_exchange_flights(adsb_map, abort))
            loop.close()

            results = []
            for hex_code, f in adsb_map.items():
                ac_dict = {
                    "hex": f.get("icao_hex", "").upper(),
                    "callsign": f.get("callsign"),
                    "registration": f.get("registration"),
                    "aircraft_type": f.get("aircraft_code", "unknown"),
                    "lat": f.get("lat"),
                    "lon": f.get("lng"),
                    "alt_baro": str(f.get("altitude")) if f.get("altitude") is not None else None,
                    "alt_geom": f.get("altitude"),
                    "ground_speed": f.get("speed"),
                    "heading": f.get("heading"),
                    "vertical_rate": f.get("vertical_speed"),
                    "squawk": f.get("squawk"),
                    "category": f.get("classification"),
                    "db_flags": 1 if f.get("classification") == "Military" else 0,
                    # provenance for MIL-001/002/003: the feed's own flag, not the scraper's heuristic label
                    "feed_mil_flag": bool(f.get("feed_mil_flag")),
                    "on_ground": f.get("on_ground"),
                }
                if ac_dict["lat"] is not None and ac_dict["lon"] is not None and ac_dict["hex"]:
                    results.append((ac_dict, "ADSB"))
            
            _adsb_cache = {"ADSB_SWEEP": results}
            print(f"[{_ts()}] 📡 ADSB-X 32-point sweep complete: {len(results):,} live flights fetched!", flush=True)
        except Exception as e:
            print(f"[{_ts()}] ❌ ADSB-X scraper error: {e}", flush=True)
        
    all_aircraft = []
    if isinstance(_adsb_cache, dict):
        for ac_list in _adsb_cache.values():
            all_aircraft.extend(ac_list)
    return all_aircraft




def _opensky_seconds_to_midnight_utc() -> float:
    """Return seconds remaining until next UTC midnight (when OpenSky daily limit resets)."""
    now = datetime.now(timezone.utc)
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=1, second=0, microsecond=0)
    return (tomorrow - now).total_seconds()


_current_opensky_proxy = None

def get_working_opensky_proxy(force_refresh=False):
    global _current_opensky_proxy
    if _current_opensky_proxy and not force_refresh:
        return _current_opensky_proxy

    env_proxy = os.getenv("OPENSKY_PROXY", "").strip()
    if env_proxy:
        _current_opensky_proxy = env_proxy
        return env_proxy

    # Free public proxy lists (api.proxyscrape.com) were used here as a fallback. Removed: strangers run them
    # and can read or change the traffic (plan 15 §5). Without OPENSKY_PROXY, OpenSky is reached through the
    # crawler's egress gateway (HTTPS_PROXY, honoured by requests).
    _ = force_refresh
    return None


def fetch_opensky_api(force: bool = False):
    """
    Fetch from OpenSky API with authentication.
    Returns list of (aircraft_dict, 'opensky') tuples.

    Rate limit strategy:
    - Registered users: 1,000 requests/day. At 90s cadence → 960 req/day (safe).
    - On 429: back off until next UTC midnight (when daily quota resets) + 60s grace.
    - Daily counter resets at UTC midnight automatically.
    - Uses module-level _opensky_cache so skipped polls still serve last good data.
    """
    global _opensky_cache, _opensky_blocked_until, _opensky_daily_requests, _opensky_daily_reset_date

    if not OPENSKY_ENABLED:
        return []

    # Reset daily counter at UTC midnight
    today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if today_utc != _opensky_daily_reset_date:
        _opensky_daily_requests = 0
        _opensky_daily_reset_date = today_utc
        # Also clear any midnight-based block — quota is fresh
        if _opensky_blocked_until > 0:
            _opensky_blocked_until = 0.0
            print(f"[{_ts()}] OpenSky: UTC midnight reset — daily quota refreshed, resuming polls", flush=True)

    if not force:
        # Caller decided not to call OpenSky this poll — return cached data
        return _opensky_cache

    if time.time() < _opensky_blocked_until:
        # Currently in backoff period — return cached data without logging spam
        return _opensky_cache

    # Safety guard: if we've hit 950+ requests today, stop until midnight
    if _opensky_daily_requests >= 950:
        secs = _opensky_seconds_to_midnight_utc()
        _opensky_blocked_until = time.time() + secs
        print(f"[{_ts()}] OpenSky: daily budget nearly exhausted ({_opensky_daily_requests} req) — pausing until UTC midnight ({secs/3600:.1f}h)", flush=True)
        return _opensky_cache

    raw_ac = []
    try:
        params = {
            "lamin": OPENSKY_BBOX[0],
            "lamax": OPENSKY_BBOX[1],
            "lomin": OPENSKY_BBOX[2],
            "lomax": OPENSKY_BBOX[3],
        }

        # Use authentication if credentials are available (higher rate limits)
        auth = (OPENSKY_USERNAME, OPENSKY_PASSWORD) if OPENSKY_AUTHENTICATED else None
        
        # Get active proxy
        active_proxy = get_working_opensky_proxy()
        proxies = {"http": active_proxy, "https": active_proxy} if active_proxy else None
        
        try:
            resp = session.get(OPENSKY_BASE_URL, params=params, auth=auth, proxies=proxies, timeout=15)
        except Exception as conn_err:
            print(f"[{_ts()}] OpenSky connection via proxy {active_proxy} failed: {conn_err}. Attempting proxy rotation...", flush=True)
            active_proxy = get_working_opensky_proxy(force_refresh=True)
            proxies = {"http": active_proxy, "https": active_proxy} if active_proxy else None
            resp = session.get(OPENSKY_BASE_URL, params=params, auth=auth, proxies=proxies, timeout=15)

        if resp.status_code == 429:
            print(f"[{_ts()}] OpenSky returned 429 on proxy {active_proxy}. Rotating proxy and retrying...", flush=True)
            active_proxy = get_working_opensky_proxy(force_refresh=True)
            if active_proxy:
                proxies = {"http": active_proxy, "https": active_proxy}
                resp = session.get(OPENSKY_BASE_URL, params=params, auth=auth, proxies=proxies, timeout=15)

        if resp.status_code == 429:
            # Cap backoff at next UTC midnight + 60s grace (quota resets then)
            secs_to_midnight = _opensky_seconds_to_midnight_utc()
            server_retry = int(resp.headers.get("X-Rate-Limit-Retry-After-Seconds", 300))
            # Use whichever is smaller: server hint or time-to-midnight
            backoff = min(server_retry, secs_to_midnight + 60)
            _opensky_blocked_until = time.time() + backoff
            retry_at = datetime.now(timezone.utc) + timedelta(seconds=backoff)
            print(
                f"[{_ts()}] OpenSky rate limited (429) after proxy rotation. "
                f"Backing off {backoff/3600:.1f}h until {retry_at.strftime('%H:%M UTC')}",
                flush=True
            )
            return _opensky_cache

        resp.raise_for_status()
        _opensky_daily_requests += 1
        data = resp.json()

        # OpenSky state vector schema:
        # [icao24, callsign, origin_country, time_position, last_contact,
        #  lon(5), lat(6), baro_altitude(7), on_ground(8), velocity(9), true_track(10),
        #  vertical_rate(11), sensors(12), geo_altitude(13), squawk(14), spi(15),
        #  position_source(16), category(17)]

        states = data.get("states", [])
        for state in states:
            if not state or len(state) < 11:
                continue

            icao24, callsign, origin_country, time_position, last_contact, lon, lat, \
            baro_altitude, on_ground, velocity, true_track = state[:11]

            if lat is None or lon is None:
                continue

            hex_code = icao24.upper() if icao24 else None
            if not hex_code:
                continue

            alt_baro_ft = baro_altitude * 3.28084 if baro_altitude is not None else None
            geo_alt_m   = state[13] if len(state) > 13 else None
            alt_geom_ft = geo_alt_m * 3.28084 if geo_alt_m is not None else None

            ac = {
                "hex": hex_code,
                "callsign": (callsign or "").strip() or None,
                "lat": lat,
                "lon": lon,
                "alt_baro": alt_baro_ft,
                "alt_geom": alt_geom_ft,
                "ground_speed": velocity * 1.94384 if velocity is not None else 0,
                "heading": true_track if true_track is not None else 0,
                "vertical_rate": (state[11] * 196.85 if len(state) > 11 and state[11] is not None else 0),
                "on_ground": on_ground,
                "origin_country": origin_country,
                "squawk": state[14] if len(state) > 14 else None,
                "category": state[17] if len(state) > 17 else None,
            }
            raw_ac.append((ac, "opensky"))

        if raw_ac:
            _opensky_cache = raw_ac
            print(f"[{_ts()}] OpenSky: fetched {len(raw_ac)} aircraft (req #{_opensky_daily_requests}/960 today) → cache updated", flush=True)
        else:
            print(f"[{_ts()}] OpenSky: empty response — keeping previous {len(_opensky_cache)} cached aircraft", flush=True)

    except Exception as e:
        print(f"[{_ts()}] OpenSky Fetch error: {e} — serving {len(_opensky_cache)} cached aircraft", flush=True)

    return _opensky_cache


# ═══════════════════════════════════════════════════════════════════════════════
# FlightRadar24 Worldwide Fetching — PARALLEL
# ═══════════════════════════════════════════════════════════════════════════════

def _fetch_fr24_zone(zone_name: str, bounds: str, headers: dict) -> list:
    """Fetch a single FR24 zone. Returns list of (ac_dict, 'flightradar24') tuples.
    Uses its own session per call to be thread-safe."""
    import requests as _req
    zone_session = _req.Session()
    zone_session.headers.update(headers)
    try:
        resp = zone_session.get(FR24_BASE_URL, params={"bounds": bounds}, timeout=20)
        if resp.status_code == 401:
            raise RuntimeError("FR24_AUTH_FAIL")
        if resp.status_code == 402:
            raise RuntimeError("FR24_PAYMENT_REQUIRED")
        if resp.status_code == 429:
            raise RuntimeError(f"FR24_RATE_LIMIT [{zone_name}]")
        if resp.status_code != 200:
            print(f"[{_ts()}] ⚠️  FR24 [{zone_name}] HTTP {resp.status_code}", flush=True)
            return []

        flights = resp.json().get("data", [])
        results = []
        for flight in flights:
            hex_code = (flight.get("hex") or "").strip().upper()
            if not hex_code:
                continue
            lat = flight.get("lat")
            lon = flight.get("lon")
            if lat is None or lon is None:
                continue
            eta_raw = flight.get("eta")
            try:
                eta_parsed = datetime.fromisoformat(eta_raw.replace("Z", "+00:00")) if eta_raw else None
            except (ValueError, AttributeError):
                eta_parsed = None
            ac = {
                "hex":                    hex_code,
                "callsign":               (flight.get("callsign") or "").strip() or None,
                "registration":           flight.get("reg"),
                "aircraft_type":          flight.get("type"),
                "lat":                    lat,
                "lon":                    lon,
                "alt_baro":               flight.get("alt"),
                "ground_speed":           flight.get("gspeed"),
                "vertical_rate":          flight.get("vspeed"),
                "heading":                flight.get("track"),
                "squawk":                 str(flight.get("squawk")) if flight.get("squawk") else None,
                "origin_airport_iata":    flight.get("orig_iata"),
                "origin_airport_icao":    flight.get("orig_icao"),
                "destination_airport_iata": flight.get("dest_iata"),
                "destination_airport_icao": flight.get("dest_icao"),
                "fr24_id":                flight.get("fr24_id"),
                "flight_number":          flight.get("flight"),
                "painted_as":             flight.get("painted_as"),
                "operating_as":           flight.get("operating_as"),
                "eta":                    eta_parsed,
                "source":                 "flightradar24",
                "last_seen_source":       "flightradar24",
            }
            results.append((ac, "flightradar24"))
        print(f"[{_ts()}] ✈️  FR24 [{zone_name}]: {len(results)} aircraft", flush=True)
        return results
    except RuntimeError:
        raise
    except Exception as e:
        print(f"[{_ts()}] ❌ FR24 fetch error [{zone_name}]: {e}", flush=True)
        return []
    finally:
        zone_session.close()


# ═══════════════════════════════════════════════════════════════════════════════
# FlightRadar24 Worldwide Fetching — PARALLEL
# ═══════════════════════════════════════════════════════════════════════════════

def fetch_fr24_worldwide(force: bool = False):
    """
    Fetch live flight positions from FlightRadar24 data-cloud feed using scrapers/fr24_scraper.py.
    No API token required!
    """
    global _fr24_cache, _fr24_last_fetch

    if not force and _fr24_cache:
        return _fr24_cache

    try:
        from scrapers.fr24_scraper import FR24_ZONES, fetch_zones_batch
        all_map = {}
        abort = {'active': True}

        loop = asyncio.new_event_loop()
        loop.run_until_complete(fetch_zones_batch(FR24_ZONES, all_map, abort))
        loop.close()

        raw_ac = []
        for hex_code, f in all_map.items():
            ac_dict = {
                "hex": f.get("icao_hex", "").upper(),
                "callsign": f.get("callsign"),
                "registration": f.get("registration"),
                "aircraft_type": f.get("aircraft_code", "unknown"),
                "lat": f.get("lat"),
                "lon": f.get("lng"),
                "alt_baro": str(f.get("altitude")) if f.get("altitude") is not None else None,
                "alt_geom": f.get("altitude"),
                "ground_speed": f.get("speed"),
                "heading": f.get("heading"),
                "vertical_rate": f.get("vertical_speed"),
                "squawk": f.get("squawk"),
                "flight_number": f.get("flight_number"),
                "fr24_id": f.get("fr24_id"),
                "operating_as": f.get("airline_name"),
                "registered_owner": f.get("airline_name"),
                "aircraft_model": f.get("aircraft_model"),
                "reg_country": f.get("reg_country"),
                "country_code": f.get("country_code"),
                "origin_airport_iata": f.get("origin"),
                "destination_airport_iata": f.get("destination"),
                "origin_airport_name": f.get("origin_name"),
                "destination_airport_name": f.get("destination_name"),
                "origin_country_code": f.get("origin_country_code"),
                "destination_country_code": f.get("destination_country_code"),
                "category": f.get("classification"),
                "aircraft_category": f.get("classification"),
                "aircraft_subcategory": f.get("sub_category"),
                "is_country_predicted": False if f.get("reg_country") else True,
                "on_ground": f.get("on_ground"),
            }
            if ac_dict["lat"] is not None and ac_dict["lon"] is not None and ac_dict["hex"]:
                raw_ac.append((ac_dict, "FR24"))

        _fr24_cache = raw_ac
        _fr24_last_fetch = datetime.now(timezone.utc)
        print(f"[{_ts()}] 📊 FR24 data-cloud sweep complete: {len(raw_ac)} live flights fetched!", flush=True)
    except Exception as e:
        print(f"[{_ts()}] ❌ FR24 data-cloud scraper error: {e}", flush=True)

    return _fr24_cache


def fetch_all_sources(poll_count: int = 0):
    """Fetch from all sources: ADSB (airplanes.live) + OpenSky + FlightRadar24."""
    # OpenSky rate limits: registered users = 1,000 req/day.
    # At 90s cadence (OPENSKY_POLL_EVERY=18): 960 req/day — safely under limit.
    call_opensky = (poll_count % OPENSKY_POLL_EVERY == 0)

    # FlightRadar24: worldwide sweep every ~60s (same cadence as OpenSky)
    call_fr24 = (poll_count % FR24_POLL_EVERY == 0)

    # Fetch ADSB sources (staggered or 32-point sweep)
    adsb_ac = fetch_adsb_sources(poll_count=poll_count)

    # FlightRadar24: worldwide sweep across all 24 zones
    fr24_ac = fetch_fr24_worldwide(force=call_fr24)

    # OpenSky: pass force=True only on the designated poll
    opensky_ac = fetch_opensky_api(force=call_opensky)

    # Merge with priority: FR24 > ADSB > OpenSky (FR24 takes precedence when present)
    seen = set()
    merged_ac = []

    for ac, source in fr24_ac + adsb_ac + opensky_ac:
        hex_code = (ac.get("hex") or "").strip().upper()
        if hex_code and hex_code not in seen:
            seen.add(hex_code)
            merged_ac.append((ac, source))

    return merged_ac




# ═══════════════════════════════════════════════════════════════════════════════
# AIRCRAFT ENRICHMENT (HEXDB & ROUTE LOOKUP)
# ═══════════════════════════════════════════════════════════════════════════════

def enrich_aircraft(ac_dict, source_name):
    """Enrich aircraft data with metadata from local Master Registry cache."""
    hex_code = (ac_dict.get("hex") or "").strip().upper()
    if not hex_code:
        ac_dict["last_seen_source"] = source_name
        return
    
    # Check memory cache first
    if hex_code in aircraft_enrichment_cache:
        enrich = aircraft_enrichment_cache[hex_code]
        ac_dict.update(enrich)
        ac_dict["last_seen_source"] = source_name
        return
    
    # Check master registry cache
    if hex_code in _registry_cache:
        info = _registry_cache[hex_code]
        enrich = {
            "registration": info.get("reg"),
            "aircraft_type": info.get("typecode") or info.get("model"),
            "icao_type_code": info.get("typecode"),
            "aircraft_model": info.get("model"),
            "manufacturer": info.get("manufacturer"),
            "registered_owner": info.get("owner"),
            "operator_code": info.get("operator"),
            "reg_country": info.get("country"),
        }
        enrich = {k: v for k, v in enrich.items() if v is not None and str(v).strip() != ""}
        aircraft_enrichment_cache[hex_code] = enrich
        ac_dict.update(enrich)
    
    ac_dict["last_seen_source"] = source_name



# ── rules_config-driven severity / enablement (falls back to the old literals) ──
def _severity_for(anomaly_type, rule_code=None, default="medium"):
    """Severity from flight_tracking_adsb.rules_config (Rule Builder); `default` if rules is unavailable."""
    if rules is None:
        return default
    try:
        return rules.resolve_severity(anomaly_type, rule_code, default=default)
    except Exception:
        return default


def _rule_on(anomaly_type, rule_code=None):
    """False only when rules_config has a matching row that is disabled."""
    if rules is None:
        return True
    try:
        return rules.rule_enabled(anomaly_type, rule_code)
    except Exception:
        return True


_RULES_REFRESH_SECS = 60
_rules_last_refresh = 0.0
_rules_last_error = None


_airbase_last_load = -1e9


def refresh_rules_cache(force=False):
    """Load/refresh rules_config into rules' cache at most every 60 s. Never raises; logs a failure once."""
    global _rules_last_refresh, _rules_last_error
    if rules is None or not hasattr(rules, "load_rules_from_db_sync"):
        return False
    now_m = time.monotonic()
    if not force and _rules_last_refresh and now_m - _rules_last_refresh < _RULES_REFRESH_SECS:
        return False
    _rules_last_refresh = now_m
    try:
        conn = get_conn()
        with conn.cursor() as cur:
            ok = rules.load_rules_from_db_sync(cur)
            # AIR-001 needs the airbase list in THIS process (every 10 min is plenty: it rarely changes)
            global _airbase_last_load
            if hasattr(rules, "update_airbase_cache_sync") and (force or time.monotonic() - _airbase_last_load > 600):
                if rules.update_airbase_cache_sync(cur):
                    _airbase_last_load = time.monotonic()
        conn.commit()
        if ok:
            _rules_last_error = None
        elif _rules_last_error != "empty":
            _rules_last_error = "empty"
            print(f"[{_ts()}] rules_config not loaded; using built-in severities", flush=True)
        return ok
    except Exception as e:
        if _rules_last_error != str(e):
            _rules_last_error = str(e)
            print(f"[{_ts()}] rules_config refresh failed: {e}", flush=True)
        try:
            get_conn().rollback()
        except Exception:
            pass
        return False


# ═══════════════════════════════════════════════════════════════════════════════
# ANOMALY DETECTION
# ═══════════════════════════════════════════════════════════════════════════════

# Identity gates shared by every identity-dependent rule (same policy as MIL-001/002/003): an alert may rest
# only on a category/country that came from the data source, a stage-1 registry match or an operator.
# Predicted, inferred and unknown identities never raise one.
def _trusted_foreign(record):
    """Trusted registration country that is not India, else None."""
    c = trusted_country(record)
    return c if c and c.strip().lower() not in ("india", "in", "ind") else None


_STRATEGIC_TYPES = {  # ICAO type codes of the strategic bomber / airlift / tanker types RULE-018 watches
    "B52", "B1", "B2", "TU95", "T95", "TU160", "T160", "TU22", "H6", "C17", "IL76", "I76",
    "A124", "K35R", "KC10", "IL78", "I78",
}
_INCURSION_WINDOW = timedelta(hours=24)


def _route_is_authoritative(record):
    """origin/destination came from the data source (FR24 route / hexdb), not from the nearest-airport guess."""
    h = (record.get("hex") or "").strip().upper()
    return bool(record.get("origin_airport_iata") and record.get("destination_airport_iata")) or h in _hexdb_route_resolved


def _incursion_count(previous_state, now=None):
    """Entries into India by this aircraft inside the rolling 24 h window, counting a transition happening now."""
    now = now or datetime.now(timezone.utc)
    first = (previous_state or {}).get("incursion_first_at")
    if not first or now - first > _INCURSION_WINDOW:
        return 1
    return (previous_state.get("incursion_count") or 0) + 1


def detect_anomalies(record, previous_state=None):
    """Detect anomalies based on rules."""
    anomalies = []

    # Emergency squawk: exempt from the India exclusion below -- evaluated for every
    # aircraft except Indian ones, regardless of position or route.
    squawk = record.get("squawk", "")
    # Normally rules.eval_emergency_squawk_rule (write_flights) records emergencies with per-code
    # types; this local check is only the fallback when the rules module failed to import, so the
    # same emergency is never written (and emailed) twice under two anomaly types.
    if rules is None and not is_indian_aircraft(record) and squawk in ANOMALY_RULES["emergency_squawk"]["codes"]:
        anomalies.append({
            "hex": record.get("hex"),
            "callsign": record.get("callsign"),
            "registration": record.get("registration"),
            "aircraft_type": record.get("aircraft_type"),
            "manufacturer": record.get("manufacturer"),
            "reg_country": record.get("reg_country"),
            "anomaly_type": "emergency_squawk",
            "severity_level": _severity_for("emergency_squawk", "RULE-001", default="critical"),
            "description": f"Emergency squawk {squawk} detected",
            "detected_lat": record.get("lat"),
            "detected_lon": record.get("lon"),
            "in_india_airspace": record.get("in_inner_zone", False),
            "heading": record.get("heading"),
            "ground_speed": record.get("ground_speed"),
            "vertical_rate": record.get("vertical_rate"),
            "altitude_ft": record.get("alt_geom"),
            "rule_triggered": "emergency_squawk",
            "rule_parameters": {"squawk_code": squawk},
            "source_api": record.get("last_seen_source", "unknown"),
        })
    
    if should_exclude_flight_from_rules(record):
        return [a for a in anomalies if _rule_on(a["anomaly_type"])]

    # Boundary crossing (NEVER for India; CRITICAL if both country and type known, MEDIUM if either unknown)
    in_india = record.get("in_inner_zone", False)
    if in_india and previous_state and not previous_state.get("in_inner_zone", False):
        reg_c = (record.get("reg_country") or record.get("country") or "").lower().strip()
        if previous_state and not reg_c:
            reg_c = (previous_state.get("reg_country") or previous_state.get("country") or "").lower().strip()
        ac_type = (record.get("aircraft_type") or "").lower().strip()
        
        is_ind = is_indian_aircraft(record) or (previous_state and is_indian_aircraft(previous_state))

        # Foreign military crossing: needs a TRUSTED military category and a TRUSTED non-Indian country.
        # (It used to alert at MEDIUM on a predicted country / guessed category.)
        if not is_ind and trusted_military(record) and _trusted_foreign(record):
            sev = "critical"

            desc_text = f"Foreign military flight ({record.get('reg_country') or 'Unknown'}, {record.get('aircraft_type') or 'Military'}) unauthorized boundary crossing detected"
            anomalies.append({
                "hex": record.get("hex"),
                "callsign": record.get("callsign"),
                "registration": record.get("registration"),
                "aircraft_type": record.get("aircraft_type"),
                "manufacturer": record.get("manufacturer"),
                "reg_country": record.get("reg_country"),
                "anomaly_type": "boundary_violation",
                "severity_level": _severity_for("boundary_violation", "RULE-005", default=sev),
                "description": desc_text,
                "detected_lat": record.get("lat"),
                "detected_lon": record.get("lon"),
                "in_india_airspace": True,
                "heading": record.get("heading"),
                "ground_speed": record.get("ground_speed"),
                "rule_triggered": "unauthorized_boundary_crossing",
                "rule_parameters": {"zone": "india"},
                "source_api": record.get("last_seen_source", "unknown"),
            })

    is_indian = is_indian_aircraft(record)

    # (8.5 FOREIGN_MILITARY_GEOGRAPHIC_ALERT removed 2026-10-11: it alerted on heuristic military in
    #  monitored airspace; MIL-001/002/003 in mil_rules.py replace it.)

    # ── 9. BORDER RECONNAISSANCE PATTERN (RULE-014 → CRITICAL) ──────────────
    prox_km = record.get("border_proximity_km")
    zone = record.get("border_zone")
    if prox_km is not None and prox_km <= 50.0 and zone not in ("NONE", "OUTER", "") and not in_india and not is_indian and _trusted_foreign(record):
        if not (previous_state and previous_state.get("border_proximity_km", 999.0) <= 50.0 and previous_state.get("border_zone") not in ("NONE", "OUTER", "") and not previous_state.get("in_inner_zone", False)):
            anomalies.append({
                "hex": record.get("hex"),
                "callsign": record.get("callsign"),
                "registration": record.get("registration"),
                "aircraft_type": record.get("aircraft_type"),
                "manufacturer": record.get("manufacturer"),
                "reg_country": record.get("reg_country"),
                "anomaly_type": "border_recon",
                "severity_level": _severity_for("border_recon", "RULE-019", default="critical"),
                "description": f"Border reconnaissance pattern: non-Indian aircraft flying near border ({prox_km:.1f} km) without crossing.",
                "detected_lat": record.get("lat"),
                "detected_lon": record.get("lon"),
                "in_india_airspace": False,
                "heading": record.get("heading"),
                "ground_speed": record.get("ground_speed"),
                "vertical_rate": record.get("vertical_rate"),
                "altitude_ft": record.get("alt_geom"),
                "rule_triggered": "RULE-019",
                "rule_parameters": {"distance_km": prox_km, "zone": zone},
                "source_api": record.get("last_seen_source", "unknown"),
            })

    # ── 10. UNCORRELATED TARGET DETECTION (RULE-015 → CRITICAL) ─────────────
    # A real ICAO address with no master-registry entry and no metadata at all, seen in or near Indian
    # airspace. (The old test required reg_country to be empty, but the ingestor always writes 'Unknown',
    # so it could never fire. It makes no claim about nationality, and none is made here.)
    _h15 = (record.get("hex") or "").strip().upper()
    _near15 = in_india or record.get("border_zone", "NONE") not in ("NONE", "") or (record.get("border_proximity_km") or 999.0) <= 150.0
    if (
        valid_icao_hex(_h15) and _h15 not in _registry_cache and _near15 and not is_indian
        and not record.get("registered_owner") and not record.get("manufacturer")
        and not record.get("aircraft_model") and not record.get("registration")
    ):
        anomalies.append({
            "hex": record.get("hex"),
            "callsign": record.get("callsign"),
            "registration": record.get("registration"),
            "aircraft_type": record.get("aircraft_type"),
            "manufacturer": record.get("manufacturer"),
            "reg_country": record.get("reg_country"),
            "anomaly_type": "uncorrelated_target",
            "severity_level": _severity_for("uncorrelated_target", "RULE-015", default="critical"),
            "description": f"Uncorrelated Target: Hex {record.get('hex')} has no entry in master registry.",
            "detected_lat": record.get("lat"),
            "detected_lon": record.get("lon"),
            "in_india_airspace": in_india,
            "heading": record.get("heading"),
            "ground_speed": record.get("ground_speed"),
            "vertical_rate": record.get("vertical_rate"),
            "altitude_ft": record.get("alt_geom"),
            "rule_triggered": "RULE-015",
            "rule_parameters": {},
            "source_api": record.get("last_seen_source", "unknown"),
        })

    # ── 11. SUSPECTED MILITARY IFF DEACTIVATION (RULE-016 → CRITICAL) ───────
    if previous_state and previous_state.get("last_seen") and not is_indian:
        # Check gap in minutes
        try:
            from datetime import timezone
            dt_prev = previous_state.get("last_seen")
            gap_mins = (datetime.now(timezone.utc) - dt_prev).total_seconds() / 60.0
        except Exception:
            gap_mins = 0.0

        prev_alt = previous_state.get("alt_geom") or 0
        if gap_mins > 15.0 and prev_alt > 20000:
            # Check previously near border
            prev_prox = previous_state.get("border_proximity_km", 999.0)
            # trusted military + trusted foreign country only (callsign substrings like 'MIL' are not evidence)
            is_mil = trusted_military(record) and _trusted_foreign(record) is not None
            if prev_prox <= 50.0 and is_mil:
                anomalies.append({
                    "hex": record.get("hex"),
                    "callsign": record.get("callsign"),
                    "registration": record.get("registration"),
                    "aircraft_type": record.get("aircraft_type"),
                    "manufacturer": record.get("manufacturer"),
                    "reg_country": record.get("reg_country"),
                    "anomaly_type": "iff_deactivation",
                    "severity_level": _severity_for("iff_deactivation", "RULE-016", default="critical"),
                    "description": f"Suspected Military IFF Deactivation: Foreign military signal dropped at {prev_alt:,} ft near border.",
                    "detected_lat": record.get("lat"),
                    "detected_lon": record.get("lon"),
                    "in_india_airspace": in_india,
                    "heading": record.get("heading"),
                    "ground_speed": record.get("ground_speed"),
                    "vertical_rate": record.get("vertical_rate"),
                    "altitude_ft": record.get("alt_geom"),
                    "rule_triggered": "RULE-016",
                    "rule_parameters": {"prev_altitude": prev_alt, "gap_minutes": gap_mins},
                    "source_api": record.get("last_seen_source", "unknown"),
                })

    # ── 12. REPEAT CROSS-BORDER INCURSION (RULE-017 → CRITICAL) ─────────────
    if in_india and previous_state and not previous_state.get("in_inner_zone", False) and not is_indian and _trusted_foreign(record):
        incursion_count = _incursion_count(previous_state)
        if incursion_count >= 2:
            anomalies.append({
                "hex": record.get("hex"),
                "callsign": record.get("callsign"),
                "registration": record.get("registration"),
                "aircraft_type": record.get("aircraft_type"),
                "manufacturer": record.get("manufacturer"),
                "reg_country": record.get("reg_country"),
                "anomaly_type": "repeat_incursion",
                "severity_level": _severity_for("repeat_incursion", "RULE-017", default="critical"),
                "description": f"Repeat cross-border incursion: Foreign aircraft entered India airspace twice in rolling window.",
                "detected_lat": record.get("lat"),
                "detected_lon": record.get("lon"),
                "in_india_airspace": True,
                "heading": record.get("heading"),
                "ground_speed": record.get("ground_speed"),
                "vertical_rate": record.get("vertical_rate"),
                "altitude_ft": record.get("alt_geom"),
                "rule_triggered": "RULE-017",
                "rule_parameters": {"incursions_count": incursion_count},
                "source_api": record.get("last_seen_source", "unknown"),
            })

    # ── 13. STRATEGIC MILITARY TRANSIT (RULE-018 → CRITICAL) ────────────────
    model_upper = (record.get("aircraft_model") or "").upper()
    # ICAO type code of a strategic type AND a trusted foreign military identity. (Substring matching of
    # 'A330', 'H6', 'MT'... in the model/callsign matched ordinary airliners and unrelated callsigns.)
    _type18 = str(record.get("icao_type_code") or "").strip().upper()
    is_strategic = _type18 in _STRATEGIC_TYPES and trusted_military(record) and _trusted_foreign(record) is not None
    if in_india and not is_indian and is_strategic:
        if not (previous_state and previous_state.get("in_inner_zone", False) and is_strategic):
            anomalies.append({
                "hex": record.get("hex"),
                "callsign": record.get("callsign"),
                "registration": record.get("registration"),
                "aircraft_type": record.get("aircraft_type"),
                "manufacturer": record.get("manufacturer"),
                "reg_country": record.get("reg_country"),
                "anomaly_type": "bomber_transit",
                "severity_level": _severity_for("bomber_transit", "RULE-018", default="critical"),
                "description": f"Bomber/Transport/Refueller transit: Strategic military aircraft ({model_upper or 'Unknown'}) detected transiting Indian airspace.",
                "detected_lat": record.get("lat"),
                "detected_lon": record.get("lon"),
                "in_india_airspace": True,
                "heading": record.get("heading"),
                "ground_speed": record.get("ground_speed"),
                "vertical_rate": record.get("vertical_rate"),
                "altitude_ft": record.get("alt_geom"),
                "rule_triggered": "RULE-018",
                "rule_parameters": {"model": model_upper},
                "source_api": record.get("last_seen_source", "unknown"),
            })

    # ── 14. PROXY CORRIDOR MOVEMENT (RULE-020 → CRITICAL) ───────────────────
    orig_air = (record.get("origin_airport_icao") or "").upper()
    dest_air = (record.get("destination_airport_icao") or "").upper()
    is_proxy = orig_air.startswith('OP') and (dest_air.startswith('LT') or dest_air.startswith('UB') or dest_air.startswith('UT') or dest_air.startswith('OE'))
    if is_proxy and trusted_military(record) and _trusted_foreign(record) and _route_is_authoritative(record):
        if not (previous_state and (previous_state.get("origin_airport_icao") or "").upper().startswith('OP') and ((previous_state.get("destination_airport_icao") or "").upper().startswith('LT') or (previous_state.get("destination_airport_icao") or "").upper().startswith('UB') or (previous_state.get("destination_airport_icao") or "").upper().startswith('UT') or (previous_state.get("destination_airport_icao") or "").upper().startswith('OE'))):
            anomalies.append({
                "hex": record.get("hex"),
                "callsign": record.get("callsign"),
                "registration": record.get("registration"),
                "aircraft_type": record.get("aircraft_type"),
                "manufacturer": record.get("manufacturer"),
                "reg_country": record.get("reg_country"),
                "anomaly_type": "proxy_corridor",
                "severity_level": _severity_for("proxy_corridor", "RULE-020", default="critical"),
                "description": f"Proxy corridor movement: Aircraft routing from Pakistan ({orig_air}) toward Strategic Proxy hubs ({dest_air}).",
                "detected_lat": record.get("lat"),
                "detected_lon": record.get("lon"),
                "in_india_airspace": in_india,
                "heading": record.get("heading"),
                "ground_speed": record.get("ground_speed"),
                "vertical_rate": record.get("vertical_rate"),
                "altitude_ft": record.get("alt_geom"),
                "rule_triggered": "RULE-020",
                "rule_parameters": {"origin": orig_air, "destination": dest_air},
                "source_api": record.get("last_seen_source", "unknown"),
            })

    return [a for a in anomalies if _rule_on(a["anomaly_type"])]


def update_aircraft_state(record):
    """Update aircraft state tracking for anomaly detection."""
    hex_code = record.get("hex")
    prev = aircraft_state.get(hex_code) or {}
    now = datetime.now(timezone.utc)
    in_zone = record.get("in_inner_zone", False)
    count, first_at = prev.get("incursion_count", 0), prev.get("incursion_first_at")
    if in_zone and prev and not prev.get("in_inner_zone", False):      # outside -> inside: one more incursion
        count = _incursion_count(prev, now)
        first_at = now if count == 1 else first_at
    # Rules 016/017/020 read these from the previous state. Before, only lat/lon/zone were kept, so IFF
    # deactivation (needs altitude + border distance) and repeat incursion (needs the count) never fired.
    aircraft_state[hex_code] = {
        "hex": hex_code,
        "callsign": record.get("callsign"),
        "lat": record.get("lat"),
        "lon": record.get("lon"),
        "heading": record.get("heading"),
        "ground_speed": record.get("ground_speed"),
        "in_inner_zone": in_zone,
        "last_seen": now,
        "alt_geom": record.get("alt_geom"),
        "border_proximity_km": record.get("border_proximity_km", 999.0),
        "border_zone": record.get("border_zone", "NONE"),
        "origin_airport_icao": record.get("origin_airport_icao"),
        "destination_airport_icao": record.get("destination_airport_icao"),
        "incursion_count": count,
        "incursion_first_at": first_at,
    }


# ═══════════════════════════════════════════════════════════════════════════════
# AIRCRAFT CLASSIFICATION
# ═══════════════════════════════════════════════════════════════════════════════

_registry_cache = {}

COMMERCIAL_TYPES = {
    "A318","A319","A320","A20N","A321","A21N","A22N",
    "A332","A333","A338","A339","A342","A343","A345","A346",
    "A359","A35K","A380","A388","A306","A310","A3ST",
    "B731","B732","B733","B734","B735","B736","B737","B738","B739",
    "B37M","B38M","B39M","B3XM",
    "B741","B742","B743","B744","B748",
    "B752","B753",
    "B762","B763","B764",
    "B772","B773","B77L","B77W",
    "B788","B789","B78X",
    "B712","B721","B722","B17",
    "E170","E175","E190","E195","E290","E295","E75L","E75S",
    "E110","E120","E135","E145",
    "CRJ1","CRJ2","CRJ7","CRJ9","CRJX",
    "AT43","AT44","AT45","AT46","AT72","AT73","AT75","AT76","AT7T",
    "AT3T","AT5T","AT6T","AT8T",
    "DH8A","DH8B","DH8C","DH8D",
    "RJ1H","RJ85","RJ100","BA11",
    "MD11","MD81","MD82","MD83","MD87","MD88","MD90",
    "DC10","DC93","DC91","DC92",
    "L101","SF34","JS41","C295","SU95","BCS3",
    "F100","B712","D328","J328","E120","SW4","L410","F28",
    "B744F","B77LF","B748F",
}

AIRLINE_CALLSIGN_PREFIXES = {
    "AAL","BAW","UAE","DLH","AFR","KLM","FDX","UPS","SIA","QTR",
    "IGO","VTI","AIC","THY","ETH","EZY","RYR","WZZ","VLG","IBE",
    "AZA","TAP","SWR","AUA","LOT","CSN","CCA","CES","MAS","THA",
    "JAL","ANA","KAL","OZA","TGW","PAL","GIA","PIA","ELY","SVA",
    "QFA","ANZ","SAA","RAM","EAL","DAL","UAL","SWA","NKS","SPR",
    "JBU","ASA","HAL","FFT","GTI","CLX","MPH","CMP","AVA","TAM",
    "SXS","EIN","SKW","JZA","ENY","PDT","OPT","RPA","QXE","VRD",
    "AAY","WNA","TRS","AWI","GTX","CPZ","CJC","CAW","KAP","ASH",
    "VXP","AMX","AFL","AZN","SBI","SDM","TYA","SGQ","TBA",
    "AKJ","AXB","SEJ","LLR","ETD","ABY","FDB","JZR","GFA","OMN",
    "KNE","CPA","EVA","FIN","SAS",
}

# More ICAO airline designators (Gulf, South/South-East/East Asia, Africa, Europe, Americas, cargo). `KAC` (Kuwait
# Airways) was missing, so its aircraft - flagged military by the ADS-B feed's database - were shown as military.
# Deliberately excludes designators that air forces use (RRR, RCH, CNV, GAF, FAF, BAF, IAM, KAF, HVK, TUAF, ...).
AIRLINE_CALLSIGN_PREFIXES |= {
    "KAC", "OMA", "RJA", "MEA", "MSR", "IRA", "IRC", "IRM", "QSM", "BBC", "UBG", "NVQ", "ALK", "AFG", "KMF", "NAC",
    "BHA", "YTI", "AIQ", "AXM", "LNI", "SJY", "VJC", "HVN", "ABQ", "SEP", "CAL", "HDA", "CRK", "AAR", "APJ", "CHH",
    "CSZ", "CXA", "CSC", "CDG", "DKH", "CQH", "VOZ", "JST", "KQA", "TAR", "DAH", "RWD", "BEL", "TVS", "EXS", "TOM",
    "NAX", "NOZ", "EWG", "CFG", "EJU", "CSA", "ROT", "AEE", "AEA", "LAN", "ACA", "WJA", "ABW", "DHX", "DHK", "GEC",
    "PAC",
}

COMMERCIAL_OWNER_KEYWORDS = [
    "airlines","airways","air lines","air express","express air",
    "cargo","freight","freighter","logistics","parcel","delivery",
    "aviation ltd","aviation limited","aviation plc","aviation inc",
    "fedex","ups ","dhl ","tnt air","tnT ",
    "commercial aviation","charter air",
    "boeing 737","boeing 747","boeing 757","boeing 767","boeing 777","boeing 787",
    "airbus a320","airbus a321","airbus a330","airbus a350",
    "offshore helicopter","era helicopters","bristow helicopter",
    "chc helicopter","bond air service","babcock mcs",
    "heli-tv","heli-lausanne","heliair","helilausanne",
]

COMMERCIAL_HELICOPTER_OPERATORS = [
    "era helicopters","bristow","chc helicopter","bond air","babcock",
    "offshore","petroleum","lukoil","oil and gas","north sea",
    "heli-tv","heliair","norsk luftambulanse",
]

NON_AIRCRAFT_TYPES = {
    "GLID","SF25","VENT","DISC","NIMB","AS29","AS25","AS26","AS32","DG80",
    "DG1T","DG40","G102","G109","G115","DIMO","SKRA","SIRA","HUSK",
    "GROB","PIK2","RS12","G3","DG8T","DG60","LAK1","LAK2","LS4","LS8",
    "ASH","VELI","MT","CLON","RAF2","CDUS","MM16","MM24","MM22","MM14",
    "MM18","SPHA","CMDE","XNON","G110","GLAS","GLST","PIXX",
    "BALL","ULTA","LTA","LTAB","AIRSP","BLMP",
    "ULAC","FDCT","ECHO","NAVI","LGEZ","STML","SIMP","MCR1","MCRC",
    "C42","FK9","C162","WT9","TL20","VL3","JABS","JAB4","EV97","EUPA",
    "EFOX","FOX","RANS","C22J","BL17","AVID","PIVI","PIIV",
    "PULS","WAIIX","WTF","WACT","BOLT","COZY","VEZE","VELO","RELI",
    "PARA","GYRO","UHEL","EXEC",
    "SERV","GND","GNDV","SVEHI","OBSV",
    "RV6","RV7","RV8","RV4","RV9","RV10","RV12","RV14","RV3",
    "CH7A","CH7B","ZZZZ","UNDEFINED","DIMO","TOBA",
    "EXPL",
}

_CLS_MILITARY = {
    "F15":"Fighter",   "F16":"Fighter",   "F18":"Fighter",
    "F22":"Fighter",   "F35":"Fighter",   "F35A":"Fighter",
    "F35B":"Fighter",  "F35C":"Fighter",  "F117":"Fighter",
    "EUFI":"Fighter",  "GRIF":"Fighter",  "RFAL":"Fighter",
    "SU27":"Fighter",  "SU30":"Fighter",  "SU35":"Fighter",
    "MIG29":"Fighter", "MIG31":"Fighter", "J10":"Fighter",
    "M2000":"Fighter", "TORNA":"Fighter", "TOR":"Fighter",
    "JF17":"Fighter",  "SB39":"Fighter",  "AMX":"Fighter",
    "A10":"Fighter",   "L39":"Trainer",   "AJET":"Trainer",
    "PC21":"Trainer",  "PC7":"Trainer",   "PC9":"Trainer",
    "TEX2":"Trainer",  "T45":"Trainer",   "T6":"Trainer",
    "HAWK":"Trainer",  "L159":"Trainer",  "MB339":"Trainer",
    "MB326":"Trainer", "M339":"Trainer",  "T38":"Trainer",
    "T28":"Trainer",   "SB05":"Trainer",  "TUCA":"Trainer",
    "G115":"Trainer",  "BAE146":"Trainer","ALPHAJET":"Trainer",
    "A400":"Transport","C17":"Transport", "C130":"Transport",
    "C30J":"Transport","C27J":"Transport","C5M":"Transport",
    "C5":"Transport",  "IL76":"Transport","AN12":"Transport",
    "AN26":"Transport","AN72":"Transport","AN124":"Transport",
    "AN32":"Transport","C2":"Transport",  "V22":"Transport",
    "C160":"Transport","C30":"Transport", "CN35":"Transport",
    "L410":"Transport","AN24":"Transport","Y20":"Transport",
    "KC46":"Tanker",   "KC135":"Tanker",  "K35R":"Tanker",
    "KC10":"Tanker",   "MRTT":"Tanker",   "IL78":"Tanker",
    "P8":"ISR",        "P3":"ISR",        "E3TF":"ISR",
    "E8":"ISR",        "E7":"ISR",        "E737":"ISR",
    "RC135":"ISR",     "U2":"ISR",        "EP3":"ISR",
    "NIMROD":"ISR",    "Q9":"ISR",
    "AH64":"Helicopter","H64":"Helicopter","UH60":"Helicopter",
    "H60":"Helicopter", "CH47":"Helicopter","H47":"Helicopter",
    "CH53":"Helicopter","H53":"Helicopter", "SH60":"Helicopter",
    "MH60":"Helicopter","NH90":"Helicopter","AW101":"Helicopter",
    "EH10":"Helicopter","EC725":"Helicopter","HH60":"Helicopter",
    "AS532":"Helicopter","AS332":"Helicopter","AH1":"Helicopter",
    "OH58":"Helicopter","MI8":"Helicopter", "MI17":"Helicopter",
    "MI24":"Helicopter","MI28":"Helicopter","KA52":"Helicopter",
    "TIGR":"Helicopter","LYNX":"Helicopter","CH60":"Helicopter",
    "UH1":"Helicopter", "CH7A":"Helicopter","UH72":"Helicopter",
    "EC45":"Helicopter","EC35":"Helicopter",
    "AS50":"Helicopter","H269":"Helicopter","GAZL":"Helicopter",
    "AS65":"Helicopter","WZ9":"Helicopter","Z9":"Helicopter",
}

_CLS_PRIVATE = {
    "GLF4":"Business Jet","GLF5":"Business Jet","GLF6":"Business Jet",
    "GLF7":"Business Jet","GL5T":"Business Jet","GL7T":"Business Jet",
    "GLEX":"Business Jet","GALX":"Business Jet",
    "G450":"Business Jet","G500":"Business Jet","G550":"Business Jet",
    "G600":"Business Jet","G650":"Business Jet","G700":"Business Jet",
    "G280":"Business Jet","G150":"Business Jet",
    "CL30":"Business Jet","CL35":"Business Jet","CL60":"Business Jet","CL65":"Business Jet",
    "LJ25":"Business Jet","LJ31":"Business Jet","LJ35":"Business Jet","LJ40":"Business Jet",
    "LJ45":"Business Jet","LJ55":"Business Jet","LJ60":"Business Jet","LJ75":"Business Jet",
    "H25B":"Business Jet","ASTR":"Business Jet","WW24":"Business Jet",
    "C500":"Business Jet","C501":"Business Jet","C510":"Business Jet",
    "C525":"Business Jet","C25A":"Business Jet","C25B":"Business Jet",
    "C25C":"Business Jet","C25M":"Business Jet",
    "C550":"Business Jet","C55B":"Business Jet",
    "C560":"Business Jet","C56X":"Business Jet",
    "C650":"Business Jet","C680":"Business Jet","C68A":"Business Jet",
    "C700":"Business Jet","C750":"Business Jet","SF50":"Business Jet",
    "EA50":"Business Jet","HDBT":"Business Jet","HN700":"Business Jet",
    "FA10":"Business Jet","FA20":"Business Jet","FA50":"Business Jet",
    "FA7X":"Business Jet","FA8X":"Business Jet","F2TH":"Business Jet",
    "F900":"Business Jet","F7X":"Business Jet","FA62":"Business Jet",
    "E55P":"Business Jet","E50P":"Business Jet","E35L":"Business Jet",
    "E45X":"Business Jet","LEGA":"Business Jet","LEGC":"Business Jet",
    "LEG2":"Business Jet","E300":"Business Jet",
    "BE40":"Business Jet","BE30":"Business Jet",
    "PC24":"Business Jet","HDJT":"Business Jet",
    "SA30":"Business Jet","PRM1":"Business Jet",
    "PC12":"Turboprop","TBM7":"Turboprop","TBM8":"Turboprop",
    "TBM9":"Turboprop","TBMA":"Turboprop","P180":"Turboprop",
    "PA31":"Turboprop","PA42":"Turboprop","PA46":"Turboprop",
    "P46T":"Turboprop","BE20":"Turboprop","B190":"Turboprop",
    "BE58":"Turboprop","BE9L":"Turboprop","BE9T":"Turboprop",
    "C208":"Turboprop","C207":"Turboprop","C406":"Turboprop",
    "PC6T":"Turboprop","SW4":"Turboprop","MU2":"Turboprop",
    "DHC6":"Turboprop","AN2":"Turboprop","L410":"Turboprop",
    "C310":"Multi-Engine Piston","C421":"Multi-Engine Piston",
    "C402":"Multi-Engine Piston","C414":"Multi-Engine Piston",
    "C340":"Multi-Engine Piston","C337":"Multi-Engine Piston",
    "PA23":"Multi-Engine Piston","PA30":"Multi-Engine Piston",
    "BE55":"Multi-Engine Piston","BE95":"Multi-Engine Piston",
    "BE65":"Multi-Engine Piston","BE18":"Multi-Engine Piston",
    "PA44":"Multi-Engine Piston","BE60":"Multi-Engine Piston",
    "C425":"Multi-Engine Piston","C441":"Multi-Engine Piston",
    "C404":"Multi-Engine Piston","C411":"Multi-Engine Piston",
    "C172":"Piston","C182":"Piston","C206":"Piston","C210":"Piston",
    "C185":"Piston","C180":"Piston","C170":"Piston","C175":"Piston",
    "C177":"Piston","C152":"Piston","C150":"Piston","C140":"Piston",
    "C120":"Piston","C162":"Piston","C195":"Piston","C188":"Piston",
    "C72R":"Piston","C77R":"Piston","C82R":"Piston","C82S":"Piston",
    "C82T":"Piston","T206":"Piston","T210":"Piston","P208":"Piston",
    "PA28":"Piston","PA32":"Piston","PA34":"Piston","PA18":"Piston",
    "PA22":"Piston","PA24":"Piston","PA12":"Piston","PA20":"Piston",
    "PA25":"Piston","PA38":"Piston","PA16":"Piston","PA15":"Piston",
    "PA14":"Piston","PA11":"Piston","P28A":"Piston","P28B":"Piston",
    "P28R":"Piston","P28T":"Piston","P28U":"Piston","P32R":"Piston",
    "P06T":"Piston",
    "BE33":"Piston","BE35":"Piston","BE36":"Piston","BE24":"Piston",
    "BE23":"Piston","BE19":"Piston","BE17":"Piston","BT36":"Piston",
    "BE10":"Piston",
    "DA40":"Piston","DA42":"Piston","DA62":"Piston","DV20":"Piston",
    "SR20":"Piston","SR22":"Piston","S22T":"Piston",
    "M20P":"Piston","M20T":"Piston",
    "P68":"Piston","P51":"Piston",
    "AA5":"Piston","AA1":"Piston","NAVI":"Piston","L8":"Piston",
    "DR40":"Piston","DR10":"Piston","DR30":"Piston",
    "TB20":"Piston","J3":"Piston","J4":"Piston","J5":"Piston",
    "M7":"Piston","M4":"Piston","M5":"Piston",
    "DHC1":"Piston","DHC2":"Piston",
    "BN2P":"Piston","TRIS":"Piston","GA8":"Piston",
    "T34P":"Piston","BE76":"Piston",
    "RV6":"Piston","RV7":"Piston","RV8":"Piston","RV4":"Piston",
    "RV9":"Piston","RV10":"Piston","RV12":"Piston","RV14":"Piston",
    "RV3":"Piston","GC1":"Piston","G2CA":"Piston","G3":"Piston",
    "AC11":"Piston","AC90":"Piston","WACO":"Piston","ERCO":"Piston",
    "TAYB":"Piston","TAYD":"Piston","T18":"Piston",
    "CH7A":"Piston","CH7B":"Piston","P06T":"Piston",
    "CJ6":"Piston","DH82":"Piston","T28":"Piston",
}

_CLS_UAV = {
    "RQ4":"HALE",   "GLOB":"HALE",   "BAHA":"HALE",
    "MQ9":"MALE",   "MQ1":"MALE",    "Q9":"MALE",
    "TB2":"MALE",   "HRON":"MALE",   "MQ8":"MALE",
    "RQ7":"Tactical","FFLO":"Tactical","SQ2":"Tactical",
    "RQ11":"Tactical","PUMA":"Tactical","SCAN":"Tactical",
    "ORLAN":"Tactical","UAV":"Unknown","MUAV":"Tactical",
    "DRON":"Small",  "ZZZZ_DRONE":"Small",
}

_CLS_OTHER = {
    "B407":"Police",  "MD500":"Police", "R44":"Police",
    "R22":"Police",   "R66":"Police",   "AS50":"Police",
    "SCOU":"Police",  "H500":"Police",  "H269":"Police",
    "B06":"Police",   "A119":"Police",
    "EC35":"Air Ambulance","EC45":"Air Ambulance",
    "H145":"Air Ambulance","H135":"Air Ambulance",
    "AW169":"Air Ambulance","BK117":"Air Ambulance",
    "BK17":"Air Ambulance", "BO105":"Air Ambulance",
    "MD902":"Air Ambulance","EC13":"Air Ambulance",
    "A109":"Air Ambulance", "B412":"Air Ambulance",
    "S76":"Air Ambulance",  "EC55":"Air Ambulance",
    "EC30":"Air Ambulance", "EC20":"Air Ambulance",
    "EN28":"Air Ambulance", "EN48":"Air Ambulance",
    "A139":"Air Ambulance", "AW139":"Air Ambulance",
    "B429":"Air Ambulance",
    "AS55":"Air Ambulance", "B212":"Air Ambulance",
    "B505":"Air Ambulance", "S92":"Air Ambulance",
    "S61":"Air Ambulance",  "B105":"Air Ambulance",
    "EC25":"Air Ambulance", "UH12":"Air Ambulance",
    "C40":"Government","C37":"Government","VC25":"Government",
    "E6":"Government", "C32":"Government","C20":"Government",
    "AT802":"Firefighting","AT502":"Firefighting",
    "CL215":"Firefighting","CL415":"Firefighting","S2T":"Firefighting",
    "G164":"Agricultural", "G1":"Agricultural",
    "B350":"Utility","A139":"Utility","AW139":"Utility",
    "SC7":"Utility", "BN2T":"Utility","TRIS":"Utility",
    "DHC6":"Utility","C208":"Utility","GA8":"Utility",
    "SW4":"Utility", "P3":"Maritime Patrol",
    "P51":"Warbird","DC3":"Warbird","T6":"Warbird",
    "T28":"Warbird","DH82":"Warbird",
}

CALLSIGN_MILITARY = (
    "RRR","COBRA","DUKE","REACH","EAGLE","PETE","TOPGUN",
    "MAGNUM","VIPER","IRON","STEEL","STORM","ASCOT","ATLAS",
    "BISON","TEAL","EVAC","FORCE","SWORD","BLADE","ARROW",
    "RANGER","SHADOW","GHOST","REAPER","PREDATOR","ZEUS",
    "TRIDENT","RAPTOR","FALCON","TALON","SPEAR","STRIKE",
    "BANDIT",
    "COMBAT","WARFARE","TACTICAL","SPARTAN","WARRIOR",
)
CALLSIGN_POLICE = (
    "POLICE","NPU","NYPD","LAPD","MET","HELI","SHERIFF",
    "PATROL","CONSTAB","GUARD",
)
CALLSIGN_MEDEVAC = (
    "MEDEVAC","MEDIC","RESCUE","LIFEFLIGHT","AIRMED",
    "GUARDIAN","ANGEL","MERCY","CARE","STAT",
)

SPD_FIGHTER_MIN_KT  = 400
ALT_FIGHTER_MIN_FT  = 25000
ALT_UAV_HALE_MIN_FT = 55000
SPD_UAV_MAX_KT      = 300
SPD_BIZ_JET_MIN_KT  = 300

def _registry_merge(hex_upper: str, new: dict):
    """The registry holds case-variant duplicates of one hex; keep the operator-verified / richest row."""
    old = _registry_cache.get(hex_upper)
    if old is None:
        _registry_cache[hex_upper] = new
        return
    rank = lambda d: (bool(d.get("is_user_verified")), bool(d.get("category_source")), sum(1 for v in d.values() if v not in (None, "", False)))  # noqa: E731
    keep, other = (new, old) if rank(new) > rank(old) else (old, new)
    for k, v in other.items():
        if keep.get(k) in (None, "") and v not in (None, ""):
            keep[k] = v
    _registry_cache[hex_upper] = keep


def _load_registry_cache():
    """Load local Master Aircraft Registry cache into memory for fast zero-latency enrichment."""
    global _registry_cache
    _registry_cache.clear()
    try:
        conn = get_conn()
        with conn.cursor() as cur:
            cur.execute("SELECT icao24, registration, manufacturer, model, typecode, owner, operator, icao_aircraft_type, category, country, is_user_verified, category_source FROM flight_tracking_adsb.classification_master_aircraft_registry;")
            rows = cur.fetchall()
            for r in rows:
                if r[0]:
                    _registry_merge(r[0].strip().upper(), {
                        "reg": r[1],
                        "manufacturer": r[2],
                        "model": r[3],
                        "typecode": r[4],
                        "owner": r[5],
                        "operator": r[6],
                        "icao_aircraft_type": r[7],
                        "category": r[8],
                        "country": r[9],
                        "is_user_verified": bool(r[10]),
                        "category_source": r[11],
                    })
        print(f"[{_ts()}] Aircraft registry cache ready: {len(_registry_cache):,} aircraft loaded from DB", flush=True)
    except Exception as e:
        print(f"[{_ts()}] Warning: failed to load aircraft registry cache: {e}", flush=True)


_REGISTRY_LAST_REFRESH = datetime.now(timezone.utc)
_REGISTRY_CATEGORY_FIXES = {}   # HEX -> category the data source asserted (written by _flush_registry_category_fixes)
_REGISTRY_COUNTRY_FIXES = {}    # HEX -> country the data source supplied directly (FR24 card), for non-verified rows


def _refresh_registry_verified():
    """Pick up rows an operator verified/changed in the UI since the last refresh.

    The registry cache is otherwise loaded once at startup, and aircraft_enrichment_cache keeps a
    hex's first enrichment forever, so a verification (including 'Unknown') would not apply until a
    restart. Runs every few minutes from the main loop.
    """
    global _REGISTRY_LAST_REFRESH
    since = _REGISTRY_LAST_REFRESH
    now = datetime.now(timezone.utc)
    try:
        conn = get_conn()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT icao24, registration, manufacturer, model, typecode, owner, operator, icao_aircraft_type, "
                "category, country, is_user_verified, category_source "
                "FROM flight_tracking_adsb.classification_master_aircraft_registry "
                "WHERE verified_at > %s OR category_updated_at > %s", (since, since))
            rows = cur.fetchall()
        conn.commit()
        for r in rows:
            h = (r[0] or "").strip().upper()
            if not h:
                continue
            _registry_cache[h] = {
                "reg": r[1], "manufacturer": r[2], "model": r[3], "typecode": r[4], "owner": r[5],
                "operator": r[6], "icao_aircraft_type": r[7], "category": r[8], "country": r[9],
                "is_user_verified": bool(r[10]), "category_source": r[11],
            }
            aircraft_enrichment_cache.pop(h, None)
        _REGISTRY_LAST_REFRESH = now
        if rows:
            print(f"[{_ts()}] Registry refresh: {len(rows)} operator/feed-updated aircraft reloaded", flush=True)
    except Exception as e:
        print(f"[{_ts()}] Registry refresh failed: {e}", flush=True)
        try:
            get_conn().rollback()
        except Exception:
            pass


def _queue_registry_category(hex_upper: str, category: str):
    """The data source asserted this category: make the registry agree (data source wins)."""
    if not valid_icao_hex(hex_upper):
        return
    info = _registry_cache.get(hex_upper) or {}
    if str(info.get("category") or "").lower() == category.lower() and info.get("category_source") == "feed":
        return
    _REGISTRY_CATEGORY_FIXES[hex_upper] = category


def _queue_registry_country(hex_upper: str, country: str):
    """The data source supplied this registration country directly: make the registry agree."""
    if not valid_icao_hex(hex_upper):
        return
    info = _registry_cache.get(hex_upper) or {}
    if info.get("is_user_verified") or str(info.get("country") or "").strip().lower() == country.strip().lower():
        return
    _REGISTRY_COUNTRY_FIXES[hex_upper] = country.strip()


def _flush_registry_country_fixes():
    if not _REGISTRY_COUNTRY_FIXES:
        return
    batch = dict(_REGISTRY_COUNTRY_FIXES)
    _REGISTRY_COUNTRY_FIXES.clear()
    try:
        conn = get_conn()
        with conn.cursor() as cur:
            psycopg2.extras.execute_values(cur, """
                INSERT INTO flight_tracking_adsb.classification_master_aircraft_registry (icao24, country)
                VALUES %s
                ON CONFLICT (icao24) DO UPDATE SET country = EXCLUDED.country
                WHERE NOT COALESCE(classification_master_aircraft_registry.is_user_verified, FALSE)
            """, list(batch.items()))
        conn.commit()
        for h, c in batch.items():
            _registry_cache.setdefault(h, {})["country"] = c
    except Exception as e:
        print(f"[{_ts()}] Registry country write-back failed: {e}", flush=True)
        try:
            get_conn().rollback()
        except Exception:
            pass


def _flush_registry_category_fixes():
    """Write queued feed-asserted categories to the registry and to the in-memory cache."""
    _flush_registry_country_fixes()
    if not _REGISTRY_CATEGORY_FIXES:
        return
    batch = dict(_REGISTRY_CATEGORY_FIXES)
    _REGISTRY_CATEGORY_FIXES.clear()
    try:
        conn = get_conn()
        with conn.cursor() as cur:
            psycopg2.extras.execute_values(cur, """
                INSERT INTO flight_tracking_adsb.classification_master_aircraft_registry
                    (icao24, category, category_source, category_updated_at)
                VALUES %s
                ON CONFLICT (icao24) DO UPDATE SET
                    category = EXCLUDED.category,
                    category_source = 'feed',
                    category_updated_at = CASE
                        WHEN classification_master_aircraft_registry.category IS DISTINCT FROM EXCLUDED.category
                        THEN NOW() ELSE classification_master_aircraft_registry.category_updated_at END
            """, [(h, c, "feed", datetime.now(timezone.utc)) for h, c in batch.items()])
        conn.commit()
        for h, c in batch.items():
            info = _registry_cache.setdefault(h, {})
            info["category"], info["category_source"] = c, "feed"
    except Exception as e:
        print(f"[{_ts()}] Registry category write-back failed: {e}", flush=True)
        try:
            get_conn().rollback()
        except Exception:
            pass


def _safe_str(value) -> str:
    if value is None:
        return ""
    s = str(value).strip()
    return "" if s.lower() in ("nan", "none", "null", "") else s

def is_commercial(typecode: str, callsign: str, hex_upper: str, record: dict = None) -> bool:
    t = _safe_str(typecode).upper()
    c = _safe_str(callsign).upper()
    if t in COMMERCIAL_TYPES:
        return True
    if len(c) >= 3 and c[:3] in AIRLINE_CALLSIGN_PREFIXES:
        return True
    if record:
        op = _safe_str(record.get("operating_as") or record.get("airline_name") or "").upper()
        if len(op) >= 3 and op[:3] in AIRLINE_CALLSIGN_PREFIXES:
            return True
        if record.get("flight_number"):
            flags = record.get("db_flags") or record.get("dbFlags") or 0
            if not (flags & 1) and (t in COMMERCIAL_TYPES or (len(c) >= 3 and c[:3] in AIRLINE_CALLSIGN_PREFIXES)):
                return True
    if t in NON_AIRCRAFT_TYPES:
        return True
    info = _registry_cache.get(hex_upper, {})
    if not info:
        return False
    reg_type = _safe_str(info.get("typecode") or "")
    if reg_type in COMMERCIAL_TYPES:
        return True
    if reg_type in NON_AIRCRAFT_TYPES:
        return True
    owner_op = (_safe_str(info.get("owner") or "") + " " + _safe_str(info.get("operator") or "")).strip()
    if any(kw in owner_op.lower() for kw in COMMERCIAL_OWNER_KEYWORDS):
        if any(kw in owner_op.lower() for kw in ("air force","navy","army","military","defence","defense","royal ")):
            return False
        return True
    if any(kw in owner_op.lower() for kw in COMMERCIAL_HELICOPTER_OPERATORS):
        return True
    cat_desc = _safe_str(info.get("category_desc") or "")
    if cat_desc in (
        "large (75000 to 300000 lbs)",
        "heavy (> 300000 lbs)",
        "high vortex large (aircraft such as b-757)",
    ):
        if reg_type in COMMERCIAL_TYPES:
            return True
    iat = _safe_str(info.get("icao_aircraft_type") or "")
    if iat in ("L2J","L3J","L4J","L8J") and reg_type in COMMERCIAL_TYPES:
        return True
    return False

def classify_aircraft_v2(
    typecode: str,
    callsign: str,
    max_alt: float,
    max_spd: float,
    db_flags: int,
    hex_upper: str,
    record: dict = None,
) -> tuple[str, str, int]:
    t = _safe_str(typecode).upper()
    c = _safe_str(callsign).upper()
    try:
        flags = int(db_flags)
    except (TypeError, ValueError):
        flags = 0

    # Stage 1: Commercial Airliner Validation
    if is_commercial(t, c, hex_upper, record):
        return ("Other", "Commercial Airliner", 80)

    # Stage 2: Hardware Transponder Military Status Flags
    if flags & 1:
        sub = _CLS_MILITARY.get(t, "Transport")
        return ("Military", sub, 90)

    # Stage 3: Exact ICAO Aircraft Type Mapping
    if t in _CLS_MILITARY:
        return ("Military", _CLS_MILITARY[t], 95)
    if t in _CLS_PRIVATE:
        sub = _CLS_PRIVATE[t]
        conf = 93 if sub == "Business Jet" and max_spd >= SPD_BIZ_JET_MIN_KT else 85
        return ("Private", sub, conf)
    if t in _CLS_UAV:
        return ("UAV", _CLS_UAV[t], 97)
    if t in _CLS_OTHER:
        return ("Other", _CLS_OTHER[t], 80)

    # Stage 4: Master Aircraft Registry Keyword Matching
    info = _registry_cache.get(hex_upper, {})
    reg_type = _safe_str(info.get("typecode") or "")
    owner_op = (_safe_str(info.get("owner") or "") + " " + _safe_str(info.get("operator") or "")).lower()
    iat = _safe_str(info.get("icao_aircraft_type") or "")


    if reg_type and reg_type != t:
        if reg_type in _CLS_MILITARY:
            return ("Military", _CLS_MILITARY[reg_type], 88)
        if reg_type in _CLS_PRIVATE:
            sub = _CLS_PRIVATE[reg_type]
            conf = 90 if sub == "Business Jet" and max_spd >= SPD_BIZ_JET_MIN_KT else 80
            return ("Private", sub, conf)
        if reg_type in _CLS_UAV:
            return ("UAV", _CLS_UAV[reg_type], 90)
        if reg_type in _CLS_OTHER:
            return ("Other", _CLS_OTHER[reg_type], 75)

    mil_owner_kws = ("air force","navy","army","military","defence","defense",
                     "luftwaffe","aeronautica","marina militare","garde",
                     "fuerza aerea","fuerzas aereas","esercito",
                     "royal air","armada","ejercito","armee de l'air")
    if any(kw in owner_op for kw in mil_owner_kws):
        sub = _CLS_MILITARY.get(t, _CLS_MILITARY.get(reg_type, "Transport"))
        return ("Military", sub, 80)

    police_kws = ("police","sheriff","law enforcement","gendarmerie",
                  "carabinieri","guardia civil","federal police")
    if any(kw in owner_op for kw in police_kws):
        return ("Other", "Police", 75)

    medevac_kws = ("ambulance","medevac","ems ","air rescue","rega ",
                   "rescue","lifeflight","airlift","medivac",
                   "deutsche rettungsflugwacht","rettungsflug")
    if any(kw in owner_op for kw in medevac_kws):
        return ("Other", "Air Ambulance", 75)

    coast_kws = ("coast guard","coastguard","garde côtière","kustwacht")
    if any(kw in owner_op for kw in coast_kws):
        return ("Military", "Coast Guard", 75)

    govt_kws = ("government","ministry","federal","state dept",
                "customs","border patrol","immigration")
    if any(kw in owner_op for kw in govt_kws):
        return ("Other", "Government", 70)

    private_kws = ("private","personal","owner","individual")
    if any(kw in owner_op for kw in private_kws):
        if iat.startswith("H"):
            return ("Private", "Private Helicopter", 60)
        if iat == "L1J":
            return ("Private", "Business Jet", 60)
        if iat in ("L1T","L2T"):
            return ("Private", "Turboprop", 60)
        return ("Private", "Piston", 55)

    # Stage 5: Kinematic Envelopes & Callsign Rules
    if iat == "L1J":
        if max_spd >= SPD_FIGHTER_MIN_KT:
            return ("Military", "Fighter", 60)
        return ("Private", "Business Jet", 55)

    if iat == "L2J" and max_spd >= SPD_FIGHTER_MIN_KT and max_alt >= ALT_FIGHTER_MIN_FT:
        return ("Military", "Fighter", 60)

    if iat.startswith("H"):
        if max_spd >= 160:
            return ("Military", "Helicopter", 55)
        return ("Private", "Private Helicopter", 50)

    if iat.startswith("G"):
        return ("Other", "Glider", 30)

    if any(c.startswith(p) for p in CALLSIGN_MILITARY):
        return ("Military", "Transport", 70)
    if any(c.startswith(p) for p in CALLSIGN_POLICE):
        return ("Other", "Police", 70)
    if any(c.startswith(p) for p in CALLSIGN_MEDEVAC):
        return ("Other", "Air Ambulance", 70)

    if max_alt >= ALT_UAV_HALE_MIN_FT and max_spd <= SPD_UAV_MAX_KT:
        return ("UAV", "HALE", 55)
    if max_spd >= SPD_BIZ_JET_MIN_KT and max_alt >= 20000 and iat.startswith("L"):
        return ("Private", "Business Jet", 50)

    # General Aviation / Commercial fallback heuristic for active flight plans
    if c and len(c) >= 4 and any(char.isdigit() for char in c):
        if max_alt > 15000 or max_spd > 250:
            return ("Other", "Commercial Airliner", 60)
        return ("Private", "Turboprop", 50)

    return ("Unknown", "Unknown", 0)

def classify_aircraft(record: dict, source_name: str) -> str:
    """Classify aircraft type with enhanced rules and 4-category primary classification."""
    t = record.get("aircraft_type") or record.get("t") or record.get("icao_type_code") or record.get("typecode") or ""
    if t == "unknown":
        t = ""
    callsign = record.get("callsign") or record.get("flight") or ""
    max_alt = record.get("alt_geom") or record.get("alt_baro")
    try:
        max_alt = float(max_alt)
    except (TypeError, ValueError):
        max_alt = 0.0
    
    max_spd = record.get("ground_speed") or record.get("gs") or 0.0
    try:
        max_spd = float(max_spd)
    except (TypeError, ValueError):
        max_spd = 0.0

    db_flags = record.get("db_flags") or record.get("dbFlags") or 0
    hex_upper = (record.get("hex") or "").strip().upper()

    category, subcategory, confidence = classify_aircraft_v2(
        typecode=t,
        callsign=callsign,
        max_alt=max_alt,
        max_spd=max_spd,
        db_flags=db_flags,
        hex_upper=hex_upper,
        record=record
    )
    
    # If confidence is less than 80, we are "not sure" and downgrade to Unknown
    if confidence < 80:
        category = "Unknown"
        subcategory = "Unknown"
        confidence = 0
    
    # Store primary categories and subcategories
    record["aircraft_category"] = category
    record["aircraft_subcategory"] = subcategory
    record["classification_confidence"] = confidence

    # Return for legacy backward compatibility field (aircraft_type)
    if category == "Military":
        if subcategory == "Helicopter":
            return "military_helicopter"
        return "military"
    elif category == "UAV":
        return "uav"
    elif category == "Private":
        if subcategory == "Business Jet":
            return "private_jet"
        return "private"
    
    return "unknown"


# ═══════════════════════════════════════════════════════════════════════════════
# RECORD BUILDING & DATABASE WRITES
# ═══════════════════════════════════════════════════════════════════════════════

def is_indian_aircraft(record):
    """Check if record belongs to an Indian registered aircraft or domestic flight."""
    if not record:
        return False
    reg_c = (record.get("reg_country") or record.get("country") or "").lower().strip()
    reg = (record.get("registration") or "").upper().strip()
    callsign = (record.get("callsign") or "").upper().strip()
    hex_code = (record.get("hex") or "").lower().strip()
    orig = (record.get("origin_country_code") or "").lower().strip()
    dest = (record.get("destination_country_code") or "").lower().strip()

    if reg_c in ("india", "in", "ind") or "india" in reg_c:
        return True
    if orig in ("india", "in", "ind") or dest in ("india", "in", "ind"):
        return True
    if reg.startswith("VT") or callsign.startswith("VT"):
        return True
    if any(callsign.startswith(p) for p in ("VT", "AI", "IGO", "SEJ", "VTI", "AKJ", "TUA", "IAD", "LLR", "AIC")):
        return True
    if any(hex_code.startswith(p) for p in ("80", "81", "82", "83")):
        return True
    return False


def _is_military_flight(record):
    if not record or not isinstance(record, dict):
        return False
    cat_str = (record.get("aircraft_category") or record.get("category") or "").lower()
    sub_str = (record.get("aircraft_subcategory") or "").lower()
    type_str = (record.get("aircraft_type") or "").lower()
    callsign_str = (record.get("callsign") or "").upper().strip()
    mil_callsign_prefixes = ("PAF", "PLAAF", "RTAF", "USAF", "RAF", "RAAF", "KAF", "BAF", "SLAF", "MAFC", "NAF", "IAF", "TUAF", "TURAF", "IRIAF", "RMAF", "RSAF")
    has_mil_callsign = any(callsign_str.startswith(p) for p in mil_callsign_prefixes)
    return (
        cat_str == "military" or
        "military" in type_str or
        "military" in sub_str or
        record.get("is_foreign_military") is True or
        record.get("is_military") is True or
        has_mil_callsign
    )


def should_exclude_flight_from_rules(record: dict, rule_code: str = None) -> bool:
    """
    STRICT MANDATE:
    1. ALL Indian registered/military aircraft are EXCLUDED from foreign military rules.
    2. Foreign military aircraft operating in monitored neighbouring countries (Pakistan, China, Nepal, Myanmar, Bhutan, Sri Lanka, Maldives, Afghanistan, Bangladesh, etc.) MUST trigger alerts.
    """
    if not record or not isinstance(record, dict):
        return True

    if is_indian_aircraft(record):
        return True

    # Allow foreign military geographic alerts and border rules for foreign military aircraft
    is_mil_rule = rule_code in ('FOREIGN_MILITARY_GEOGRAPHIC_ALERT', 'foreign_military_takeoff_landing', 'PAR-001', 'RULE-019')
    if is_mil_rule or record.get('is_foreign_military') or record.get('aircraft_category') == 'Military':
        return False

    orig = str(record.get('origin') or record.get('origin_airport_icao') or record.get('origin_country_code') or '').strip().lower()
    dest = str(record.get('destination') or record.get('destination_airport_icao') or record.get('destination_country_code') or '').strip().lower()
    if orig in ('india', 'in', 'ind') and dest in ('india', 'in', 'ind'):
        return True

    return False


def calculate_border_metrics(record):
    """Compute border proximity, closest country, zone, directional trend, and foreign military status."""
    lat = record.get("lat")
    lon = record.get("lon")
    if lat is None or lon is None:
        record["border_proximity_km"] = 999.0
        record["border_zone"] = "NONE"
        record["nearest_border_country"] = None
        record["border_closing_speed"] = 0.0
        record["is_foreign_military"] = False
        record["zone_entered_at"] = None
        return

    # 1. Calculate distance to India border
    # Pre-filter: if way outside typical range, skip expensive polygon loop
    clat, clon = 0.0, 0.0
    if lat < -10.0 or lat > 55.0 or lon < 40.0 or lon > 125.0:
        dist_india = 999.0
    else:
        dist_india, clat, clon = distance_and_closest_point_km(lat, lon, india_boundary_feature)

    record["border_proximity_km"] = round(dist_india, 2)
    is_water = is_coastline_point(clat, clon)

    # 2. Calculate closest neighbor country or water body
    nearest_country = None
    min_neigh_dist = 999.0
    
    # Pre-filter neighbor loop as well
    if dist_india < 300.0:
        for name, geom in neighbor_boundary_features.items():
            d = distance_to_geometry_boundary_km(lat, lon, geom)
            if d < min_neigh_dist:
                min_neigh_dist = d
                nearest_country = name
    
    if is_water:
        # If very close to Sri Lanka, keep it as the nearest country, otherwise assign sea body
        if min_neigh_dist < 100.0 and nearest_country == "Sri Lanka":
            record["nearest_border_country"] = "Sri Lanka"
        else:
            if clon < 77.5:
                record["nearest_border_country"] = "Arabian Sea"
            elif clon > 92.0:
                record["nearest_border_country"] = "Andaman Sea"
            elif clat < 7.0:
                record["nearest_border_country"] = "Indian Ocean"
            else:
                record["nearest_border_country"] = "Bay of Bengal"
    else:
        record["nearest_border_country"] = nearest_country

    reg_country = (record.get("reg_country") or record.get("country") or "").lower().strip()

    # 3. Check Indian registration or Unknown-in-India exemption
    if should_exclude_flight_from_rules(record):
        # Indian flights or Unknown aircraft inside India NEVER trigger border restricted zones or boundary violations
        record["border_zone"] = "NONE"
        record["border_proximity_km"] = 999.0
        record["is_foreign_military"] = False
        record["border_closing_speed"] = 0.0
        return

    # Determine if foreign military
    cat_str = (record.get("aircraft_category") or record.get("category") or "").lower()
    sub_str = (record.get("aircraft_subcategory") or "").lower()
    type_str = (record.get("aircraft_type") or "").lower()
    is_mil = (
        cat_str == "military" or 
        "military" in type_str or 
        "military" in sub_str or 
        bool((record.get("db_flags") or 0) & 1) or 
        record.get("is_military", False) or
        record.get("is_foreign_military", False)
    )
    # is_country_predicted does NOT mean "not foreign" — it means we don't have a master registry entry.
    # A predicted Turkey (TUAF callsign, Stage 3) or Pakistan (PAF, Stage 3) IS foreign.
    # Only Stage 5 = Unknown should be excluded. We track this via resolution_stage.
    resolution_stage = record.get("resolution_stage", 5)
    predicted_base = (record.get("predicted_country_base") or "").strip().lower()
    is_foreign = (
        reg_country not in ("india", "in", "")  # Not Indian
        and (
            not record.get("is_country_predicted", False)   # Verified stage 1
            or (resolution_stage in (2, 3, 4) and predicted_base not in ("india", "in", "", "unknown"))  # High-confidence predicted
        )
    )
    record["is_foreign_military"] = bool(is_mil and is_foreign)


    # 4. Map distance to zone for Foreign / Unknown / Unregistered aircraft
    if is_water:
        zone_outer = float(os.getenv("ZONE_WATER_OUTER_KM", "222.2")) # 120 NM
        zone_middle = float(os.getenv("ZONE_WATER_MIDDLE_KM", "111.1")) # 60 NM
        zone_inner = float(os.getenv("ZONE_WATER_INNER_KM", "46.3")) # 25 NM
        zone_breach = float(os.getenv("ZONE_WATER_BREACH_KM", "9.3")) # 5 NM
    else:
        zone_outer = float(os.getenv("ZONE_OUTER_KM", "50"))
        zone_middle = float(os.getenv("ZONE_MIDDLE_KM", "25"))
        zone_inner = float(os.getenv("ZONE_INNER_KM", "10"))
        zone_breach = float(os.getenv("ZONE_BREACH_KM", "2"))

    zone = "NONE"
    if dist_india <= zone_breach:
        zone = "BREACH"
    elif dist_india <= zone_inner:
        zone = "INNER"
    elif dist_india <= zone_middle:
        zone = "MIDDLE"
    elif dist_india <= zone_outer:
        zone = "OUTER"

    # Critical Escalation: Any Foreign Military Aircraft inside Indian airspace or border region is immediately BREACH
    if record["is_foreign_military"] and (dist_india == 0 or record.get("in_inner_zone", False) or dist_india <= zone_outer or zone != "NONE"):
        zone = "BREACH"
        record["in_inner_zone"] = True
        record["in_restricted_zone"] = True

    record["border_zone"] = zone


    # 5. Directional Trend (Closing Speed)
    hex_code = record.get("hex")
    curr_time = time.time()
    closing_speed = 0.0
    
    if hex_code:
        prev_state = aircraft_state.get(hex_code, {})
        last_dist = prev_state.get("last_border_dist")
        last_time = prev_state.get("last_border_time")
        
        if last_dist is not None and last_time is not None:
            dt = (curr_time - last_time) / 60.0 # in minutes
            if dt > 0.05: # more than 3 seconds
                delta_d = dist_india - last_dist
                closing_speed = - (delta_d / dt) # positive means closing in
                closing_speed = round(max(-30.0, min(30.0, closing_speed)), 2)
        
        # Save state
        prev_state["last_border_dist"] = dist_india
        prev_state["last_border_time"] = curr_time
        
        # Update zone entered at timestamp
        prev_zone = prev_state.get("last_border_zone")
        prev_entered = prev_state.get("last_zone_entered_at")
        
        if prev_zone != zone or prev_entered is None:
            record["zone_entered_at"] = datetime.now(timezone.utc)
            prev_state["last_border_zone"] = zone
            prev_state["last_zone_entered_at"] = record["zone_entered_at"]
        else:
            record["zone_entered_at"] = prev_entered
    else:
        record["zone_entered_at"] = datetime.now(timezone.utc)
        
    record["border_closing_speed"] = closing_speed


_UNKNOWN_COUNTRY_TOKENS = ("", "unknown", "foreign", "----", "n/a", "none", "null", "unknown country")


def _feed_asserted_category(feed_flag: bool, feed_type: str):
    """Category the data source itself states: its military flag or its own aircraft type code.

    Callsigns, owner keywords, kinematics, the scraper's 'classification' label and the registry
    are NOT data-source evidence. Returns (category, subcategory) or (None, None).
    """
    if feed_flag or feed_type in _CLS_MILITARY:
        return "Military", _CLS_MILITARY.get(feed_type, "Transport")
    if feed_type in _CLS_PRIVATE:
        return "Private", _CLS_PRIVATE[feed_type]
    if feed_type in _CLS_UAV:
        return "UAV", _CLS_UAV[feed_type]
    if feed_type in _CLS_OTHER:
        return "Other", _CLS_OTHER[feed_type]
    return None, None


def _set_category(record, category, subcategory):
    record["aircraft_category"] = category
    record["aircraft_subcategory"] = subcategory
    if category == "Military":
        record["aircraft_type"] = "military_helicopter" if subcategory == "Helicopter" else "military"
    elif category == "UAV":
        record["aircraft_type"] = "uav"
    elif category == "Private":
        record["aircraft_type"] = "private_jet" if subcategory == "Business Jet" else "private"


def _apply_category_provenance(record, feed_flag: bool, feed_type: str):
    """Set record['category_source'] ('feed' | 'registry' | 'user_verified' | 'inferred').

    Data source wins over every heuristic and over the registry; a conflicting registry category is
    queued for correction. With a silent data source, a stage-1 registry 'Military' is used unless
    the heuristics positively say something else.
    """
    hex_upper = (record.get("hex") or "").strip().upper()
    info = _registry_cache.get(hex_upper) or {}
    f_cat, f_sub = _feed_asserted_category(feed_flag, feed_type)
    # The feed's military flag alone does not outweigh a commercial airline identity (airline callsign designator,
    # airliner type code, commercial owner/operator). A military TYPE code still does.
    if f_cat == "Military" and feed_type not in MIL_TRUST_TYPES and is_commercial(feed_type, record.get("callsign"), hex_upper, None):
        record["category_source"] = "inferred"
        return
    if f_cat:
        if record.get("aircraft_category") != f_cat:
            _set_category(record, f_cat, f_sub)
        # A dual-use type code (AS350, EC145, L-410, An-26...) still classifies as Military for display, but it
        # is only trusted evidence when it is on the military-only list or the feed's own military flag is set.
        trusted_feed = f_cat != "Military" or feed_flag or feed_type in MIL_TRUST_TYPES
        record["category_source"] = "feed" if trusted_feed else "inferred"
        if hex_upper and trusted_feed:
            _queue_registry_category(hex_upper, f_cat)
        return
    # Stage-1 registry: believed only for a real 24-bit address AND when the category is backed by the
    # data source / an operator (category_source feed|user, or verified) or by an imported military type
    # code. A bare 'Military' on a legacy row may be a heuristic guess an earlier version stored.
    reg_cat = str(info.get("category") or "").strip().lower()
    reg_type = str(info.get("typecode") or "").strip().upper()
    real_hex = valid_icao_hex(hex_upper)
    reg_trusted = real_hex and (
        info.get("is_user_verified") or info.get("category_source") in ("feed", "user") or reg_type in MIL_TRUST_TYPES
    )
    if (reg_cat == "military" or reg_type in _CLS_MILITARY) and record.get("aircraft_category") in (None, "", "Military", "Unknown"):
        if record.get("aircraft_category") != "Military":
            _set_category(record, "Military", record.get("aircraft_subcategory") or _CLS_MILITARY.get(reg_type, "Transport"))
        record["category_source"] = ("user_verified" if info.get("is_user_verified") else "registry") if reg_trusted else "inferred"
        return
    if record.get("aircraft_category") == "Military" and real_hex and reg_type in MIL_TRUST_TYPES:
        record["category_source"] = "registry"      # imported type code says military, heuristics agree
        return
    record["category_source"] = "inferred"


def _apply_country_provenance(record, feed_country_direct: bool):
    """Set record['country_source'] ('feed' | 'registry' | 'user_verified' | 'predicted').

    An operator-verified registry row is authoritative, including a verified 'Unknown'
    (the operator did not know / the prediction was wrong).
    """
    hex_upper = (record.get("hex") or "").strip().upper()
    info = _registry_cache.get(hex_upper) or {}
    rc = str(record.get("reg_country") or "").strip()
    if info.get("is_user_verified"):
        vc = str(info.get("country") or "").strip()
        if vc.lower() in _UNKNOWN_COUNTRY_TOKENS:
            record["reg_country"], record["is_country_predicted"] = "Unknown", False
        else:
            record["reg_country"], record["is_country_predicted"] = vc, False
        record["country_source"] = "user_verified"
    elif not record.get("is_country_predicted") and rc.lower() not in _UNKNOWN_COUNTRY_TOKENS:
        if feed_country_direct:
            record["country_source"] = "feed"
            if hex_upper:
                _queue_registry_country(hex_upper, rc)
        elif registry_country_corroborated(hex_upper, rc):
            record["country_source"] = "registry"      # stage 1, backed by the ICAO hex-block allocation
        else:
            record["country_source"] = "predicted"     # registry value nothing else confirms: not trusted
    else:
        record["country_source"] = "predicted"


def build_record(ac, source_name, india_feat, collected_at=None):
    """Build a complete record from aircraft data."""
    record = dict(ac)
    # What the data source itself said, before registry enrichment and heuristics touch the record.
    _ft = str(ac.get("t") or ac.get("icao_type_code") or ac.get("aircraft_type") or "").strip().upper()
    feed_type = "" if _ft == "UNKNOWN" else _ft
    feed_flag = bool(ac.get("feed_mil_flag"))
    feed_country_direct = bool(str(ac.get("reg_country") or "").strip()) and ac.get("is_country_predicted") is False
    if "timestamp" not in record or not record["timestamp"]:
        ts_dt = collected_at if isinstance(collected_at, datetime) else datetime.now(timezone.utc)
        if ts_dt.tzinfo is None:
            ts_dt = ts_dt.replace(tzinfo=timezone.utc)
        record["timestamp"] = ts_dt.isoformat()
    
    # Map dbFlags / db_flags for persistence
    record["db_flags"] = ac.get("dbFlags") or ac.get("db_flags") or 0
    
    # Enrich with metadata
    enrich_aircraft(record, source_name)
    record["last_seen_source"] = source_name
    if feed_type:   # the data source's own type code wins over the registry's
        record["aircraft_type"] = feed_type
        record["icao_type_code"] = feed_type
    if feed_country_direct:   # ...and so does its own registration country
        record["reg_country"] = str(ac.get("reg_country")).strip()
        record["is_country_predicted"] = False
    
    # Classify the aircraft type
    record["aircraft_type"] = classify_aircraft(record, source_name)
    _apply_category_provenance(record, feed_flag, feed_type)
    if record.get("aircraft_category") == "Private" or record.get("aircraft_type") in ("private", "private_jet"):
        return None  # Exclude private flights fully from ingestion
    
    # Add geographic flags
    lat, lon = record.get("lat"), record.get("lon")
    current_airspace = None
    if lat is not None and lon is not None:
        record["in_inner_zone"] = is_inside_india(lat, lon, india_feat)
        record["in_restricted_zone"] = is_near_center(lat, lon)
        
        if record.get("in_inner_zone"):
            current_airspace = "India"
            for name, geom in neighbor_boundary_features.items():
                bbox = neighbor_boundary_bboxes.get(name)
                if is_inside_country(lat, lon, geom, bbox):
                    current_airspace = name
                    break
    record["current_airspace"] = current_airspace
    
    # Set region category
    if record.get("in_inner_zone"):
        record["region_category"] = "india"
    elif record.get("in_restricted_zone"):
        record["region_category"] = "neighbor"
    else:
        record["region_category"] = "unknown"
        
    # Calculate geopolitical border metrics
    calculate_border_metrics(record)
    
    # Standardize altitude
    if record.get("alt_geom") is None:
        alt = record.get("alt_baro")
        if isinstance(alt, (int, float)):
            record["alt_geom"] = int(alt) if alt else None

    # Preserve FR24-specific fields (NEW) — hexdb enrichment must not overwrite these
    # These come pre-populated from fetch_fr24_worldwide() and are not in hexdb
    for fr24_field in ("fr24_id", "flight_number", "painted_as", "operating_as", "eta"):
        if fr24_field not in record:
            record[fr24_field] = None

    # Run 5-stage Waterfall Resolution for Registration Country and Aircraft Category
    try:
        global _CL_LAST_MTIME, _CL_RESOLVE_FN
        _cl_path = os.path.join(os.path.dirname(__file__), "country_lookup.py")
        try:
            _mtime = os.path.getmtime(_cl_path) if os.path.exists(_cl_path) else 0
            if '_CL_RESOLVE_FN' not in globals() or _CL_RESOLVE_FN is None or _mtime != globals().get('_CL_LAST_MTIME', 0):
                import importlib.util as _ilu
                _spec = _ilu.spec_from_file_location("country_lookup", _cl_path)
                _cl_mod = _ilu.module_from_spec(_spec)
                _spec.loader.exec_module(_cl_mod)
                _CL_RESOLVE_FN = getattr(_cl_mod, "resolve_aircraft_country_and_category", None)
                _CL_LAST_MTIME = _mtime
        except Exception:
            pass

        _resolve_fn = globals().get('_CL_RESOLVE_FN')
        if not _resolve_fn:
            for _mod_path in [
                "country_lookup",
                "adsb_backend.ingestor.country_lookup",
                "ingestor.country_lookup",
            ]:
                try:
                    import importlib
                    _mod = importlib.import_module(_mod_path)
                    _resolve_fn = getattr(_mod, "resolve_aircraft_country_and_category", None)
                    if _resolve_fn:
                        break
                except Exception:
                    continue

        if _resolve_fn:
            res = _resolve_fn(record)
            record["reg_country"] = res.get("reg_country") or "Unknown"
            record["is_country_predicted"] = res.get("is_country_predicted", True)
            record["predicted_country_base"] = res.get("predicted_country_base") or ""
            record["resolution_stage"] = res.get("resolution_stage", 5)
            if res.get("predicted_category") and not record.get("aircraft_category"):
                record["aircraft_category"] = res.get("predicted_category")
        else:
            import logging
            logging.warning("[build_record] country_lookup.resolve_aircraft_country_and_category not found — country prediction skipped")
    except Exception as ex_wfall:
        import logging
        logging.warning(f"[build_record] Waterfall resolution failed: {ex_wfall}")
    _apply_country_provenance(record, feed_country_direct)

    return record


_UPSERT_LIVE_SQL = """
INSERT INTO flight_tracking_adsb.tactical_flights
(hex, callsign, registration, aircraft_type, db_flags, category, lat, lon, alt_baro,
 alt_geom, ground_speed, ias, tas, mach, vertical_rate, geom_rate, heading, track_rate,
 roll, mag_heading, true_heading, target_altitude, target_heading, nav_modes, squawk,
 emergency, seen_pos, seen, nic, wind_direction, wind_speed, oat, tat, in_inner_zone,
 in_restricted_zone, region_category, registered_owner, operator_code, icao_type_code,
 aircraft_model, manufacturer, route_code, origin_airport_icao, destination_airport_icao,
 origin_airport_name, destination_airport_name, origin_airport_iata, destination_airport_iata,
 origin_country_code, destination_country_code, origin_region_name, destination_region_name,
 reg_country, last_seen_source, duplicate_count, timestamp, updated_at,
 fr24_id, flight_number, painted_as, operating_as, eta,
 aircraft_category, aircraft_subcategory,
 border_proximity_km, border_zone, nearest_border_country, zone_entered_at,
 is_foreign_military, border_closing_speed, current_airspace, is_country_predicted,
 alternate_callsigns, source_callsigns, source_priority)
VALUES %s
ON CONFLICT(hex) DO UPDATE SET
  callsign = CASE
    WHEN tactical_flights.callsign IS NOT NULL 
         AND TRIM(tactical_flights.callsign) NOT IN ('', '----', 'N/A', 'UNKNOWN')
         AND UPPER(TRIM(tactical_flights.callsign)) != UPPER(TRIM(tactical_flights.hex))
         AND (EXCLUDED.callsign IS NULL 
              OR TRIM(EXCLUDED.callsign) IN ('', '----', 'N/A', 'UNKNOWN')
              OR UPPER(TRIM(EXCLUDED.callsign)) = UPPER(TRIM(EXCLUDED.hex))
              OR UPPER(TRIM(EXCLUDED.callsign)) = UPPER(TRIM(tactical_flights.hex)))
    THEN tactical_flights.callsign
    WHEN EXCLUDED.last_seen_source = 'FR24' 
         AND EXCLUDED.callsign IS NOT NULL 
         AND TRIM(EXCLUDED.callsign) NOT IN ('', '----', 'N/A', 'UNKNOWN')
         AND UPPER(TRIM(EXCLUDED.callsign)) != UPPER(TRIM(EXCLUDED.hex))
         AND UPPER(TRIM(EXCLUDED.callsign)) != UPPER(TRIM(tactical_flights.hex))
    THEN TRIM(EXCLUDED.callsign)
    WHEN tactical_flights.callsign IS NOT NULL 
         AND TRIM(tactical_flights.callsign) NOT IN ('', '----', 'N/A', 'UNKNOWN')
         AND UPPER(TRIM(tactical_flights.callsign)) != UPPER(TRIM(tactical_flights.hex))
    THEN tactical_flights.callsign
    WHEN EXCLUDED.callsign IS NOT NULL 
         AND TRIM(EXCLUDED.callsign) NOT IN ('', '----', 'N/A', 'UNKNOWN')
         AND UPPER(TRIM(EXCLUDED.callsign)) != UPPER(TRIM(EXCLUDED.hex))
         AND UPPER(TRIM(EXCLUDED.callsign)) != UPPER(TRIM(tactical_flights.hex))
    THEN TRIM(EXCLUDED.callsign)
    ELSE CASE 
      WHEN tactical_flights.callsign IS NOT NULL AND UPPER(TRIM(tactical_flights.callsign)) != UPPER(TRIM(tactical_flights.hex)) THEN TRIM(tactical_flights.callsign)
      WHEN EXCLUDED.callsign IS NOT NULL AND UPPER(TRIM(EXCLUDED.callsign)) != UPPER(TRIM(EXCLUDED.hex)) THEN TRIM(EXCLUDED.callsign)
      ELSE '----'
    END
  END,
  alternate_callsigns = ARRAY(
    SELECT DISTINCT elem FROM unnest(
      COALESCE(tactical_flights.alternate_callsigns, '{}'::text[]) || 
      CASE 
        WHEN EXCLUDED.callsign IS NOT NULL 
             AND TRIM(EXCLUDED.callsign) NOT IN ('', '----', 'N/A', 'UNKNOWN')
             AND UPPER(TRIM(EXCLUDED.callsign)) != UPPER(TRIM(EXCLUDED.hex))
             AND UPPER(TRIM(EXCLUDED.callsign)) != UPPER(TRIM(tactical_flights.hex))
        THEN ARRAY[TRIM(EXCLUDED.callsign)]
        ELSE '{}'::text[]
      END
    ) AS elem
    WHERE elem IS NOT NULL 
      AND TRIM(elem) NOT IN ('', '----', 'N/A', 'UNKNOWN')
      AND UPPER(TRIM(elem)) != UPPER(TRIM(tactical_flights.hex))
      AND UPPER(TRIM(elem)) != UPPER(TRIM(EXCLUDED.hex))
  ),
  source_callsigns = CASE
    WHEN EXCLUDED.callsign IS NOT NULL 
         AND TRIM(EXCLUDED.callsign) NOT IN ('', '----', 'N/A', 'UNKNOWN')
         AND UPPER(TRIM(EXCLUDED.callsign)) != UPPER(TRIM(EXCLUDED.hex))
         AND UPPER(TRIM(EXCLUDED.callsign)) != UPPER(TRIM(tactical_flights.hex))
    THEN COALESCE(tactical_flights.source_callsigns, '{}'::jsonb) || 
         jsonb_build_object(LOWER(COALESCE(EXCLUDED.last_seen_source, 'other')), TRIM(EXCLUDED.callsign))
    ELSE COALESCE(tactical_flights.source_callsigns, '{}'::jsonb)
  END,
  source_priority = CASE
    WHEN EXCLUDED.last_seen_source = 'FR24' THEN 1
    WHEN EXCLUDED.last_seen_source = 'ADS-B Exchange' THEN 2
    WHEN EXCLUDED.last_seen_source = 'OpenSky' THEN 3
    ELSE COALESCE(tactical_flights.source_priority, 3)
  END,
  registration = CASE
    WHEN tactical_flights.registration IS NOT NULL AND TRIM(tactical_flights.registration) NOT IN ('', '----', 'Unknown', 'N/A')
    THEN tactical_flights.registration
    WHEN EXCLUDED.registration IS NOT NULL AND TRIM(EXCLUDED.registration) NOT IN ('', '----', 'Unknown', 'N/A')
    THEN TRIM(EXCLUDED.registration)
    ELSE COALESCE(tactical_flights.registration, EXCLUDED.registration)
  END,
  aircraft_category = CASE
    WHEN tactical_flights.aircraft_category = 'Military' OR EXCLUDED.aircraft_category = 'Military' THEN 'Military'
    WHEN tactical_flights.aircraft_category = 'UAV' OR EXCLUDED.aircraft_category = 'UAV' THEN 'UAV'
    WHEN tactical_flights.aircraft_category = 'Private' AND EXCLUDED.aircraft_category NOT IN ('Military', 'UAV') THEN 'Private'
    WHEN EXCLUDED.aircraft_category IS NOT NULL AND TRIM(EXCLUDED.aircraft_category) NOT IN ('', 'Unknown', 'Other', 'NORMAL') THEN EXCLUDED.aircraft_category
    WHEN tactical_flights.aircraft_category IS NOT NULL AND TRIM(tactical_flights.aircraft_category) NOT IN ('', 'Unknown', 'Other', 'NORMAL') THEN tactical_flights.aircraft_category
    ELSE COALESCE(tactical_flights.aircraft_category, EXCLUDED.aircraft_category, 'Unknown')
  END,
  aircraft_subcategory = CASE
    WHEN tactical_flights.aircraft_subcategory IS NOT NULL AND TRIM(tactical_flights.aircraft_subcategory) NOT IN ('', '----', 'Unknown', 'N/A', 'General')
    THEN tactical_flights.aircraft_subcategory
    WHEN EXCLUDED.aircraft_subcategory IS NOT NULL AND TRIM(EXCLUDED.aircraft_subcategory) NOT IN ('', '----', 'Unknown', 'N/A', 'General')
    THEN EXCLUDED.aircraft_subcategory
    ELSE COALESCE(tactical_flights.aircraft_subcategory, EXCLUDED.aircraft_subcategory)
  END,
  aircraft_type = CASE
    WHEN tactical_flights.aircraft_type IS NOT NULL AND TRIM(tactical_flights.aircraft_type) NOT IN ('', '----', 'Unknown', 'N/A')
    THEN tactical_flights.aircraft_type
    WHEN EXCLUDED.aircraft_type IS NOT NULL AND TRIM(EXCLUDED.aircraft_type) NOT IN ('', '----', 'Unknown', 'N/A')
    THEN EXCLUDED.aircraft_type
    ELSE COALESCE(tactical_flights.aircraft_type, EXCLUDED.aircraft_type)
  END,
  lat = EXCLUDED.lat,
  lon = EXCLUDED.lon,
  alt_baro = EXCLUDED.alt_baro,
  alt_geom = EXCLUDED.alt_geom,
  ground_speed = EXCLUDED.ground_speed,
  heading = EXCLUDED.heading,
  vertical_rate = EXCLUDED.vertical_rate,
  squawk = EXCLUDED.squawk,
  in_inner_zone = CASE
    WHEN EXCLUDED.is_foreign_military = TRUE AND (EXCLUDED.border_zone IN ('INNER', 'RESTRICTED', 'BREACH') OR EXCLUDED.border_proximity_km <= 150.0) THEN TRUE
    ELSE EXCLUDED.in_inner_zone
  END,
  in_restricted_zone = EXCLUDED.in_restricted_zone,
  region_category = EXCLUDED.region_category,
  registered_owner = CASE
    WHEN tactical_flights.registered_owner IS NOT NULL AND TRIM(tactical_flights.registered_owner) NOT IN ('', '----', 'Unknown', 'N/A')
    THEN tactical_flights.registered_owner
    WHEN EXCLUDED.registered_owner IS NOT NULL AND TRIM(EXCLUDED.registered_owner) NOT IN ('', '----', 'Unknown', 'N/A')
    THEN TRIM(EXCLUDED.registered_owner)
    ELSE COALESCE(tactical_flights.registered_owner, EXCLUDED.registered_owner)
  END,
  operator_code = CASE
    WHEN tactical_flights.operator_code IS NOT NULL AND TRIM(tactical_flights.operator_code) NOT IN ('', '----', 'Unknown', 'N/A')
    THEN tactical_flights.operator_code
    WHEN EXCLUDED.operator_code IS NOT NULL AND TRIM(EXCLUDED.operator_code) NOT IN ('', '----', 'Unknown', 'N/A')
    THEN TRIM(EXCLUDED.operator_code)
    ELSE COALESCE(tactical_flights.operator_code, EXCLUDED.operator_code)
  END,
  icao_type_code = CASE
    WHEN tactical_flights.icao_type_code IS NOT NULL AND TRIM(tactical_flights.icao_type_code) NOT IN ('', '----', 'Unknown', 'N/A')
    THEN tactical_flights.icao_type_code
    WHEN EXCLUDED.icao_type_code IS NOT NULL AND TRIM(EXCLUDED.icao_type_code) NOT IN ('', '----', 'Unknown', 'N/A')
    THEN TRIM(EXCLUDED.icao_type_code)
    ELSE COALESCE(tactical_flights.icao_type_code, EXCLUDED.icao_type_code)
  END,
  aircraft_model = CASE
    WHEN tactical_flights.aircraft_model IS NOT NULL AND TRIM(tactical_flights.aircraft_model) NOT IN ('', '----', 'Unknown', 'N/A')
    THEN tactical_flights.aircraft_model
    WHEN EXCLUDED.aircraft_model IS NOT NULL AND TRIM(EXCLUDED.aircraft_model) NOT IN ('', '----', 'Unknown', 'N/A')
    THEN TRIM(EXCLUDED.aircraft_model)
    ELSE COALESCE(tactical_flights.aircraft_model, EXCLUDED.aircraft_model)
  END,
  manufacturer = CASE
    WHEN tactical_flights.manufacturer IS NOT NULL AND TRIM(tactical_flights.manufacturer) NOT IN ('', '----', 'Unknown', 'N/A')
    THEN tactical_flights.manufacturer
    WHEN EXCLUDED.manufacturer IS NOT NULL AND TRIM(EXCLUDED.manufacturer) NOT IN ('', '----', 'Unknown', 'N/A')
    THEN TRIM(EXCLUDED.manufacturer)
    ELSE COALESCE(tactical_flights.manufacturer, EXCLUDED.manufacturer)
  END,
  -- Route code: prefer the callsign-based hexdb route; once set, keep it
  route_code = COALESCE(EXCLUDED.route_code, tactical_flights.route_code),
  -- Origin: once set to a real value, never overwrite (flight doesn't change its departure airport)
  origin_airport_icao = CASE
    WHEN tactical_flights.origin_airport_icao IS NULL OR tactical_flights.origin_airport_icao IN ('', '----', 'UNKNOWN')
    THEN EXCLUDED.origin_airport_icao
    ELSE tactical_flights.origin_airport_icao
  END,
  origin_airport_name = CASE
    WHEN tactical_flights.origin_airport_name IS NULL OR tactical_flights.origin_airport_name IN ('', '----', 'Unknown Airport')
    THEN EXCLUDED.origin_airport_name
    ELSE tactical_flights.origin_airport_name
  END,
  origin_country_code = CASE
    WHEN tactical_flights.origin_country_code IS NULL OR tactical_flights.origin_country_code IN ('', '----', 'Unknown Country')
    THEN EXCLUDED.origin_country_code
    ELSE tactical_flights.origin_country_code
  END,
  -- Destination: only update to a real airport if landing; don't overwrite a real destination with EN ROUTE
  destination_airport_icao = CASE
    WHEN EXCLUDED.destination_airport_icao NOT IN ('EN ROUTE', '----', '', 'UNKNOWN') THEN EXCLUDED.destination_airport_icao
    WHEN tactical_flights.destination_airport_icao IS NULL OR tactical_flights.destination_airport_icao IN ('', '----', 'UNKNOWN') THEN EXCLUDED.destination_airport_icao
    ELSE tactical_flights.destination_airport_icao
  END,
  destination_airport_name = CASE
    WHEN EXCLUDED.destination_airport_icao NOT IN ('EN ROUTE', '----', '', 'UNKNOWN') THEN EXCLUDED.destination_airport_name
    WHEN tactical_flights.destination_airport_name IS NULL OR tactical_flights.destination_airport_name IN ('', '----', 'Unknown Airport') THEN EXCLUDED.destination_airport_name
    ELSE tactical_flights.destination_airport_name
  END,
  destination_country_code = COALESCE(EXCLUDED.destination_country_code, tactical_flights.destination_country_code),
  reg_country = CASE
    WHEN tactical_flights.reg_country IS NOT NULL AND TRIM(tactical_flights.reg_country) NOT IN ('', '----', 'Unknown', 'N/A', 'Unknown Country')
    THEN tactical_flights.reg_country
    WHEN EXCLUDED.reg_country IS NOT NULL AND TRIM(EXCLUDED.reg_country) NOT IN ('', '----', 'Unknown', 'N/A', 'Unknown Country')
    THEN TRIM(EXCLUDED.reg_country)
    ELSE COALESCE(tactical_flights.reg_country, EXCLUDED.reg_country)
  END,
  last_seen_source = CASE
    WHEN EXCLUDED.last_seen_source = 'FR24' THEN 'FR24'
    WHEN tactical_flights.last_seen_source = 'FR24' AND EXCLUDED.last_seen_source != 'FR24' THEN 'FR24'
    ELSE EXCLUDED.last_seen_source
  END,
  duplicate_count = EXCLUDED.duplicate_count,
  updated_at = EXCLUDED.updated_at,
  fr24_id = COALESCE(EXCLUDED.fr24_id, tactical_flights.fr24_id),
  flight_number = COALESCE(EXCLUDED.flight_number, tactical_flights.flight_number),
  painted_as = COALESCE(EXCLUDED.painted_as, tactical_flights.painted_as),
  operating_as = COALESCE(EXCLUDED.operating_as, tactical_flights.operating_as),
  eta = COALESCE(EXCLUDED.eta, tactical_flights.eta),
  border_proximity_km = EXCLUDED.border_proximity_km,
  border_zone = CASE
    WHEN EXCLUDED.is_foreign_military = TRUE AND (EXCLUDED.in_inner_zone = TRUE OR EXCLUDED.border_zone IN ('INNER', 'RESTRICTED', 'BREACH')) THEN 'BREACH'
    ELSE EXCLUDED.border_zone
  END,
  nearest_border_country = EXCLUDED.nearest_border_country,
  zone_entered_at = EXCLUDED.zone_entered_at,
  is_foreign_military = EXCLUDED.is_foreign_military,
  border_closing_speed = EXCLUDED.border_closing_speed,
  current_airspace = EXCLUDED.current_airspace,
  is_country_predicted = EXCLUDED.is_country_predicted
"""


def _live_tuple(r, now_dt=None):
    """Convert record to tuple for upsert (includes FR24 + classification + border fields + source priority)."""
    hex_code = (r.get("hex") or "").strip().upper()
    callsign = (r.get("callsign") or "").strip()
    if callsign.upper() == hex_code.upper() or callsign.upper() in ('----', 'N/A', 'UNKNOWN'):
        callsign = ""
    src = r.get("last_seen_source", "unknown")
    priority = 1 if src == "FR24" else (2 if "ADSB" in src or "adsb" in src else 3)
    alt_callsigns = [callsign] if callsign else []
    src_callsigns_json = json.dumps({src.lower(): callsign}) if callsign else "{}"
    obs_dt = now_dt if isinstance(now_dt, datetime) else _record_timestamp(r)
    if obs_dt.tzinfo is None:
        obs_dt = obs_dt.replace(tzinfo=timezone.utc)
    return (
        hex_code, callsign, r.get("registration"), r.get("aircraft_type"),
        r.get("db_flags", 0), r.get("category"), r.get("lat"), r.get("lon"),
        r.get("alt_baro"), r.get("alt_geom"), r.get("ground_speed"), r.get("ias"),
        r.get("tas"), r.get("mach"), r.get("vertical_rate"), r.get("geom_rate"),
        r.get("heading"), r.get("track_rate"), r.get("roll"), r.get("mag_heading"),
        r.get("true_heading"), r.get("target_altitude"), r.get("target_heading"),
        r.get("nav_modes"), r.get("squawk"), r.get("emergency"), r.get("seen_pos"),
        r.get("seen"), r.get("nic"), r.get("wind_direction"), r.get("wind_speed"),
        r.get("oat"), r.get("tat"), r.get("in_inner_zone", False),
        r.get("in_restricted_zone", False), r.get("region_category"), r.get("registered_owner"),
        r.get("operator_code"), r.get("icao_type_code"), r.get("aircraft_model"),
        r.get("manufacturer"), r.get("route_code"), r.get("origin_airport_icao"),
        r.get("destination_airport_icao"), r.get("origin_airport_name"),
        r.get("destination_airport_name"), r.get("origin_airport_iata"),
        r.get("destination_airport_iata"), r.get("origin_country_code"),
        r.get("destination_country_code"), r.get("origin_region_name"),
        r.get("destination_region_name"), r.get("reg_country"),
        src, r.get("duplicate_count", 1),
        obs_dt, obs_dt,
        # FR24-specific fields
        r.get("fr24_id"), r.get("flight_number"), r.get("painted_as"),
        r.get("operating_as"), r.get("eta"),
        # New classification fields
        r.get("aircraft_category"), r.get("aircraft_subcategory"),
        # Border proximity tracking fields
        r.get("border_proximity_km"), r.get("border_zone", "NONE"),
        r.get("nearest_border_country"), r.get("zone_entered_at"),
        r.get("is_foreign_military", False), r.get("border_closing_speed", 0.0),
        r.get("current_airspace"), r.get("is_country_predicted", True),
        # Source callsign tracking
        alt_callsigns, src_callsigns_json, priority
    )


def track_border_events(cur, r):
    """State machine for border zone events audit log & anomalies integration."""
    hex_code = r.get("hex")
    zone = r.get("border_zone", "NONE")
    dist = r.get("border_proximity_km", 999.0)
    
    if not hex_code:
        return
        
    # Get open event for this hex (status OPEN or INVESTIGATING)
    cur.execute("""
        SELECT id, zone, distance_km, status, entered_at 
        FROM flight_tracking_adsb.border_zone_events 
        WHERE hex = %s AND status IN ('OPEN', 'INVESTIGATING')
        ORDER BY entered_at DESC LIMIT 1
    """, (hex_code,))
    open_event = cur.fetchone()
    
    now = datetime.now(timezone.utc)
    
    # Zone categories for comparing severity escalation
    # None/Outer=0, Middle=1, Inner=2, Breach=3
    zone_severity = {"NONE": 0, "OUTER": 0, "MIDDLE": 1, "INNER": 2, "BREACH": 3}
    curr_sev = zone_severity.get(zone, 0)
    
    if open_event:
        event_id, event_zone, event_dist, event_status, entered_at = open_event
        event_sev = zone_severity.get(event_zone, 0)
        
        if curr_sev == 0:
            # Flight exited all zones -> close current event
            cur.execute("""
                UPDATE flight_tracking_adsb.border_zone_events 
                SET exited_at = %s, status = 'RESOLVED', resolution_notes = 'Flight exited surveillance zones.'
                WHERE id = %s
            """, (now, event_id))
        elif curr_sev > event_sev:
            # Escalation -> close old event, open new one
            cur.execute("""
                UPDATE flight_tracking_adsb.border_zone_events 
                SET exited_at = %s, status = 'RESOLVED', resolution_notes = %s
                WHERE id = %s
            """, (now, f"Escalated to {zone} zone.", event_id))
            
            cur.execute("""
                INSERT INTO flight_tracking_adsb.border_zone_events (hex, zone, distance_km, entered_at, status)
                VALUES (%s, %s, %s, %s, 'OPEN')
            """, (hex_code, zone, dist, now))
        elif curr_sev < event_sev:
            # De-escalation -> close old event, open new lower zone event if applicable
            cur.execute("""
                UPDATE flight_tracking_adsb.border_zone_events 
                SET exited_at = %s, status = 'RESOLVED', resolution_notes = %s
                WHERE id = %s
            """, (now, f"De-escalated to {zone} zone.", event_id))
            
            if curr_sev >= 1:
                cur.execute("""
                    INSERT INTO flight_tracking_adsb.border_zone_events (hex, zone, distance_km, entered_at, status)
                    VALUES (%s, %s, %s, %s, 'OPEN')
                """, (hex_code, zone, dist, now))
    else:
        # No open event: if we entered a tracked zone, open one
        if curr_sev >= 1:
            cur.execute("""
                INSERT INTO flight_tracking_adsb.border_zone_events (hex, zone, distance_km, entered_at, status)
                VALUES (%s, %s, %s, %s, 'OPEN')
            """, (hex_code, zone, dist, now))

    # Anomaly database integration for critical inner/breach zone entries (strictly foreign aircraft)
    # Double-guard: also check callsign VT prefix and hex 80-83 range as fallback
    _hex_lower = (r.get("hex") or "").lower().strip()
    _is_indian_hex = any(_hex_lower.startswith(p) for p in ("80", "81", "82", "83"))
    _callsign_up = (r.get("callsign") or "").upper().strip()
    _is_indian_callsign = _callsign_up.startswith("VT")
    _is_unknown = not r.get("aircraft_category") or r.get("aircraft_category") == "Unknown"
    # RULE-005 border-zone alert: only for a TRUSTED non-Indian country (a predicted/unknown nationality is
    # exactly how US-Bangla airliners ended up as "Myanmar military" breaches), once per 6 h per aircraft.
    if zone in ("INNER", "BREACH") and not should_exclude_flight_from_rules(r) and _trusted_foreign(r):
        # Check if there is an active boundary_violation anomaly in the last 6 hours
        cur.execute("""
            SELECT id FROM flight_tracking_adsb.flight_anomalies 
            WHERE hex = %s AND anomaly_type = 'boundary_violation' 
              AND detected_at > NOW() - INTERVAL '6 hours'
            LIMIT 1
        """, (hex_code,))
        has_recent_anom = cur.fetchone()
        
        if not has_recent_anom and _rule_on("boundary_violation", "RULE-005"):
            severity = _severity_for("boundary_violation", "RULE-005", default="critical" if zone == "BREACH" or r.get("is_foreign_military") else "high")
            desc = (
                f"Flight {r.get('callsign', hex_code)} in {zone} zone ({dist:.1f} km from border). "
                f"Nearest country: {r.get('nearest_border_country', 'Unknown')}."
            )
            if r.get("is_foreign_military"):
                desc = "🚨 FOREIGN MILITARY: " + desc
            
            cur.execute("""
                INSERT INTO flight_tracking_adsb.flight_anomalies (
                    hex, callsign, registration, aircraft_type, manufacturer, reg_country,
                    anomaly_type, severity_level, description, detected_lat, detected_lon,
                    in_india_airspace, heading, ground_speed, vertical_rate, altitude_ft,
                    rule_triggered, rule_parameters, source_api, detected_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, (
                hex_code, r.get("callsign"), r.get("registration"), r.get("aircraft_type"),
                r.get("manufacturer"), r.get("reg_country"),
                "boundary_violation", severity, desc, r.get("lat"), r.get("lon"),
                r.get("in_inner_zone", False), r.get("heading", 0), r.get("ground_speed", 0),
                r.get("vertical_rate", 0), r.get("alt_geom", 0),
                "border_proximity_rule", json.dumps({"zone": zone, "distance_km": dist}),
                r.get("last_seen_source", "unknown"), now
            ))


VIP_HEX_SET = {
    # PLAAF VIP Fleet (21 aircraft)
    '7a385c', '7b0b31', '79c7d0', '7bb038', '7bb037', '7bb0e1', '7a385d', 
    '78042a', '7a385e', '780445', '780448', '7a385f', '7a3860', '780485', 
    '78048d', '7803ce', '780074', '780075', '7800c9', '7800ca',
    # PAF VIP Aircraft
    '762bf4',  # j-756 / Pak2
    '766021',  # BFH267
}
VIP_REG_SET = {
    # PLAAF VIP Fleet (21 aircraft)
    'B-4092', 'B-4008', 'B-4009', 'B-4018', 'B-4019', 'B-4020', 'B-4021', 
    'B-4052', 'B-4053', 'B-4023', 'B-4026', 'B-4005', 'B-4006', 'B-4007', 
    'B-4010', 'B-4011', 'B-4060', 'B-4061', 'B-4062', 'B-4063', 'B-4064',
    # PAF VIP Aircraft
    'J-756', 'J-758', 'J-755', 'BFH267', 'PAF754',
}
VIP_CALLSIGN_SET = {
    'PAK2',   # j-756
    'PFF3',   # j-758
    'BFH267', 'PAF754',
}

def is_relevant_target_flight(r):
    """Determine if record is relevant for tactical surveillance and map display.
    Includes: Military, UAV, Unknown/Unclassified, Border Watch targets, VIP Fleet, Indian registered aircraft.
    Filters out standard civil commercial airliners.
    """
    h_code = (r.get("hex") or "").strip().lower()
    reg_code = (r.get("registration") or "").strip().upper()
    cat = (r.get("aircraft_category") or r.get("category") or "").strip()
    ac_type = (r.get("aircraft_type") or "").strip().lower()
    reg_country = (r.get("reg_country") or "").strip().lower()

    # 1. VIP Fleet (PLAAF 21 + PAF 5) — match by hex, registration, or callsign
    callsign_code = (r.get("callsign") or "").strip().upper()
    if (h_code in VIP_HEX_SET
            or reg_code in VIP_REG_SET
            or callsign_code in VIP_CALLSIGN_SET
            or any(vr in reg_code for vr in VIP_REG_SET)):
        return True

    # 2. Military Aircraft
    if cat == "Military" or ac_type in ("military", "military_helicopter") or r.get("is_foreign_military"):
        return True

    # 3. UAV / Drones
    if cat == "UAV" or ac_type == "uav":
        return True

    # 4. Unknown / Unclassified
    if cat in ("Unknown", "Other", "") or ac_type in ("unknown", ""):
        return True

    # 5. Border Watch Targets (active border proximity)
    if r.get("border_zone", "NONE") != "NONE" or (r.get("border_proximity_km", 999.0) <= 150.0):
        return True

    # 6. Indian Registered Aircraft (VT-*)
    reg_country = (r.get("reg_country") or "").strip().lower()
    reg_code = (r.get("registration") or "").strip().upper()
    if reg_country in ("india", "in") or reg_code.startswith("VT-"):
        return True

    return False


_UPSERT_MASTER_REGISTRY_SQL = """
INSERT INTO flight_tracking_adsb.classification_master_aircraft_registry
(icao24, registration, manufacturer, model, owner, category, country)
VALUES %s
ON CONFLICT (icao24) DO UPDATE SET
    registration = COALESCE(EXCLUDED.registration, classification_master_aircraft_registry.registration),
    manufacturer = COALESCE(EXCLUDED.manufacturer, classification_master_aircraft_registry.manufacturer),
    model = COALESCE(EXCLUDED.model, classification_master_aircraft_registry.model),
    owner = COALESCE(EXCLUDED.owner, classification_master_aircraft_registry.owner),
    category = COALESCE(EXCLUDED.category, classification_master_aircraft_registry.category),
    country = CASE
        WHEN classification_master_aircraft_registry.country IS NULL OR classification_master_aircraft_registry.country IN ('', 'Unknown', '----', 'N/A')
        THEN EXCLUDED.country
        ELSE classification_master_aircraft_registry.country
    END;
"""

def _master_reg_tuple(r):
    h = (r.get("hex") or "").strip().upper()
    reg = (r.get("registration") or "").strip()
    mfr = (r.get("manufacturer") or "").strip()
    mdl = (r.get("aircraft_model") or r.get("aircraft_type") or "").strip()
    owner = (r.get("registered_owner") or "").strip()
    # Category is written to the registry only from the data source (_flush_registry_category_fixes) or an
    # operator, never from our own heuristics: a heuristic guess stored here would later read back as a
    # "stage-1 registry" fact.
    cat = None
    cntry = None
    # Only store country in master registry if it is NOT predicted / is verified
    if not r.get("is_country_predicted") and r.get("reg_country"):
        c = (r.get("reg_country") or "").strip()
        c = re.sub(r'\(predicted\)', '', c, flags=re.I).strip()
        if c and c.lower() not in ('unknown', '----', 'n/a', 'none', ''):
            cntry = c
    return (h, reg or None, mfr or None, mdl or None, owner or None, cat or None, cntry or None)



# One alert per aircraft and rule per window. The bulk insert used to have no database-level dedupe, so a
# condition that stayed true (an emergency squawk, a VIP aircraft on radar) re-alerted on every poll.
_DEDUPE_MINUTES = {"emergency_squawk": 60}
_DEDUPE_DEFAULT_MINUTES = 360


def _drop_recent_duplicates(cur, anoms):
    hexes = sorted({(a.get("hex") or "").strip().lower() for a in anoms if a.get("hex")})
    if not hexes:
        return anoms
    cur.execute("""
        SELECT lower(hex), anomaly_type, max(detected_at)
          FROM flight_tracking_adsb.flight_anomalies
         WHERE detected_at > NOW() - INTERVAL '24 hours' AND lower(hex) = ANY(%s)
         GROUP BY 1, 2
    """, (hexes,))
    # the live path runner uses a dict-style cursor: unpacking those rows as tuples silently matched nothing
    last = {}
    for row in cur.fetchall():
        h, t, ts = tuple(row.values()) if isinstance(row, dict) else row
        last[(h, t)] = ts
    now = datetime.now(timezone.utc)
    kept = []
    for a in anoms:
        key = ((a.get("hex") or "").strip().lower(), a.get("anomaly_type"))
        window = timedelta(minutes=_DEDUPE_MINUTES.get(a.get("anomaly_type"), _DEDUPE_DEFAULT_MINUTES))
        if key in last and now - last[key] < window:
            continue
        last[key] = now          # also collapses duplicates inside this batch
        kept.append(a)
    return kept


def _airbase_alert_relevant(r):
    """AIR-001 raises persisted alerts only for aircraft that warrant them: a TRUSTED military aircraft (not Indian),
    a UAV, or an anonymous one (no callsign and no registration - the rule's stated target). Identified civil
    traffic at the civil airports on the priority list (Kathmandu, Dhaka... 26 airliners in the first dry run) and
    aircraft whose military/foreign status is only a guess do not."""
    if is_indian_aircraft(r):
        return False
    if trusted_military(r):
        return True
    if (r.get("aircraft_category") or "") == "UAV" and r.get("category_source") == "feed":
        return True
    return not (r.get("callsign") or "").strip() and not (r.get("registration") or "").strip()


_MIL_INSERT_SQL = """
INSERT INTO flight_tracking_adsb.flight_anomalies (
    hex, callsign, registration, aircraft_type, manufacturer, reg_country,
    anomaly_type, severity_level, description, detected_lat, detected_lon,
    in_india_airspace, heading, ground_speed, vertical_rate, altitude_ft,
    rule_triggered, rule_parameters, source_api, alert_notified, detected_at
) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, FALSE, %s)
RETURNING id
"""

_MIL_LANDING_SQL = """
UPDATE flight_tracking_adsb.flight_anomalies
   SET description = description || %s,
       notes = COALESCE(notes || E'\n', '') || %s,
       rule_parameters = COALESCE(rule_parameters, '{}'::jsonb) || %s::jsonb,
       updated_at = NOW()
 WHERE id = %s
"""


_VARIANTS = None


def _variants():
    global _VARIANTS
    if rule_variants is None:
        return None
    if _VARIANTS is None:
        _VARIANTS = rule_variants.Variants()
    return _VARIANTS


def _system_airports():
    base = (rules.get_rule_by_code("AIR-001") or {}).get("monitored_airports") or []
    base = [str(a).upper().strip() for a in base if a]
    return base or [k for k, ab in rules._AIRBASE_COORDS_CACHE.items() if ab.get("is_priority")]


def _variants_refresh():
    """Reload (at most once a minute) which users have a personal version of a core rule. Never raises."""
    v = _variants()
    if v is None or not rules or time.monotonic() - v.t < v.every:
        return
    try:
        conn = get_conn()
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as vcur:
            v.refresh(vcur, rules.get_rule_by_code, _system_airports, lambda: _alert_config.platform_users())
        conn.commit()
    except Exception as e:
        v.t = time.monotonic()
        print(f"[{_ts()}] Personal rule versions refresh failed: {e}", flush=True)
        try:
            get_conn().rollback()
        except Exception:
            pass


def _insert_variant_alert(cur, r, h, a, email, code, dedupe_hours=6):
    """Store one alert of a user's own version of `code` as a PRIVATE row (visible to that user and admins). Returns the id or None."""
    atype = a.get("anomaly_type") or code
    if dedupe_hours:
        cur.execute("""SELECT 1 FROM flight_tracking_adsb.flight_anomalies
                        WHERE hex = %s AND anomaly_type = %s AND detected_at > NOW() - make_interval(hours => %s)
                          AND rule_parameters->>'variant' = 'true' AND LOWER(rule_parameters->>'owner') = %s AND rule_parameters->>'rule_code' = %s LIMIT 1""",
                    (h, atype, dedupe_hours, email, code))
        if cur.fetchone():
            return None
    params = {**(a.get("rule_parameters") or {}), "rule_code": code, "hex": h, "audience": "private", "owner": email, "variant": True}
    ts = _record_timestamp(r) or datetime.now(timezone.utc)
    cur.execute(_MIL_INSERT_SQL, (
        h, r.get("callsign"), r.get("registration"), r.get("aircraft_type"), r.get("manufacturer"), r.get("reg_country"), atype,
        a.get("severity_level", "high"), a.get("description"), r.get("lat"), r.get("lon"), bool(a.get("airspace", "").lower() == "india") if a.get("airspace") else False,
        r.get("heading") or 0, r.get("ground_speed") or 0, r.get("vertical_rate") or 0, r.get("alt_geom") or 0,
        a.get("rule_triggered") or code, json.dumps(params), r.get("last_seen_source", "unknown"), ts))
    return cur.fetchone()[0]


def _process_military_rules(cur, records):
    """Run MIL-001/002/003 over the trusted military records of one write batch.

    Per-aircraft sortie state lives in flight_tracking_adsb.mil_track_state (survives restarts).
    A landing in an airspace that already has an alert this sortie updates that alert's row.
    """
    if not (mil_rules and rules):
        return
    _variants_refresh()
    cand = [
        r for r in records
        if r.get("hex") and r.get("aircraft_category") == "Military"
        and r.get("category_source") in ("feed", "registry", "user_verified")
    ]
    if not cand:
        return
    cur.execute("SAVEPOINT mil_rules")
    try:
        hexes = [r["hex"].strip().lower() for r in cand]
        cur.execute("SELECT hex, state FROM flight_tracking_adsb.mil_track_state WHERE hex = ANY(%s)", (hexes,))
        states = {h: st for h, st in cur.fetchall()}
        new_states = []
        for r in cand:
            h = r["hex"].strip().lower()
            alerts, landings, st = mil_rules.evaluate(r, states.get(h), rules.get_rule_by_code)
            if st is None:
                continue
            for a in alerts:
                ts = _record_timestamp(r) or datetime.now(timezone.utc)
                cur.execute(_MIL_INSERT_SQL, (
                    h, r.get("callsign"), r.get("registration"), r.get("aircraft_type"),
                    r.get("manufacturer"), r.get("reg_country"), a["anomaly_type"], a["severity_level"],
                    a["description"], r.get("lat"), r.get("lon"), a["airspace"].lower() == "india",
                    r.get("heading") or 0, r.get("ground_speed") or 0, r.get("vertical_rate") or 0,
                    r.get("alt_geom") or 0, f"rule_{a['rule_code'].lower()}",
                    json.dumps(a["rule_parameters"]), r.get("last_seen_source", "unknown"), ts,
                ))
                st["alerted"][a["event_key"]]["row_id"] = cur.fetchone()[0]
                try:
                    rules.send_alert_notifications(a["anomaly_type"], a["description"], h, r, rule_code=a["rule_code"])
                except Exception as ex_n:
                    print(f"[{_ts()}] MIL notification error for {h}: {ex_n}", flush=True)
            for l in landings:
                if l.get("row_id"):
                    when = mil_rules._fmt(mil_rules._aware(l["landed_at"]))
                    cur.execute(_MIL_LANDING_SQL, (
                        f" LANDED in {l['airspace']} at {when}.",
                        f"Landed in {l['airspace']} at {when} ({l['lat']:.4f}, {l['lon']:.4f}).",
                        json.dumps({"landed": True, "landed_at": l["landed_at"], "landed_airspace": l["airspace"]}),
                        l["row_id"],
                    ))
                    # The entry alert already notified; the landing is a follow-up the operator should also see.
                    try:
                        cs = r.get("callsign") or r.get("registration") or h.upper()
                        rules.send_alert_notifications(
                            mil_rules.RULE_NAMES[l["rule_code"]][0],
                            f"[{l['rule_code']}] UPDATE: {cs} ({r.get('reg_country') or 'unknown'}) LANDED in {l['airspace']} at {when} "
                            f"- follow-up to the earlier entry alert.", h, r, rule_code=l["rule_code"])
                    except Exception as ex_l:
                        print(f"[{_ts()}] MIL landing notification error for {h}: {ex_l}", flush=True)
            new_states.append((h, psycopg2.extras.Json(st)))
        # Each user's own version of MIL-001/002/003 (their countries / distance): the same state machine, its own state per user,
        # alerts stored as private rows. Rules the user did not change are left to the shared alert.
        vmap = _variants().for_rules(("MIL-001", "MIL-002", "MIL-003")) if _variants() else {}
        if vmap:
            vkeys = [f"{r['hex'].strip().lower()}#u{uid}" for r in cand for uid in vmap]
            cur.execute("SELECT hex, state FROM flight_tracking_adsb.mil_track_state WHERE hex = ANY(%s)", (vkeys,))
            vstates = {k: v for k, v in cur.fetchall()}
            for uid, (email, mine) in vmap.items():
                cfg_user = (lambda code, _m=mine: _m.get(code) or rules.get_rule_by_code(code))
                for r in cand:
                    h = r["hex"].strip().lower()
                    skey = f"{h}#u{uid}"
                    alerts, landings, st = mil_rules.evaluate(r, vstates.get(skey), cfg_user)
                    if st is None:
                        continue
                    for a in alerts:
                        if a["rule_code"] not in mine:
                            continue
                        rid = _insert_variant_alert(cur, r, h, {**a, "rule_triggered": f"rule_{a['rule_code'].lower()}"}, email, a["rule_code"], dedupe_hours=0)
                        st["alerted"][a["event_key"]]["row_id"] = rid
                    for l in landings:
                        if l.get("row_id") and l["rule_code"] in mine:
                            when = mil_rules._fmt(mil_rules._aware(l["landed_at"]))
                            cur.execute(_MIL_LANDING_SQL, (
                                f" LANDED in {l['airspace']} at {when}.",
                                f"Landed in {l['airspace']} at {when} ({l['lat']:.4f}, {l['lon']:.4f}).",
                                json.dumps({"landed": True, "landed_at": l["landed_at"], "landed_airspace": l["airspace"]}), l["row_id"]))
                    new_states.append((skey, psycopg2.extras.Json(st)))
        if new_states:
            psycopg2.extras.execute_values(cur, """
                INSERT INTO flight_tracking_adsb.mil_track_state (hex, state, updated_at)
                VALUES %s
                ON CONFLICT (hex) DO UPDATE SET state = EXCLUDED.state, updated_at = EXCLUDED.updated_at
            """, new_states, template="(%s, %s, NOW())")
        cur.execute("RELEASE SAVEPOINT mil_rules")
    except Exception as ex:
        print(f"[{_ts()}] Error evaluating military boundary rules: {ex}", flush=True)
        cur.execute("ROLLBACK TO SAVEPOINT mil_rules")


def write_flights(records: list, predictions: list, anomalies: list, collected_at=None):
    """Write records to tactical_flights, predictions, and anomalies, and trigger border state machine."""
    if not records:
        return

    # Filter records to store ONLY target flights displayed on map
    records = [r for r in records if is_relevant_target_flight(r)]
    if not records:
        return

    try:
        conn = get_conn()
        with conn.cursor() as cur:
            psycopg2.extras.execute_values(cur, _UPSERT_LIVE_SQL, [_live_tuple(r, now_dt=collected_at) for r in records])
            
            # Auto-learn live telemetry into Master Aircraft Registry (no duplicates)
            try:
                # Only real 24-bit ICAO addresses may become registry rows: FR24 radar ids (8 chars) change per flight and
                # had grown into 505k junk rows (46% of the registry) that can never match a later sighting.
                master_tuples = [_master_reg_tuple(r) for r in records
                                 if r.get("hex") and valid_icao_hex(r["hex"]) and (r.get("reg_country") or r.get("registration"))]
                if master_tuples:
                    psycopg2.extras.execute_values(cur, _UPSERT_MASTER_REGISTRY_SQL, master_tuples)
            except Exception as ex_mreg:
                pass

            # MIL-001/002/003 (geographic, provenance-gated) -- see mil_rules.py
            _process_military_rules(cur, records)

            # Execute border tracking state machine only for active border zone records
            for r in records:
                if r.get("border_zone", "NONE") != "NONE":
                    try:
                        track_border_events(cur, r)
                    except Exception as ex_border:
                        print(f"[{_ts()}] Error tracking border events for {r.get('hex')}: {ex_border}", flush=True)

                # Check VIP Live detection
                h_code = (r.get("hex") or "").strip().lower()
                reg_code = (r.get("registration") or "").strip().upper()
                if h_code in VIP_HEX_SET or reg_code in VIP_REG_SET or any(vr in reg_code for vr in VIP_REG_SET):
                    try:
                        cur.execute("""
                            SELECT id FROM flight_tracking_adsb.flight_anomalies
                            WHERE hex = %s AND anomaly_type = 'vip_aircraft_detected'
                              AND detected_at > NOW() - INTERVAL '6 hours'
                            LIMIT 1
                        """, (h_code,))
                        if not cur.fetchone():
                            vip_sev = _severity_for("vip_aircraft_detected", "RULE-VIP-001", default="critical")
                            desc = f"👑 LIVE VIP AIRCRAFT DETECTED: PLAAF VIP Aircraft {reg_code or h_code} ({r.get('aircraft_model', 'VIP Fleet')}) active on live radar feed at coordinates {r.get('lat')}, {r.get('lon')}."
                            cur.execute("""
                                INSERT INTO flight_tracking_adsb.flight_anomalies (
                                    hex, callsign, registration, aircraft_type, manufacturer, reg_country,
                                    anomaly_type, severity_level, description, detected_lat, detected_lon,
                                    in_india_airspace, heading, ground_speed, vertical_rate, altitude_ft,
                                    rule_triggered, rule_parameters, source_api, alert_notified, detected_at
                                ) VALUES (%s, %s, %s, %s, %s, %s, 'vip_aircraft_detected', %s, %s, %s, %s, %s, %s, %s, %s, %s, 'vip_live_rule', %s, %s, FALSE, NOW())
                            """, (
                                h_code, r.get("callsign"), reg_code, r.get("aircraft_type") or "VIP",
                                r.get("manufacturer"), r.get("reg_country") or "China",
                                vip_sev, desc, r.get("lat"), r.get("lon"), False, r.get("heading", 0), r.get("ground_speed", 0),
                                r.get("vertical_rate", 0), r.get("alt_geom", 0),
                                json.dumps({"vip_reg": reg_code, "hex": h_code}), r.get("last_seen_source", "unknown")
                            ))
                    except Exception as ex_vip:
                        print(f"[{_ts()}] Error recording VIP anomaly for {h_code}: {ex_vip}", flush=True)

                # Check PoL spatial corridor deviation
                if r.get("pol_spatial_deviation"):
                    try:
                        cur.execute("""
                            SELECT id FROM flight_tracking_adsb.flight_anomalies
                            WHERE hex = %s AND anomaly_type = 'spatial_deviation'
                              AND detected_at > NOW() - INTERVAL '6 hours'
                            LIMIT 1
                        """, (h_code,))
                        if not cur.fetchone() and _rule_on("spatial_deviation", "RULE-010"):
                            pol_sev = _severity_for("spatial_deviation", "RULE-010", default="high")
                            dev_desc = r.get("pol_spatial_desc") or f"Aircraft {h_code} diverging from historical routing corridor."
                            cur.execute("""
                                INSERT INTO flight_tracking_adsb.flight_anomalies (
                                    hex, callsign, registration, aircraft_type, manufacturer, reg_country,
                                    anomaly_type, severity_level, description, detected_lat, detected_lon,
                                    in_india_airspace, heading, ground_speed, vertical_rate, altitude_ft,
                                    rule_triggered, rule_parameters, source_api, alert_notified, detected_at
                                ) VALUES (%s, %s, %s, %s, %s, %s, 'spatial_deviation', %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pol_corridor_rule', %s, %s, FALSE, NOW())
                            """, (
                                h_code, r.get("callsign"), reg_code, r.get("aircraft_type"),
                                r.get("manufacturer"), r.get("reg_country"),
                                pol_sev, dev_desc, r.get("lat"), r.get("lon"), False, r.get("heading", 0), r.get("ground_speed", 0),
                                r.get("vertical_rate", 0), r.get("alt_geom", 0),
                                json.dumps({"hex": h_code}), r.get("last_seen_source", "unknown")
                            ))
                    except Exception as ex_pol:
                        print(f"[{_ts()}] Error recording PoL anomaly for {h_code}: {ex_pol}", flush=True)

                # ── Custom User-Defined Rules Evaluation ───────────────────────
                if rules and hasattr(rules, 'eval_custom_rule'):
                    try:
                        # rules are cached by _refresh_target_watch (once a minute): this used to query the database
                        # once per aircraft per poll. Identity-only rules (hex/callsign/registration) run in the
                        # raw-feed target watch and are skipped here to avoid a second alert.
                        cr_list = rules.get_all_custom_rules_cache() if hasattr(rules, 'get_all_custom_rules_cache') else []
                        for cr in cr_list:
                            if target_watch and target_watch.is_identity_rule(cr):
                                continue
                            if cr and cr.get('enabled', True) and rules.eval_custom_rule(r, cr):
                                r_code = cr.get('rule_code', 'CUSTOM-001')
                                cr_anom_t = cr.get('anomaly_type') or f"custom_{r_code.lower().replace('-', '_')}"
                                # per rule: older rules all share anomaly_type 'custom_rule', so the rule code is part of the key
                                cur.execute("""
                                    SELECT id FROM flight_tracking_adsb.flight_anomalies
                                    WHERE hex = %s AND anomaly_type = %s AND rule_parameters::jsonb->>'rule_code' = %s
                                      AND detected_at > NOW() - INTERVAL '6 hours'
                                    LIMIT 1
                                """, (h_code, cr_anom_t, r_code))
                                if not cur.fetchone():
                                    c_name = cr.get('name', 'Custom Rule')
                                    c_desc = cr.get('description') or 'Triggered by custom rule pattern.'
                                    cr_desc_text = f"[{r_code}] {c_name}: {c_desc}"
                                    cur.execute("""
                                        INSERT INTO flight_tracking_adsb.flight_anomalies (
                                            hex, callsign, registration, aircraft_type, manufacturer, reg_country,
                                            anomaly_type, severity_level, description, detected_lat, detected_lon,
                                            in_india_airspace, heading, ground_speed, vertical_rate, altitude_ft,
                                            rule_triggered, rule_parameters, source_api, alert_notified, detected_at
                                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, FALSE, NOW())
                                    """, (
                                        h_code, r.get("callsign"), r.get("registration"), r.get("aircraft_type"),
                                        r.get("manufacturer"), r.get("reg_country"), cr_anom_t,
                                        cr.get("severity_level", "high"), cr_desc_text, r.get("lat"), r.get("lon"),
                                        r.get("in_inner_zone", False), r.get("heading", 0), r.get("ground_speed", 0),
                                        r.get("vertical_rate", 0), r.get("alt_geom", 0),
                                        f"rule_{r_code.lower().replace('-', '_')}",
                                        json.dumps({"rule_code": r_code, "hex": h_code, **rules.audience_params(cr)}),
                                        r.get("last_seen_source", "unknown")
                                    ))
                                    if hasattr(rules, 'send_alert_notifications'):
                                        rules.send_alert_notifications(cr_anom_t, cr_desc_text, h_code, r, rule_code=r_code)
                    except Exception as ex_cr:
                        print(f"[{_ts()}] Error checking custom rules for {h_code}: {ex_cr}", flush=True)

                # ── GEOTAG & Priority Airbase Rules Evaluation (AIR-001 & GEO-001) ──
                if rules and (hasattr(rules, 'eval_priority_airbase_rule') or hasattr(rules, 'eval_geofence_rule')):
                    try:
                        geo_air_anomalies = []
                        if hasattr(rules, 'eval_priority_airbase_rule') and _airbase_alert_relevant(r):
                            geo_air_anomalies.extend(rules.eval_priority_airbase_rule(r) or [])
                        if hasattr(rules, 'eval_geofence_rule'):
                            geo_air_anomalies.extend(rules.eval_geofence_rule(r) or [])
                        
                        for ga in geo_air_anomalies:
                            ga_type = ga.get("anomaly_type", "geotag_alert")
                            cur.execute("""
                                SELECT id FROM flight_tracking_adsb.flight_anomalies
                                WHERE hex = %s AND anomaly_type = %s
                                  AND detected_at > NOW() - INTERVAL '6 hours'
                                LIMIT 1
                            """, (h_code, ga_type))
                            if not cur.fetchone():
                                cur.execute("""
                                    INSERT INTO flight_tracking_adsb.flight_anomalies (
                                        hex, callsign, registration, aircraft_type, manufacturer, reg_country,
                                        anomaly_type, severity_level, description, detected_lat, detected_lon,
                                        in_india_airspace, heading, ground_speed, vertical_rate, altitude_ft,
                                        rule_triggered, rule_parameters, source_api, alert_notified, detected_at
                                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, FALSE, NOW())
                                """, (
                                    h_code, r.get("callsign"), r.get("registration"), r.get("aircraft_type"),
                                    r.get("manufacturer"), r.get("reg_country"), ga_type,
                                    ga.get("severity_level", "critical"), ga.get("description"), r.get("lat"), r.get("lon"),
                                    r.get("in_inner_zone", False), r.get("heading", 0), r.get("ground_speed", 0),
                                    r.get("vertical_rate", 0), r.get("alt_geom", 0),
                                    ga.get("rule_code", "GEOTAG"),
                                    json.dumps({"rule_code": ga.get("rule_code"), "hex": h_code, "geotag": True}),
                                    r.get("last_seen_source", "unknown")
                                ))
                        # each user's own version of AIR-001 (their airports / distances): private rows for that user only
                        if _airbase_alert_relevant(r) and _variants():
                            for _uid, _email, _rule in _variants().for_rule("AIR-001"):
                                for ga in (rules.eval_priority_airbase_rule(r, rule=_rule, notify=False) or []):
                                    _insert_variant_alert(cur, r, h_code, {**ga, "rule_triggered": "AIR-001"}, _email, "AIR-001")
                    except Exception as ex_geo:
                        print(f"[{_ts()}] Error checking GEOTAG rules for {h_code}: {ex_geo}", flush=True)

                # ── Emergency Squawk & Abnormality Evaluation ──
                if rules and hasattr(rules, 'eval_emergency_squawk_rule'):
                    try:
                        sq_anomalies = rules.eval_emergency_squawk_rule(r) or []
                        for sqa in sq_anomalies:
                            sqa_type = sqa.get("anomaly_type", "emergency_squawk")
                            cur.execute("""
                                SELECT id FROM flight_tracking_adsb.flight_anomalies
                                WHERE hex = %s AND anomaly_type = %s
                                  AND detected_at > NOW() - INTERVAL '60 minutes'
                                LIMIT 1
                            """, (h_code, sqa_type))
                            if not cur.fetchone():
                                cur.execute("""
                                    INSERT INTO flight_tracking_adsb.flight_anomalies (
                                        hex, callsign, registration, aircraft_type, manufacturer, reg_country,
                                        anomaly_type, severity_level, description, detected_lat, detected_lon,
                                        in_india_airspace, heading, ground_speed, vertical_rate, altitude_ft,
                                        rule_triggered, rule_parameters, source_api, alert_notified, detected_at
                                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, FALSE, NOW())
                                """, (
                                    h_code, r.get("callsign"), r.get("registration"), r.get("aircraft_type"),
                                    r.get("manufacturer"), r.get("reg_country"), sqa_type,
                                    sqa.get("severity_level", "critical"), sqa.get("description"), r.get("lat"), r.get("lon"),
                                    r.get("in_inner_zone", False), r.get("heading", 0), r.get("ground_speed", 0),
                                    r.get("vertical_rate", 0), r.get("alt_geom", 0),
                                    "SQUAWK-EMERGENCY",
                                    json.dumps({"squawk": sqa.get("squawk"), "hex": h_code}),
                                    r.get("last_seen_source", "unknown")
                                ))
                    except Exception as ex_sq:
                        print(f"[{_ts()}] Error checking emergency squawks for {h_code}: {ex_sq}", flush=True)

                # (Watchlist live detection moved to the raw-feed target watch: _run_target_watch)

            if predictions:
                psycopg2.extras.execute_values(
                    cur,
                    """INSERT INTO flight_tracking_adsb.tactical_flight_predictions
                       (hex, callsign, source_timestamp, prediction_generated_at, model_run_tag,
                        horizon_minutes, current_lat, current_lon, predicted_lat, predicted_lon,
                        delta_north_m, delta_east_m, created_at)
                       VALUES %s""",
                    [(p["hex"], p.get("callsign"), p.get("source_timestamp"),
                      p.get("prediction_generated_at"), p.get("model_run_tag"),
                      p.get("horizon_minutes"), p.get("current_lat"), p.get("current_lon"),
                      p.get("predicted_lat"), p.get("predicted_lon"),
                      p.get("delta_north_m"), p.get("delta_east_m"), datetime.now(timezone.utc))
                     for p in predictions]
                )
            
            if anomalies:
                anomalies = _drop_recent_duplicates(cur, anomalies)
            if anomalies:
                psycopg2.extras.execute_values(cur, _INSERT_ANOMALIES_SQL, [_anomaly_tuple(a, now_dt=collected_at) for a in anomalies])
        
        conn.commit()
    except Exception as e:
        print(f"[{_ts()}] DB write error: {e}", flush=True)
        try:
            get_conn().rollback()
        except Exception:
            pass


_INSERT_HISTORY_SQL = """
INSERT INTO flight_tracking_adsb.tactical_flight_history
(hex, callsign, registration, aircraft_type, lat, lon, alt_baro, alt_geom,
 ground_speed, heading, vertical_rate, squawk, emergency, in_inner_zone,
 region_category, db_flags, category, registered_owner, operator_code,
 icao_type_code, aircraft_model, manufacturer, origin_airport_icao,
 destination_airport_icao, reg_country, duplicate_count, last_seen_source,
 fr24_id, flight_number, painted_as, operating_as, eta,
 aircraft_category, aircraft_subcategory,
 border_proximity_km, border_zone, nearest_border_country, zone_entered_at,
 is_foreign_military, border_closing_speed, current_airspace, is_country_predicted, timestamp)
VALUES %s
"""


def _record_timestamp(r):
    """The record's own captured timestamp (set once per-aircraft in build_record),
    not the instant this row happens to be written to the DB -- otherwise every
    aircraft in the same write_history() batch ends up stamped with the exact
    same write-time instant instead of when it was actually observed."""
    ts = r.get("timestamp")
    if isinstance(ts, str) and ts:
        try:
            dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except Exception:
            pass
    elif isinstance(ts, datetime):
        return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


def _history_tuple(r):
    """Convert record to tuple for history insert (includes FR24 + classification + border fields)."""
    return (
        r.get("hex"), r.get("callsign"), r.get("registration"), r.get("aircraft_type"),
        r.get("lat"), r.get("lon"), r.get("alt_baro"), r.get("alt_geom"),
        r.get("ground_speed"), r.get("heading"), r.get("vertical_rate"),
        r.get("squawk"), r.get("emergency"), r.get("in_inner_zone", False),
        r.get("region_category"), r.get("db_flags", 0), r.get("category"),
        r.get("registered_owner"), r.get("operator_code"), r.get("icao_type_code"),
        r.get("aircraft_model"), r.get("manufacturer"), r.get("origin_airport_icao"),
        r.get("destination_airport_icao"), r.get("reg_country"),
        r.get("duplicate_count", 1), r.get("last_seen_source", "unknown"),
        # FR24-specific fields
        r.get("fr24_id"), r.get("flight_number"), r.get("painted_as"),
        r.get("operating_as"), r.get("eta"),
        # New classification fields
        r.get("aircraft_category"), r.get("aircraft_subcategory"),
        # Border proximity tracking fields
        r.get("border_proximity_km"), r.get("border_zone", "NONE"),
        r.get("nearest_border_country"), r.get("zone_entered_at"),
        r.get("is_foreign_military", False), r.get("border_closing_speed", 0.0),
        r.get("current_airspace"), r.get("is_country_predicted", True),
        _record_timestamp(r),
    )


_INSERT_ANOMALIES_SQL = """
INSERT INTO flight_tracking_adsb.flight_anomalies
(hex, callsign, registration, aircraft_type, manufacturer, reg_country,
 anomaly_type, severity_level, description, detected_lat, detected_lon,
 in_india_airspace, heading, ground_speed, vertical_rate, altitude_ft,
 rule_triggered, rule_parameters, source_api, detected_at)
VALUES %s
"""


def _anomaly_tuple(a, now_dt=None):
    """Convert anomaly to tuple for insert."""
    det_dt = now_dt if isinstance(now_dt, datetime) else datetime.now(timezone.utc)
    if det_dt.tzinfo is None:
        det_dt = det_dt.replace(tzinfo=timezone.utc)
    return (
        a.get("hex"), a.get("callsign"), a.get("registration"), a.get("aircraft_type"),
        a.get("manufacturer"), a.get("reg_country"), a.get("anomaly_type"),
        a.get("severity_level"), a.get("description"), a.get("detected_lat"),
        a.get("detected_lon"), a.get("in_india_airspace", False), a.get("heading"),
        a.get("ground_speed"), a.get("vertical_rate"), a.get("altitude_ft"),
        a.get("rule_triggered"), json.dumps(a.get("rule_parameters", {})),
        a.get("source_api", "unknown"), det_dt,
    )





_LAST_HISTORY_WRITE_TS = {}


def write_history(records: list, collected_at=None):
    """Write sampled records to history table (15s cadence per aircraft)."""
    if not records:
        return

    now_ts = collected_at.timestamp() if isinstance(collected_at, datetime) else time.time()
    sampled_records = []
    for r in records:
        h = (r.get("hex") or "").lower()
        if not h:
            continue
        last_ts = _LAST_HISTORY_WRITE_TS.get(h, 0)
        if now_ts - last_ts >= 15.0:
            _LAST_HISTORY_WRITE_TS[h] = now_ts
            sampled_records.append(r)

    if not sampled_records:
        return

    try:
        conn = get_conn()
        with conn.cursor() as cur:
            psycopg2.extras.execute_values(cur, _INSERT_HISTORY_SQL, [_history_tuple(r) for r in sampled_records])
        conn.commit()
    except Exception as e:
        print(f"[{_ts()}] History write error: {e}", flush=True)
        # Reset last write timestamps so failed records get retried on next poll cycle
        for r in sampled_records:
            h = (r.get("hex") or "").lower()
            if h in _LAST_HISTORY_WRITE_TS:
                _LAST_HISTORY_WRITE_TS[h] = 0
        try:
            get_conn().rollback()
        except Exception:
            pass


# ═══════════════════════════════════════════════════════════════════════════════
# TARGET WATCH: custom identity rules + watchlist, on the RAW feed (see target_watch.py)
# ═══════════════════════════════════════════════════════════════════════════════
_TW_REFRESH_SEC = 60
_tw_last_load = -1e9
_tw_identity_rules = []
_tw_wl_by_hex, _tw_wl_by_call = {}, {}
_tw_state = {}                 # (code, id) -> last time seen on the air (monotonic seconds)
_tw_state_trim = 0.0


def _refresh_target_watch(force=False):
    """Load enabled custom rules + active watchlist once a minute (not once per aircraft). Never raises."""
    global _tw_last_load, _tw_identity_rules, _tw_wl_by_hex, _tw_wl_by_call
    if not target_watch or (not force and time.monotonic() - _tw_last_load < _TW_REFRESH_SEC):
        return
    _tw_last_load = time.monotonic()
    try:
        conn = get_conn()
        with conn.cursor() as cur:
            if rules and hasattr(rules, "sync_custom_rules_cache"):
                rules.sync_custom_rules_cache(cur)        # keeps send_email / enabled flags for notifications
            _tw_identity_rules = [r for r in rules.get_all_custom_rules_cache() if r.get("enabled", True) and target_watch.is_identity_rule(r)]
            cur.execute("SELECT icao_hex, callsign, notes, id, owner_email, visibility FROM flight_tracking_adsb.adsb_watchlist WHERE is_active = TRUE")
            _tw_wl_by_hex, _tw_wl_by_call = target_watch.build_watchlist_index(cur.fetchall())
            _WATCHLIST_CACHE["hex_set"] = set(_tw_wl_by_hex)          # still read by the live path-rule candidate selection
            _WATCHLIST_CACHE["callsign_set"] = set(_tw_wl_by_call)
        conn.commit()
    except Exception as e:
        print(f"[{_ts()}] Target-watch refresh failed: {e}", flush=True)
        try:
            get_conn().rollback()
        except Exception:
            pass


def _tw_record(ac, src):
    def first(*keys):
        for k in keys:
            if ac.get(k) is not None:
                return ac.get(k)
        return None
    return {
        "hex": (ac.get("hex") or "").strip().lower(), "callsign": (ac.get("callsign") or ac.get("flight") or "").strip(),
        "registration": ac.get("registration") or ac.get("r"), "aircraft_type": ac.get("aircraft_type"),
        "reg_country": ac.get("reg_country"), "lat": first("lat"), "lon": first("lon", "lng"),
        "alt_geom": first("alt_geom", "alt_baro"), "ground_speed": first("ground_speed", "gs"),
        "heading": first("heading", "track"), "vertical_rate": first("vertical_rate", "baro_rate"),
        "squawk": ac.get("squawk"), "last_seen_source": src,
    }


_PLATFORM = {"t": -1e9, "admins": set(), "users": set()}
_tw_open = {}                      # (watch_id, ident) -> {"id": sighting id, "last": monotonic}
_tw_open_loaded = False
_tw_suggested = {}                 # watch_id -> hex already suggested


def _platform_emails():
    """Active platform accounts (admins / users) from app_users (or local mirror), cached for 5 minutes. Never raises."""
    if time.monotonic() - _PLATFORM["t"] < 300:
        return
    _PLATFORM["t"] = time.monotonic()
    rows = None
    try:
        from auth.user_store import NEWS_PG
        kw = dict(NEWS_PG.as_dsn_kwargs())
        kw["connect_timeout"] = 5
        c = psycopg2.connect(**kw)
        try:
            c.set_session(readonly=True)
            with c.cursor() as cur:
                cur.execute("SELECT lower(email), role FROM app_users WHERE is_active AND COALESCE(email, '') <> ''")
                rows = cur.fetchall()
        finally:
            c.close()
    except Exception as e:
        try:
            c = get_conn()
            try:
                with c.cursor() as cur:
                    cur.execute(
                        "SELECT lower(email), role FROM flight_tracking_adsb.platform_users_mirror "
                        "WHERE active AND COALESCE(email, '') <> ''"
                    )
                    rows = cur.fetchall()
            finally:
                c.close()
        except Exception as mirror_err:
            print(f"[{_ts()}] Platform e-mail lookup failed (keeping previous list): {e}; mirror fallback failed: {mirror_err}", flush=True)
            return
    if rows is not None:
        _PLATFORM["admins"] = {e for e, r in rows if r == "admin"}
        _PLATFORM["users"] = {e for e, r in rows if r != "admin"}


def _watch_recipients(entry):
    """Who is told when a watchlist target goes on task.
    shared (added by an admin)  -> everyone;  private (added by a user) -> that user + all admins."""
    _platform_emails()
    admins, users = _PLATFORM["admins"], _PLATFORM["users"]
    owner = (entry.get("owner_email") or "").strip().lower()
    if (entry.get("visibility") or "shared") == "shared":
        out = admins | users
    else:
        out = admins | ({owner} if "@" in owner else set())
    if not out and notifications and getattr(notifications, "ALERT_EMAIL_RECIPIENT", None):
        out = {notifications.ALERT_EMAIL_RECIPIENT}      # account lookup unavailable: do not go silent
    return sorted(out)


def _record_sightings(cur, present):
    """On-task history: extend the open sighting of each watched flight seen in this poll, or start a new one after a
    watchlist_schema.SIGHTING_GAP_MINUTES gap. Also learns the ICAO hex of callsign-only entries."""
    global _tw_open_loaded
    if not present or not watchlist_schema:
        return
    now_m, now_dt = time.monotonic(), datetime.now(timezone.utc)
    gap = watchlist_schema.SIGHTING_GAP_MINUTES * 60
    if not _tw_open_loaded:
        cur.execute("SELECT id, watch_id, ident FROM flight_tracking_adsb.watch_sightings WHERE last_seen > NOW() - make_interval(mins => %s)",
                    (watchlist_schema.SIGHTING_GAP_MINUTES,))
        for sid, wid, ident in cur.fetchall():
            _tw_open[(wid, ident)] = {"id": sid, "last": now_m}
        _tw_open_loaded = True
    updates, inserts, seen, learn = [], [], set(), []
    for p in present:
        e, v = p["entry"], p["view"]
        wid = e.get("id")
        if wid is None:
            continue
        ident = v["hex"] or v["callsign"] or v["registration"]
        if (wid, ident) in seen:
            continue
        seen.add((wid, ident))
        rec = _tw_record(p["ac"], p["src"])
        lat = rec["lat"] if isinstance(rec["lat"], (int, float)) else None
        lon = rec["lon"] if isinstance(rec["lon"], (int, float)) else None
        alt = int(rec["alt_geom"]) if isinstance(rec["alt_geom"], (int, float)) else None
        o = _tw_open.get((wid, ident))
        if o and now_m - o["last"] < gap:
            updates.append((o["id"], now_dt, lat, lon, alt))
            o["last"] = now_m
        else:
            inserts.append(((wid, ident), (wid, ident, rec["hex"].upper() or None, rec["callsign"] or None, now_dt, now_dt,
                                           lat, lon, lat, lon, alt, p["src"])))
        if not e.get("hex") and v["hex"] and valid_icao_hex(v["hex"]) and _tw_suggested.get(wid) != v["hex"]:
            _tw_suggested[wid] = v["hex"]
            learn.append((v["hex"], wid))
    if updates:
        psycopg2.extras.execute_values(cur, """
            UPDATE flight_tracking_adsb.watch_sightings s
               SET last_seen = v.ts, reports = s.reports + 1, last_lat = COALESCE(v.lat, s.last_lat), last_lon = COALESCE(v.lon, s.last_lon),
                   max_alt = CASE WHEN v.alt IS NULL THEN s.max_alt WHEN s.max_alt IS NULL THEN v.alt ELSE GREATEST(s.max_alt, v.alt) END
              FROM (VALUES %s) AS v(id, ts, lat, lon, alt) WHERE s.id = v.id
        """, updates, template="(%s::bigint, %s::timestamptz, %s::float8, %s::float8, %s::int)")
    if inserts:
        ids = psycopg2.extras.execute_values(cur, """
            INSERT INTO flight_tracking_adsb.watch_sightings
                (watch_id, ident, hex, callsign, first_seen, last_seen, first_lat, first_lon, last_lat, last_lon, max_alt, source)
            VALUES %s RETURNING id
        """, [row for _k, row in inserts], fetch=True)
        for (key, _row), (sid,) in zip(inserts, ids):
            _tw_open[key] = {"id": sid, "last": now_m}
    for hx, wid in learn:
        cur.execute("UPDATE flight_tracking_adsb.adsb_watchlist SET suggested_hex = %s WHERE id = %s AND COALESCE(icao_hex, '') = ''", (hx, wid))


def _write_sightings(present):
    """On-task history for the Preferences window. Runs AFTER the alert check of the same poll, so the 'already on
    task' lookup below sees the previous poll's sighting, not this one's."""
    if not present:
        return
    try:
        conn = get_conn()
        with conn.cursor() as cur:
            _record_sightings(cur, present)
        conn.commit()
    except Exception as e:
        print(f"[{_ts()}] Sighting history write failed: {e}", flush=True)
        try:
            get_conn().rollback()
        except Exception:
            pass


def _run_target_watch(raw_pairs, collected_at=None):
    """Alert for every custom-rule / watchlist target that has just come on the air. Never raises."""
    present = []
    try:
        _run_target_watch_inner(raw_pairs, present, collected_at=collected_at)
    finally:
        _write_sightings(present)


def _run_target_watch_inner(raw_pairs, present, collected_at=None):
    global _tw_state_trim
    if not target_watch or not raw_pairs:
        return
    _refresh_target_watch()
    if not (_tw_identity_rules or _tw_wl_by_hex or _tw_wl_by_call):
        return
    now = time.monotonic()
    hits = target_watch.scan(raw_pairs, _tw_identity_rules, _tw_wl_by_hex, _tw_wl_by_call, _tw_state, now, present_out=present)
    if now - _tw_state_trim > 3600:                      # forget aircraft not seen for 2 h
        _tw_state_trim = now
        for k in [k for k, t in _tw_state.items() if now - t > 7200]:
            _tw_state.pop(k, None)
    if not hits:
        return
    new_rows, notify = [], []
    try:
        conn = get_conn()
        with conn.cursor() as cur:
            for h in hits:
                rec = _tw_record(h["ac"], h["src"])
                ident = h["view"]["hex"] or h["view"]["callsign"] or h["view"]["registration"]
                # after a restart the in-memory state is empty: do not re-alert something already alerted inside the window
                cur.execute("""
                    SELECT 1 FROM flight_tracking_adsb.flight_anomalies
                     WHERE rule_triggered = %s AND (lower(hex) = %s OR upper(callsign) = %s)
                       AND detected_at > NOW() - make_interval(mins => %s) LIMIT 1
                """, (h["code"], rec["hex"], h["view"]["callsign"], target_watch.ABSENCE_MINUTES))
                if cur.fetchone():
                    continue
                if h["kind"] == "watchlist" and h["obj"].get("id") is not None and watchlist_schema:
                    # restart safety: the in-memory state is gone but the stored sighting says it never left the air
                    cur.execute("""
                        SELECT 1 FROM flight_tracking_adsb.watch_sightings
                         WHERE watch_id = %s AND ident = %s AND last_seen > NOW() - make_interval(mins => %s) LIMIT 1
                    """, (h["obj"]["id"], ident, watchlist_schema.SIGHTING_GAP_MINUTES))
                    if cur.fetchone():
                        continue
                label = rec["callsign"] or rec["registration"] or rec["hex"].upper()
                where = (f"{rec['lat']:.3f}, {rec['lon']:.3f}" if isinstance(rec["lat"], (int, float)) and isinstance(rec["lon"], (int, float)) else "position n/a")
                audience = None
                if h["kind"] == "watchlist":
                    atype, sev, name = "watchlist_live_detection", "high", "Watchlist"
                    desc = f"[WATCHLIST] Target {label} ({rec['hex'].upper()}) is now on the air (live ADS-B emission) at {where}."
                    e = h["obj"]
                    audience = {"audience": e.get("visibility") or "shared", "owner": e.get("owner_email") or "", "watch_id": e.get("id")}
                else:
                    rule = h["obj"]
                    audience = rules.audience_params(rule) or None
                    atype, sev, name = rule.get("anomaly_type") or "custom_rule", rule.get("severity_level") or "high", rule.get("name") or h["code"]
                    desc = f"[{h['code']}] {name}: target {label} ({rec['hex'].upper()}) is now on the air (live ADS-B emission) at {where}."
                new_rows.append({
                    "hex": rec["hex"], "callsign": rec["callsign"], "registration": rec["registration"],
                    "aircraft_type": rec["aircraft_type"], "manufacturer": None, "reg_country": rec["reg_country"],
                    "anomaly_type": atype, "severity_level": sev, "description": desc,
                    "detected_lat": rec["lat"], "detected_lon": rec["lon"], "in_india_airspace": False,
                    "heading": rec["heading"], "ground_speed": rec["ground_speed"], "vertical_rate": rec["vertical_rate"],
                    "altitude_ft": rec["alt_geom"] if isinstance(rec["alt_geom"], (int, float)) else None,
                    "rule_triggered": h["code"], "rule_parameters": {"target_watch": True, "rule_code": h["code"], "matched": ident, **(audience or {})},
                    "source_api": h["src"],
                })
                notify.append((atype, desc, rec["hex"], rec, h["code"], h["obj"] if h["kind"] == "watchlist" else None))
            if new_rows:
                psycopg2.extras.execute_values(cur, _INSERT_ANOMALIES_SQL, [_anomaly_tuple(a, now_dt=collected_at) for a in new_rows])
        conn.commit()
    except Exception as e:
        print(f"[{_ts()}] Target watch failed: {e}", flush=True)
        try:
            get_conn().rollback()
        except Exception:
            pass
        return
    for atype, desc, hx, rec, code, wl_entry in notify:
        try:
            if wl_entry is not None and notifications:      # watchlist: owner / admins / everyone depending on who added it
                rcpts = _watch_recipients(wl_entry)
                notifications.dispatch_targeted_alert(f"WATCHLIST: {rec['callsign'] or rec['registration'] or hx.upper()} is on the air", desc, hx, rec, rcpts)
            else:
                rules.send_alert_notifications(atype, desc, hx, rec, rule_code=code)
        except Exception as ex_n:
            print(f"[{_ts()}] Target-watch notification error for {hx}: {ex_n}", flush=True)
    if new_rows:
        print(f"[{_ts()}] Target watch: {len(new_rows)} target(s) on task: {', '.join(a['rule_triggered'] + ':' + (a['callsign'] or a['hex']) for a in new_rows[:6])}", flush=True)


# ══════════════════════════════════════════════════════════════════
# HIJACK WATCH (squawk 7500, civilian, worldwide) - see emergency_watch.py
# ══════════════════════════════════════════════════════════════════
_EMG = {"tracker": None, "loaded": False, "fi_t": 0.0, "fi_rows": [], "fi_busy": False, "enrich_q": [], "enrich_busy": False, "click_t": 0.0}
_EMG_FR24_HEADERS = {"Accept": "application/json", "Origin": "https://www.flightradar24.com", "Referer": "https://www.flightradar24.com/",
                     "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"}
_EMG_ENRICH_EVERY = 300       # s between clickhandler refreshes of one episode
_EMG_CLICK_SPACING = 4.5      # s between clickhandler calls (FR24 answers 429 below ~4 s)
_EMG_POOL = ThreadPoolExecutor(max_workers=2)


def _emg_fetch_fi():
    """adsb.fi /sqk/7500 once a minute: an independent cross-check of FR24's emergency signal (one code per call)."""
    try:
        r = requests.get("https://opendata.adsb.fi/api/v2/sqk/7500", timeout=10, headers={"User-Agent": "fortress-adsb/1.0"})
        rows = []
        if r.status_code == 200:
            for a in (r.json().get("aircraft") or []):
                if not a.get("hex") or a.get("lat") is None:
                    continue
                rows.append(({"hex": str(a["hex"]).upper(), "callsign": (a.get("flight") or "").strip() or None, "registration": a.get("r"),
                              "aircraft_type": a.get("t"), "lat": a.get("lat"), "lon": a.get("lon"), "alt_baro": a.get("alt_baro"),
                              "alt_geom": a.get("alt_geom"), "ground_speed": a.get("gs"), "heading": a.get("track"),
                              "vertical_rate": a.get("baro_rate"), "squawk": a.get("squawk"),
                              "category": "Military" if (a.get("dbFlags") or 0) & 1 else None}, "ADSBFI"))
        _EMG["fi_rows"] = rows
    except Exception as e:
        print(f"[{_ts()}] adsb.fi 7500 cross-check failed: {e}", flush=True)
    finally:
        _EMG["fi_busy"] = False


def _emg_enrich_worker():
    """FR24 clickhandler: metadata + the trail from before the squawk, for episode aircraft only, one call at a time."""
    try:
        while _EMG["enrich_q"]:
            ep_id, hx, fr24_id = _EMG["enrich_q"].pop(0)
            wait = _EMG_CLICK_SPACING - (time.monotonic() - _EMG["click_t"])
            if wait > 0:
                time.sleep(wait)
            _EMG["click_t"] = time.monotonic()
            try:
                r = requests.get("https://data-live.flightradar24.com/clickhandler/", params={"version": "1.5", "flight": fr24_id},
                                 headers=_EMG_FR24_HEADERS, timeout=15)
                if r.status_code != 200:
                    continue
                d = r.json()
            except Exception as e:
                print(f"[{_ts()}] FR24 clickhandler {fr24_id}: {e}", flush=True)
                continue
            obs = emg.trail_to_observations(d.get("trail"), lambda t: datetime.fromtimestamp(int(t), timezone.utc))
            conn = None
            try:
                conn = psycopg2.connect(DB_URL)             # own connection: the shared one belongs to the poll loop
                with conn.cursor() as cur:
                    cur.execute(f"UPDATE {emg.S}.emergency_episodes SET meta = %s WHERE id = %s", (json.dumps(emg.slim_meta(d)), ep_id))
                    if obs:
                        psycopg2.extras.execute_values(cur, f"""INSERT INTO {emg.S}.emergency_observations
                            (episode_id, ts, lat, lon, altitude_ft, speed_kt, heading, vertical_rate, squawk, source, flag) VALUES %s ON CONFLICT DO NOTHING""",
                            [(ep_id, o["ts"], o["lat"], o["lon"], o["altitude_ft"], o["speed_kt"], o["heading"], None, None, o["source"], None) for o in obs])
                conn.commit()
            except Exception as e:
                print(f"[{_ts()}] emergency enrich store failed: {e}", flush=True)
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
    finally:
        _EMG["enrich_busy"] = False


def _emg_load(cur):
    cur.execute(f"""SELECT id, hex, callsign, registration, aircraft_type, fr24_id, confirmed, abnormal, sources FROM {emg.S}.emergency_episodes
                     WHERE ended_at IS NULL AND last_seen > NOW() - make_interval(mins => %s)""", (emg.SILENCE_MINUTES,))
    now = time.monotonic()
    for r in cur.fetchall():
        _EMG["tracker"].load({"hex": r[1], "id": r[0], "callsign": r[2], "registration": r[3], "aircraft_type": r[4], "fr24_id": r[5],
                              "started": now, "last": now, "sightings": emg.CONFIRM_SIGHTINGS if r[6] else 0, "sources": list(r[8] or []),
                              "confirmed": bool(r[6]), "abnormal": bool(r[7]), "last_obs": None, "grounded": 0, "context": set(),
                              "enriched_at": now, "seen_airborne": True})


def _emg_alert_row(ep, ob, kind, text):
    where = f"{ob['lat']:.3f}, {ob['lon']:.3f}" if ob and ob.get("lat") is not None and ob.get("lon") is not None else "position n/a"
    label = ep.get("callsign") or ep.get("registration") or ep["hex"].upper()
    ctx = f" FR24 also shows {', '.join(sorted(ep['context']))}." if ep.get("context") else ""
    if kind == "confirmed":
        desc = (f"[{emg.CODE}] HIJACK SQUAWK 7500: civilian aircraft {label} ({ep['hex'].upper()}) is squawking 7500 at {where}; "
                f"seen by {', '.join(ep['sources'])}. It is being tracked until it lands.{ctx}")
        atype = emg.ANOMALY_TYPE
    else:
        desc = f"[{emg.CODE}] Sudden change on 7500 aircraft {label} ({ep['hex'].upper()}) at {where}: {text}."
        atype = emg.ABNORMAL_TYPE
    ob = ob or {}
    return {"hex": ep["hex"], "callsign": ep.get("callsign"), "registration": ep.get("registration"), "aircraft_type": ep.get("aircraft_type"),
            "manufacturer": None, "reg_country": None, "anomaly_type": atype, "severity_level": "critical", "description": desc,
            "detected_lat": ob.get("lat"), "detected_lon": ob.get("lon"), "in_india_airspace": False,
            "heading": ob.get("heading"), "ground_speed": ob.get("speed_kt"), "vertical_rate": ob.get("vertical_rate"),
            "altitude_ft": ob.get("altitude_ft"), "rule_triggered": emg.CODE,
            "rule_parameters": {"rule_code": emg.CODE, "audience": "shared", "episode_id": ep.get("id"), "sources": list(ep["sources"])},
            "source_api": ",".join(ep["sources"])}


def _run_emergency_watch(raw_pairs, fi_rows=None, collected_at=None, allow_network=True):
    """Never raises. Looks only at 7500 aircraft (and aircraft already in an episode); everything else on the feed is ignored."""
    if not emg or os.environ.get("ADSB_EMERGENCY_WATCH", "true").strip().lower() in ("false", "0", "no"):
        return
    try:
        if _EMG["tracker"] is None:
            _EMG["tracker"] = emg.Tracker()
        tr = _EMG["tracker"]
        now = time.monotonic()
        wall = collected_at if isinstance(collected_at, datetime) else datetime.now(timezone.utc)
        if wall.tzinfo is None:
            wall = wall.replace(tzinfo=timezone.utc)
        offline = os.getenv("ADSB_DIODE_OFFLINE", "false").strip().lower() in ("1", "true", "yes", "on")
        if fi_rows is not None:
            pairs = list(raw_pairs) + list(fi_rows)
        else:
            if allow_network and not offline and now - _EMG["fi_t"] >= 60 and not _EMG["fi_busy"]:
                _EMG["fi_t"], _EMG["fi_busy"] = now, True
                _EMG_POOL.submit(_emg_fetch_fi)
            pairs = list(raw_pairs) + (_EMG["fi_rows"] or [])
            _EMG["fi_rows"] = []
        if not _EMG["loaded"]:
            conn = get_conn()
            with conn.cursor() as cur:
                _emg_load(cur)
            conn.commit()
            _EMG["loaded"] = True
        events = []
        for ac, src in pairs:
            hx = str(ac.get("hex") or "").lower()
            if emg.squawk_of(ac) == "7500" or hx in tr.eps:
                events += tr.observe(ac, src, now, wall)
        events += tr.sweep(now)
        if not events:
            return
        conn = get_conn()
        alerts = []
        with conn.cursor() as cur:
            for e in events:
                ep, t = e["ep"], e["type"]
                if t == "new":
                    cur.execute(f"""INSERT INTO {emg.S}.emergency_episodes (hex, callsign, registration, aircraft_type, fr24_id, sources)
                                     VALUES (%s,%s,%s,%s,%s,%s) RETURNING id""",
                                (ep["hex"], ep.get("callsign"), ep.get("registration"), ep.get("aircraft_type"), ep.get("fr24_id"), list(ep["sources"])))
                    ep["id"] = cur.fetchone()[0]
                elif t == "obs" and ep.get("id"):
                    o = e["obs"]
                    cur.execute(f"""INSERT INTO {emg.S}.emergency_observations (episode_id, ts, lat, lon, altitude_ft, speed_kt, heading, vertical_rate, squawk, source, flag)
                                     VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                                (ep["id"], o["ts"], o["lat"], o["lon"], o["altitude_ft"], o["speed_kt"], o["heading"], o["vertical_rate"], o["squawk"] or None, o["source"], o["flag"]))
                    cur.execute(f"""UPDATE {emg.S}.emergency_episodes SET last_seen = NOW(), sources = %s, callsign = COALESCE(callsign, %s),
                                     registration = COALESCE(registration, %s), fr24_id = COALESCE(fr24_id, %s) WHERE id = %s""",
                                (list(ep["sources"]), ep.get("callsign"), ep.get("registration"), ep.get("fr24_id"), ep["id"]))
                elif t == "confirmed" and ep.get("id"):
                    cur.execute(f"UPDATE {emg.S}.emergency_episodes SET confirmed = TRUE WHERE id = %s", (ep["id"],))
                    alerts.append(_emg_alert_row(ep, e.get("obs"), "confirmed", None))
                elif t == "abnormal" and ep.get("id"):
                    cur.execute(f"UPDATE {emg.S}.emergency_episodes SET abnormal = TRUE WHERE id = %s", (ep["id"],))
                    alerts.append(_emg_alert_row(ep, e.get("obs"), "abnormal", e["text"]))
                elif t == "ended" and ep.get("id"):
                    cur.execute(f"UPDATE {emg.S}.emergency_episodes SET ended_at = NOW(), end_reason = %s WHERE id = %s", (e["reason"], ep["id"]))
            if alerts:
                psycopg2.extras.execute_values(cur, _INSERT_ANOMALIES_SQL, [_anomaly_tuple(a, now_dt=collected_at) for a in alerts])
        conn.commit()
        for a in alerts:
            print(f"[{_ts()}] HIJACK WATCH: {a['description']}", flush=True)
        # FR24 metadata + trail for confirmed episodes: at the start, then every few minutes (online only)
        if allow_network and not offline:
            for ep in tr.eps.values():
                if ep["confirmed"] and ep.get("id") and ep.get("fr24_id") and now - ep["enriched_at"] >= _EMG_ENRICH_EVERY:
                    ep["enriched_at"] = now
                    _EMG["enrich_q"].append((ep["id"], ep["hex"], ep["fr24_id"]))
            if _EMG["enrich_q"] and not _EMG["enrich_busy"]:
                _EMG["enrich_busy"] = True
                _EMG_POOL.submit(_emg_enrich_worker)
    except Exception as e:
        print(f"[{_ts()}] Hijack watch failed: {e}", flush=True)
        try:
            get_conn().rollback()
        except Exception:
            pass


# ══════════════════════════════════════════════════════════════════
# STATISTICS ROLL-UP (flight_day_summary) - see flight_summary.py
# ══════════════════════════════════════════════════════════════════
_FS_POOL = ThreadPoolExecutor(max_workers=1)
_FS = {"t": 0.0, "busy": False, "airports": None}
_FS_EVERY = int(os.environ.get("ADSB_SUMMARY_REFRESH_SECONDS", "600"))


def _refresh_summary_job():
    """Own connection (the shared one belongs to the poll loop). Recomputes today's row of every aircraft seen lately."""
    conn = None
    try:
        conn = psycopg2.connect(DB_URL)
        if _FS["airports"] is None:
            flight_summary.build_airport_countries(conn)
            _FS["airports"] = flight_summary.load_airport_countries(conn)
        n = flight_summary.refresh_recent(conn, _FS["airports"], minutes=max(20, _FS_EVERY // 60 * 2))
        print(f"[{_ts()}] flight summary refreshed: {n} flights", flush=True)
    except Exception as e:
        print(f"[{_ts()}] flight summary refresh failed: {e}", flush=True)
    finally:
        _FS["busy"] = False
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _maybe_refresh_summary():
    if not flight_summary or _FS["busy"] or os.environ.get("ADSB_SUMMARY_REFRESH", "true").strip().lower() in ("false", "0", "no"):
        return
    now = time.monotonic()
    if now - _FS["t"] < _FS_EVERY:
        return
    _FS["t"], _FS["busy"] = now, True
    _FS_POOL.submit(_refresh_summary_job)


# ═══════════════════════════════════════════════════════════════════════════════
# AREA VISITS (country-level sorties for the area search)
# ═══════════════════════════════════════════════════════════════════════════════
_AREA = {"tracker": None, "ready": False}
_SCOPE_DROPPED = {}           # reason -> military sightings left out by the tracking scope since the last report
_SCOPE_REPORT = {"t": 0.0}


def _area_track_start():
    """Load open visits and replay whatever history the table has not seen yet (a short gap after a restart)."""
    if not area_tracker or os.environ.get("ADSB_AREA_TRACKER", "true").strip().lower() in ("false", "0", "no"):
        return
    try:
        conn = get_conn()
        tracker, last = area_tracker.load_tracker(conn)
        if last is not None:
            start = max(last, datetime.now(timezone.utc) - timedelta(days=7))
            fed = area_tracker.replay(conn, tracker, start, datetime.now(timezone.utc))
            print(f"[{_ts()}] Area tracker: replayed {fed} sightings since {start.isoformat()}", flush=True)
        else:
            print(f"[{_ts()}] Area tracker: no stored coverage yet (run backfill_area_visits.py for history); tracking from now", flush=True)
        _AREA["tracker"], _AREA["ready"] = tracker, True
    except Exception as e:
        print(f"[{_ts()}] Area tracker start failed: {e}", flush=True)
        try:
            get_conn().rollback()
        except Exception:
            pass


def _report_scope_drops():
    """Once a minute, say how much the tracking scope kept out of the database."""
    if not _SCOPE_DROPPED or time.time() - _SCOPE_REPORT["t"] < 60:
        return
    _SCOPE_REPORT["t"] = time.time()
    total = sum(_SCOPE_DROPPED.values())
    print(f"[{_ts()}] Tracking scope: {total} sighting(s) not ingested ({', '.join(f'{k}: {v}' for k, v in sorted(_SCOPE_DROPPED.items()))})", flush=True)
    _SCOPE_DROPPED.clear()


def _area_track(records):
    """Feed this poll's aircraft to the area tracker and store what changed. Never raises."""
    t = _AREA["tracker"]
    if not t or not records:
        return
    try:
        now = datetime.now(timezone.utc)
        for r in records:
            lat, lon = r.get("lat"), r.get("lon")
            if lat is None or lon is None:
                continue
            t.feed(r.get("hex"), now, lat, lon, r.get("alt_baro"), r.get("alt_geom"), r.get("ground_speed", r.get("gs")), r)
        t.sweep(now)
        conn = get_conn()
        with conn.cursor() as cur:
            area_tracker.flush(cur, t.take_dirty())
            area_tracker.save_state(cur, t)
        conn.commit()
    except Exception as e:
        print(f"[{_ts()}] Area tracker failed: {e}", flush=True)
        try:
            get_conn().rollback()
        except Exception:
            pass


# ═══════════════════════════════════════════════════════════════════════════════
# ZONE ALERTS (user rules over ADIZ / EEZ polygons)
# ═══════════════════════════════════════════════════════════════════════════════
_ZONE = {"rules": [], "t": -1e9, "state": {}, "dirty": set(), "saved": 0.0, "cap": None, "loaded": set(), "areas": None}
ZONE_RULES_REFRESH_SEC = 60
ZONE_STATE_SAVE_SEC = 60


def _zone_rules_refresh():
    if time.monotonic() - _ZONE["t"] < ZONE_RULES_REFRESH_SEC:
        return
    _ZONE["t"] = time.monotonic()
    try:
        conn = get_conn()
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            # an area's alerts are the owner's "my version" of GEO-001: muted for someone who chose to be alerted by the original only
            cur.execute("""SELECT r.* FROM flight_tracking_adsb.user_zone_alert_rules r
                            WHERE r.enabled AND NOT (r.area_id IS NOT NULL AND EXISTS (
                                  SELECT 1 FROM flight_tracking_adsb.user_rule_overrides o
                                   WHERE o.rule_code = 'GEO-001' AND o.mode = 'original' AND LOWER(o.owner_email) = LOWER(r.owner_email)))""")
            rules_ = [dict(r) for r in cur.fetchall()]
            ids = {r["id"] for r in rules_}
            area_ids = sorted({int(z.split(":", 1)[1]) for r in rules_ for z in (r["zone_ids"] or []) if str(z).startswith("area:")})
            _ZONE["areas"] = None
            if area_ids and user_areas:                # user-drawn / imported areas the rules point at
                cur.execute("SELECT id, owner_email, name, shape, geometry, center_lat, center_lon, radius_km, bbox FROM flight_tracking_adsb.user_areas WHERE id = ANY(%s)", (area_ids,))
                _ZONE["areas"] = user_areas.AreaSet([dict(r) for r in cur.fetchall()])
            new = ids - _ZONE["loaded"]
            if new:                                   # state survives an ingestor restart
                cur.execute("SELECT rule_id, hex, state FROM flight_tracking_adsb.zone_alert_state WHERE rule_id = ANY(%s)", (list(new),))
                for row in cur.fetchall():
                    _ZONE["state"][(row["rule_id"], row["hex"])] = row["state"]
                _ZONE["loaded"] |= new
        conn.commit()
        _ZONE["rules"] = rules_
        for k in [k for k in _ZONE["state"] if k[0] not in ids]:
            _ZONE["state"].pop(k, None)
        # A geofence with effective dates/times forgets who was inside while it is off, so that anyone already inside when it
        # switches on is reported as having entered (instead of being taken for "was already in").
        if zone_alerts:
            off = zone_alerts.split_by_schedule(rules_)[1]
            if off:
                for k in [k for k in _ZONE["state"] if k[0] in off]:
                    _ZONE["state"].pop(k, None)
                with conn.cursor() as c2:
                    c2.execute("DELETE FROM flight_tracking_adsb.zone_alert_state WHERE rule_id = ANY(%s)", (off,))
                conn.commit()
    except Exception as e:
        print(f"[{_ts()}] Zone rules refresh failed: {e}", flush=True)
        try:
            get_conn().rollback()
        except Exception:
            pass


def _zone_save_state(force=False):
    if not _ZONE["dirty"] or (not force and time.monotonic() - _ZONE["saved"] < ZONE_STATE_SAVE_SEC):
        return
    _ZONE["saved"] = time.monotonic()
    dirty, _ZONE["dirty"] = _ZONE["dirty"], set()
    try:
        conn = get_conn()
        with conn.cursor() as cur:
            psycopg2.extras.execute_values(cur, """
                INSERT INTO flight_tracking_adsb.zone_alert_state (rule_id, hex, state) VALUES %s
                ON CONFLICT (rule_id, hex) DO UPDATE SET state = EXCLUDED.state, updated_at = NOW()
            """, [(k[0], k[1], json.dumps(_ZONE["state"][k])) for k in dirty if k in _ZONE["state"]])
            cur.execute("DELETE FROM flight_tracking_adsb.zone_alert_state WHERE updated_at < NOW() - INTERVAL '3 days'")
        conn.commit()
    except Exception as e:
        print(f"[{_ts()}] Zone state save failed: {e}", flush=True)
        _ZONE["dirty"] |= dirty
        try:
            get_conn().rollback()
        except Exception:
            pass


def _run_zone_alerts(records):
    """Evaluate every enabled user zone rule over this poll's records. Never raises."""
    if not zone_alerts or not zones_data or not records:
        return
    try:
        _zone_rules_refresh()
        now = datetime.now(timezone.utc)
        rules_ = zone_alerts.split_by_schedule(_ZONE["rules"], now)[0]
        if not rules_:
            return
        idx = zones_data.get_index()
        if _ZONE["cap"] is None:
            _ZONE["cap"] = zone_alerts.HourlyCap()
        zone_ids = set()
        for r in rules_:
            zone_ids |= set(r["zone_ids"] or [])
        areas = _ZONE.get("areas")
        area_zone_ids = {z for z in zone_ids if str(z).startswith("area:")} if areas else set()
        static_ids = zone_ids - {z for z in zone_ids if str(z).startswith("area:")}
        want_approach = any("approach" in (r.get("events") or []) for r in rules_) and bool(area_zone_ids)
        new_rows, notify = [], []
        for rec in records:
            lat, lon = rec.get("lat"), rec.get("lon")
            hx = (rec.get("hex") or "").strip().lower()
            if not hx or not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
                continue
            inside_all = set(idx.containing(lat, lon, static_ids))
            near_all = set()
            if area_zone_ids:
                inside_all |= set(areas.containing(lat, lon, area_zone_ids))
                if want_approach:
                    near_all = set(areas.approaching(lat, lon, rec.get("heading"), rec.get("vertical_rate"), area_zone_ids))
            for rule in rules_:
                key = (rule["id"], hx)
                prev = _ZONE["state"].get(key)
                if not prev and not inside_all and not near_all:
                    continue                                       # never seen near any zone: nothing to track
                mine = [z for z in rule["zone_ids"] if z in inside_all]
                near_mine = [z for z in rule["zone_ids"] if z in near_all] if "approach" in (rule.get("events") or []) else []
                if not prev and not mine and not near_mine:
                    continue
                zone_iso = (idx.zone_meta(mine[0]) or {}).get("iso") if mine and not str(mine[0]).startswith("area:") else None
                if not zone_alerts.applies(rule, rec, zone_iso):
                    if prev:                                       # filtered out (e.g. altitude): treat as not inside
                        mine, near_mine = [], []
                    else:
                        continue
                events, st = zone_alerts.step(rule, rec, prev, mine, now, near_mine)
                _ZONE["state"][key] = st
                _ZONE["dirty"].add(key)
                for ev in events:
                    if not _ZONE["cap"].allow(rule["id"], rule.get("max_per_hour"), now):
                        continue
                    zmeta = idx.zone_meta(ev["zone_id"]) or (areas.meta(ev["zone_id"]) if areas else None) or {}
                    zname = zmeta.get("name") or ev["zone_id"]
                    desc = zone_alerts.describe(rule, ev["event"], zname, rec, rule.get("dwell_minutes"))
                    new_rows.append({
                        "hex": hx, "callsign": rec.get("callsign"), "registration": rec.get("registration"),
                        "aircraft_type": rec.get("aircraft_type"), "manufacturer": None, "reg_country": rec.get("reg_country"),
                        "anomaly_type": "zone_alert", "severity_level": rule.get("severity") or "high", "description": desc,
                        "detected_lat": lat, "detected_lon": lon, "in_india_airspace": False,
                        "heading": rec.get("heading"), "ground_speed": rec.get("ground_speed", rec.get("gs")),
                        "vertical_rate": rec.get("vertical_rate"),
                        "altitude_ft": rec.get("alt_geom") if isinstance(rec.get("alt_geom"), (int, float)) else None,
                        "rule_triggered": f"ZONE-{rule['id']}",
                        "rule_parameters": {"audience": "private", "owner": rule["owner_email"], "zone_rule_id": rule["id"],
                                            "zone_id": ev["zone_id"], "zone_name": zname, "event": ev["event"]},
                        "source_api": rec.get("source") or "zone_alerts",
                    })
                    if rule.get("notify_email"):
                        notify.append((rule, desc, hx, rec))
        if new_rows:
            conn = get_conn()
            with conn.cursor() as cur:
                psycopg2.extras.execute_values(cur, _INSERT_ANOMALIES_SQL, [_anomaly_tuple(a) for a in new_rows])
            conn.commit()
            print(f"[{_ts()}] Zone alerts: {len(new_rows)} new", flush=True)
        _zone_save_state()
        for rule, desc, hx, rec in notify:
            try:
                if notifications:
                    _platform_emails()
                    rcpts = {rule["owner_email"].strip().lower()} if "@" in (rule["owner_email"] or "") else set()
                    if rcpts:
                        notifications.dispatch_targeted_alert(f"ZONE ALERT: {rule['name']}", desc, hx, rec, sorted(rcpts))
            except Exception as ex_n:
                print(f"[{_ts()}] Zone alert notification error for {hx}: {ex_n}", flush=True)
    except Exception as e:
        print(f"[{_ts()}] Zone alerts failed: {e}", flush=True)
        try:
            get_conn().rollback()
        except Exception:
            pass


# ═══════════════════════════════════════════════════════════════════════════════
# LIVE PATH RULES: RULE-006/007/009/013 + tuned 010/011/012/021
# ═══════════════════════════════════════════════════════════════════════════════
# These rules look at a track (altitude jumps, baro-vs-GNSS, GNSS loss, livery mismatch, PoL deviations).
# rules.detect_path_anomalies computes them, but only the track view in the API called it, so they never
# produced an alert. Every PATH_RULES_EVERY_SEC the ingestor now runs it over the last 90 minutes of each
# TRUSTED-military / VIP / watchlist aircraft seen recently and persists new findings. None of these
# rules reads nationality, and the aircraft set itself is chosen with the same trust gate as MIL-001/002/003.
PATH_RULES_EVERY_SEC = 600
PATH_RULES_WINDOW_MIN = 90
PATH_RULES_MAX_AIRCRAFT = 200
# RULE-010/011/012/021 come from live_path_rules.py (tuned, persistence-based; thresholds chosen from a sweep over
# real history - see that module). The stock single-point versions stay in the per-flight track view only.
# RULE-009 (low-level circling) runs for fixed-wing aircraft only: helicopters orbit/hover routinely.
_PATH_RULE_CODES = {
    "operator_mismatch": "RULE-006", "altimeter_spoofing": "RULE-007", "gnss_loss": "RULE-013",
    "circling_pattern": "RULE-009",
}
_PATH_CANDIDATES = {}      # HEX -> last time it was seen as a candidate (monotonic seconds)
_path_rules_last_run = 0.0


def _note_path_rule_candidates(records):
    now = time.monotonic()
    for r in records:
        h = (r.get("hex") or "").strip().upper()
        if not h:
            continue
        if (trusted_military(r) and valid_icao_hex(h)) or h.lower() in VIP_HEX_SET or h in _WATCHLIST_CACHE["hex_set"]:
            _PATH_CANDIDATES[h] = now


def run_live_path_rules(collected_at=None):
    """Persist new telemetry / PoL findings for the recent candidate aircraft. Never raises.

    collected_at: the batch's poll time (diode consumer); None = now (legacy single-process loop)."""
    global _path_rules_last_run
    if not rules or time.monotonic() - _path_rules_last_run < PATH_RULES_EVERY_SEC:
        return
    _path_rules_last_run = time.monotonic()
    cutoff = time.monotonic() - 3600
    for h in [h for h, t in _PATH_CANDIDATES.items() if t < cutoff]:
        _PATH_CANDIDATES.pop(h, None)
    hexes = sorted(_PATH_CANDIDATES, key=_PATH_CANDIDATES.get, reverse=True)[:PATH_RULES_MAX_AIRCRAFT]
    if not hexes:
        return
    saved_notifications = getattr(rules, "notifications", None)
    new_rows, t0 = [], time.time()
    try:
        rules.notifications = None   # detect_path_anomalies can dispatch e-mail itself; not wanted here
        conn = get_conn()
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            since = datetime.now(timezone.utc) - timedelta(minutes=PATH_RULES_WINDOW_MIN)
            fresh_after = datetime.now(timezone.utc) - timedelta(minutes=PATH_RULES_EVERY_SEC / 60 + 2)
            for h in hexes:
                cur.execute("""
                    SELECT hex, timestamp, lat, lon, vertical_rate, squawk, alt_baro, alt_geom, ground_speed, heading,
                           in_inner_zone, painted_as, operating_as, callsign, registration, reg_country,
                           aircraft_category, aircraft_subcategory, current_airspace
                      FROM flight_tracking_adsb.tactical_flight_history
                     WHERE hex = %s AND timestamp >= %s ORDER BY timestamp ASC
                """, (h, since))
                rows = [dict(x) for x in cur.fetchall()]
                if len(rows) < 3:
                    continue
                cur.execute("SELECT * FROM flight_tracking_adsb.pol_aircraft_profiles WHERE hex = %s", (h,))
                prof = cur.fetchone()
                found = rules.detect_path_anomalies(rows, pol_profile=dict(prof) if prof else None)
                last = rows[-1]
                # Tuned, persistence-based versions of RULE-010/011/012/021 (the stock single-point versions flood).
                if live_path_rules and not rules.should_exclude_flight_from_rules(last):
                    for f in live_path_rules.evaluate_all(rows, dict(prof) if prof else None):
                        found.append({"anomaly_type": f["anomaly_type"], "detected_at": f["at"].isoformat(),
                                      "description": f["description"], "_rule_code": f["rule_code"]})
                for a in found:
                    code = a.get("_rule_code") or _PATH_RULE_CODES.get(a.get("anomaly_type"))
                    if not code or not _rule_on(a["anomaly_type"], code):
                        continue
                    if a["anomaly_type"] == "circling_pattern" and "heli" in str(last.get("aircraft_subcategory") or "").lower():
                        continue
                    try:
                        when = datetime.fromisoformat(str(a.get("detected_at")))
                        if when.tzinfo is None:
                            when = when.replace(tzinfo=timezone.utc)
                    except Exception:
                        continue
                    if when < fresh_after:           # only what happened since the previous run
                        continue
                    new_rows.append({
                        "hex": h, "callsign": last.get("callsign"), "registration": last.get("registration"),
                        "aircraft_type": last.get("aircraft_subcategory"), "manufacturer": None,
                        "reg_country": last.get("reg_country"), "anomaly_type": a["anomaly_type"],
                        "severity_level": _severity_for(a["anomaly_type"], code, default=a.get("severity_level", "medium")),
                        "description": a.get("description") or a.get("desc"),
                        "detected_lat": last.get("lat"), "detected_lon": last.get("lon"),
                        "in_india_airspace": bool(last.get("in_inner_zone")), "heading": last.get("heading"),
                        "ground_speed": last.get("ground_speed"), "vertical_rate": last.get("vertical_rate"),
                        "altitude_ft": last.get("alt_geom"), "rule_triggered": code,
                        "rule_parameters": {"live_path_rule": True}, "source_api": "live_path_rules", "_rec": last,
                    })
            new_rows = _drop_recent_duplicates(cur, new_rows)
            if new_rows:
                psycopg2.extras.execute_values(cur, _INSERT_ANOMALIES_SQL, [_anomaly_tuple(a, now_dt=collected_at) for a in new_rows])
        conn.commit()
    except Exception as e:
        print(f"[{_ts()}] Live path rules failed: {e}", flush=True)
        try:
            get_conn().rollback()
        except Exception:
            pass
        new_rows = []
    finally:
        rules.notifications = saved_notifications
    for a in new_rows:                       # notify only where the rule is configured to e-mail (RULE-006)
        try:
            rules.send_alert_notifications(a["anomaly_type"], a["description"], a["hex"], a["_rec"], rule_code=a["rule_triggered"])
        except Exception as ex_n:
            print(f"[{_ts()}] path-rule notification error: {ex_n}", flush=True)
    if new_rows:
        print(f"[{_ts()}] Live path rules: {len(hexes)} aircraft checked, {len(new_rows)} new alerts ({time.time() - t0:.1f}s)", flush=True)


def cleanup_stale_live_data():
    """Delete tactical_flights data older than 120 minutes and close stale border events."""
    cutoff_ts = datetime.now(timezone.utc) - timedelta(minutes=TACTICAL_TTL_MINUTES)
    try:
        conn = get_conn()
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM flight_tracking_adsb.tactical_flights WHERE updated_at < %s",
                (cutoff_ts,)
            )
            deleted = cur.rowcount
            
            # Auto-close open border events for flights that are no longer active
            cur.execute("""
                UPDATE flight_tracking_adsb.border_zone_events 
                SET exited_at = %s, status = 'RESOLVED', resolution_notes = 'Flight went stale / lost signal.'
                WHERE status IN ('OPEN', 'INVESTIGATING')
                  AND hex NOT IN (SELECT hex FROM flight_tracking_adsb.tactical_flights)
            """, (datetime.now(timezone.utc),))
            closed_events = cur.rowcount

            # MIL sortie state for aircraft not seen for a week
            cur.execute("DELETE FROM flight_tracking_adsb.mil_track_state WHERE updated_at < NOW() - INTERVAL '7 days'")
            
        conn.commit()
        if deleted > 0:
            print(f"[{_ts()}] Cleaned up {deleted} stale live records (>120 min old)", flush=True)
        if closed_events > 0:
            print(f"[{_ts()}] Auto-closed {closed_events} stale border zone events.", flush=True)
    except Exception as e:
        print(f"[{_ts()}] Cleanup error: {e}", flush=True)
        try:
            get_conn().rollback()
        except Exception:
            pass


def cleanup_3month_retention_data():
    """Purge historical trajectory data older than 90 days (3 months retention policy) in safe 10k chunks."""
    cutoff_ts = datetime.now(timezone.utc) - timedelta(days=90)
    try:
        conn = get_conn()
        total_purged = 0
        with conn.cursor() as cur:
            # Delete history in fast 10,000 row chunks to avoid statement timeouts
            while True:
                cur.execute(
                    """
                    DELETE FROM flight_tracking_adsb.tactical_flight_history
                    WHERE id IN (
                        SELECT id FROM flight_tracking_adsb.tactical_flight_history
                        WHERE timestamp < %s
                        LIMIT 10000
                    )
                    """,
                    (cutoff_ts,)
                )
                deleted = cur.rowcount
                conn.commit()
                total_purged += deleted
                if deleted < 10000:
                    break

            # Purge old anomalies and predictions
            cur.execute("DELETE FROM flight_tracking_adsb.flight_anomalies WHERE detected_at < %s", (cutoff_ts,))
            purged_anom = cur.rowcount
            cur.execute("DELETE FROM flight_tracking_adsb.tactical_flight_predictions WHERE created_at < %s", (cutoff_ts,))
            purged_pred = cur.rowcount
            conn.commit()

        if total_purged > 0 or purged_anom > 0 or purged_pred > 0:
            print(f"[{_ts()}] 3-Month Retention Cleanup: Purged {total_purged} history rows, {purged_anom} anomalies, {purged_pred} predictions older than 90 days.", flush=True)
    except Exception as e:
        print(f"[{_ts()}] 3-Month Retention Cleanup error: {e}", flush=True)
        try:
            get_conn().rollback()
        except Exception:
            pass


# ═══════════════════════════════════════════════════════════════════════════════
# MAIN POLLING LOOP
# ═══════════════════════════════════════════════════════════════════════════════

def process_raw_batch(raw_ac, india_feat, *, collected_at=None, fi_rows=None, allow_emg_network=True):
    """Run all watch checks, filtering, enrichment, anomaly detection, and prediction on raw pairs."""
    if not raw_ac:
        return [], [], []

    # Custom identity rules + watchlist are checked on the RAW feed, before any filter drops airliners, private
    # aircraft or Indian aircraft (see target_watch.py)
    _run_target_watch(raw_ac, collected_at=collected_at)
    _maybe_refresh_summary()
    _run_emergency_watch(
        raw_ac,
        fi_rows=fi_rows,
        collected_at=collected_at,
        allow_network=allow_emg_network,
    )       # 7500 on the raw feed, before the airliner filter drops civil aircraft

    # Step 2: Build records in parallel
    records = []
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = {pool.submit(build_record, ac, src, india_feat, collected_at): (ac, src) for ac, src in raw_ac}
        for fut in as_completed(futures):
            try:
                rec = fut.result()
                if rec:
                    # Filter out commercial flights from all sources (ADSB, OpenSky, FR24)
                    # ONLY filter if it is obvious from data source that it is commercial civilian passenger
                    # Otherwise retain as 'Unknown' rather than predicting and dropping
                    if rec.get("aircraft_subcategory") == "Commercial Airliner":
                        c_call = _safe_str(rec.get("callsign")).upper()
                        c_type = _safe_str(rec.get("icao_type_code") or rec.get("aircraft_type")).upper()
                        is_obvious_commercial = (
                            c_type in COMMERCIAL_TYPES or
                            (len(c_call) >= 3 and c_call[:3] in AIRLINE_CALLSIGN_PREFIXES)
                        )
                        if is_obvious_commercial:
                            continue
                        else:
                            rec["aircraft_category"] = "Unknown"
                            rec["aircraft_subcategory"] = "Unknown"
                    # Customer scope: no aircraft at all in Europe (except Turkey), North America or South America, except military aircraft of
                    # Pakistan, China, Myanmar, Bangladesh, Nepal, Sri Lanka, Afghanistan, Turkey or Iran. Not stored, so no DB load either.
                    if tracking_scope and tracking_scope.enabled():
                        keep, why = tracking_scope.decide(rec)
                        if not keep:
                            _SCOPE_DROPPED[why] = _SCOPE_DROPPED.get(why, 0) + 1
                            continue
                    records.append(rec)
            except Exception as e:
                print(f"[{_ts()}] Build error: {e}", flush=True)

    _flush_registry_category_fixes()

    # Step 3: Cross-source deduplication per poll cycle (merge FR24, ADSB, OpenSky)
    unique_records = []
    seen_hex = set()
    for rec in records:
        hex_code = (rec.get("hex") or "").strip().upper()
        if hex_code and hex_code not in seen_hex:
            seen_hex.add(hex_code)
            unique_records.append(rec)

    # Step 4: Anomaly detection + state update
    anomalies = []
    for rec in unique_records:
        prev = aircraft_state.get(rec.get("hex"))
        anoms = detect_anomalies(rec, prev)
        anomalies.extend(anoms)
        update_aircraft_state(rec)

    # Step 5: Trajectory prediction
    predictions = []
    if predictor and getattr(predictor, "available", False):
        for rec in unique_records:
            alt = rec.get("alt_baro")
            gs = rec.get("gs")
            is_grounded = (
                alt == "ground" or 
                alt == "GND" or 
                (isinstance(alt, str) and "gnd" in alt.lower()) or 
                rec.get("onground") is True or 
                rec.get("ground") is True or
                (gs is not None and gs <= 1.0)
            )
            if is_grounded:
                # Remove predictor internal history
                predictor.raw_history.pop(rec.get("hex"), None)
                continue

            try:
                preds = predictor.update_and_predict(rec)
                predictions.extend(preds)
            except Exception as e:
                print(f"[{_ts()}] Prediction error ({rec.get('hex')}): {e}", flush=True)

    return unique_records, predictions, anomalies


def poll(india_feat, poll_count: int = 0):
    """Single poll cycle: fetch all sources, then run process_raw_batch()."""
    raw_ac = fetch_all_sources(poll_count=poll_count)
    return process_raw_batch(raw_ac, india_feat)


# ═══════════════════════════════════════════════════════════════════════════════
# PROXIMITY-BASED ROUTE ENRICHMENT (AIRPORT/COUNTRY TRACKING)
# ═══════════════════════════════════════════════════════════════════════════════

_origin_airports_cache = {}      # hex -> (orig_icao, orig_name, orig_country, ts, lat, lon)
_last_destination_lookup = {}    # hex -> (lat, lon, dest_icao, dest_name, dest_country)

# Track whether a flight's origin/destination was already resolved from hexdb (authoritative)
_hexdb_route_resolved = set()   # set of hex codes that have a confirmed hexdb callsign-based route

def enrich_records_proximity(records):
    """Enrich aircraft records with proximity-based origin and destination airports from master tables."""
    if not records:
        return

    # Initialize is_country_predicted to True by default unless explicitly verified
    for r in records:
        if "is_country_predicted" not in r:
            r["is_country_predicted"] = True

    # Filter to regional flights (India + neighbor boundary) to avoid running 20,000 DB queries per poll cycle
    regional_records = [r for r in records if r.get("region_category") in ("india", "neighbor")]
    if not regional_records:
        return

    try:
        conn = get_conn()
        with conn.cursor() as cur:
            for r in regional_records:
                hex_code = r.get("hex")
                if not hex_code:
                    continue
                hex_code = hex_code.upper()

                curr_lat = r.get("lat")
                curr_lon = r.get("lon")
                if curr_lat is None or curr_lon is None:
                    continue

                # If hexdb already resolved a real route (origin + destination from callsign lookup),
                # we do NOT run proximity enrichment for origin. The callsign-based data is authoritative.
                has_hexdb_origin = (
                    r.get("origin_airport_icao") and
                    r.get("origin_airport_icao") not in ("----", "", "UNKNOWN", None)
                )
                has_hexdb_dest = (
                    r.get("destination_airport_icao") and
                    r.get("destination_airport_icao") not in ("----", "", "UNKNOWN", "EN ROUTE", None)
                )

                # Check whether cached origin is still valid
                cached_origin = _origin_airports_cache.get(hex_code)
                is_cache_valid = False
                if cached_origin:
                    cached_ts = cached_origin[3] if len(cached_origin) > 3 else 0
                    cached_lat = cached_origin[4] if len(cached_origin) > 4 else None
                    cached_lon = cached_origin[5] if len(cached_origin) > 5 else None
                    now_ts = time.time()
                    
                    # 1. Expire after 4 hours (14,400s) without activity (new flight session / sortie)
                    if now_ts - cached_ts <= 14400:
                        is_cache_valid = True
                        
                    # 2. Invalidate cache if aircraft has jumped cross-continental distances (> 5,000 km) without intermediate track
                    if is_cache_valid and cached_lat is not None and cached_lon is not None:
                        approx_dist_km = ((curr_lat - cached_lat)**2 + (curr_lon - cached_lon)**2)**0.5 * 111.0
                        if approx_dist_km > 5000.0:
                            is_cache_valid = False
                            
                    if not is_cache_valid:
                        _origin_airports_cache.pop(hex_code, None)

                # 1. ORIGIN LOOKUP
                # If we already know the origin (from hexdb or from cache), skip the lookup
                if has_hexdb_origin:
                    # Trust hexdb origin; also cache it so we don't overwrite later
                    orig_icao = r["origin_airport_icao"]
                    orig_name = r.get("origin_airport_name", "")
                    orig_country = r.get("origin_country_code", "")
                    _origin_airports_cache[hex_code] = (orig_icao, orig_name, orig_country, time.time(), curr_lat, curr_lon)
                elif is_cache_valid and hex_code in _origin_airports_cache:
                    cached_origin = _origin_airports_cache[hex_code]
                    orig_icao, orig_name, orig_country = cached_origin[0], cached_origin[1], cached_origin[2]
                    # Refresh timestamp & position in cache
                    _origin_airports_cache[hex_code] = (orig_icao, orig_name, orig_country, time.time(), curr_lat, curr_lon)
                    # Apply cached origin to record
                    r["origin_airport_icao"] = orig_icao
                    r["origin_airport_name"] = orig_name
                    r["origin_country_code"] = orig_country
                else:
                    # Look up the oldest coordinate in tactical_flight_history for this flight segment
                    # Use a rolling 4-hour window (240 minutes) for true current sortie origin
                    cur.execute("""
                        SELECT lat, lon FROM flight_tracking_adsb.tactical_flight_history
                        WHERE hex = %s AND timestamp > NOW() - INTERVAL '240 minutes'
                        ORDER BY timestamp ASC
                        LIMIT 1
                    """, (hex_code,))
                    row = cur.fetchone()
                    
                    start_lat, start_lon = (row[0], row[1]) if row else (curr_lat, curr_lon)

                    # Find the nearest airport to the starting coordinates (within ~20 km, 0.2 deg)
                    # Exclude US/North American airports if operating in Eastern Hemisphere (Asia/Africa/Europe)
                    cur.execute("""
                        SELECT a.ident, a.name, c.name
                        FROM flight_tracking_adsb.master_airport_locations a
                        LEFT JOIN flight_tracking_adsb.master_countries c ON a.iso_country = c.code
                        WHERE a.latitude_deg BETWEEN %s - 0.2 AND %s + 0.2
                          AND a.longitude_deg BETWEEN %s - 0.2 AND %s + 0.2
                          AND (a.iso_country NOT IN ('US', 'CA', 'MX') OR %s < -30.0)
                        ORDER BY (a.latitude_deg - %s)^2 + (a.longitude_deg - %s)^2 ASC
                        LIMIT 1
                    """, (start_lat, start_lat, start_lon, start_lon, start_lon, start_lat, start_lon))
                    origin_res = cur.fetchone()

                    if origin_res:
                        orig_icao, orig_name, orig_country = origin_res
                    else:
                        # Cruising fallback: look up within 10 degrees (country-level region)
                        cur.execute("""
                            SELECT a.ident, a.name, c.name
                            FROM flight_tracking_adsb.master_airport_locations a
                            LEFT JOIN flight_tracking_adsb.master_countries c ON a.iso_country = c.code
                            WHERE a.latitude_deg BETWEEN %s - 10.0 AND %s + 10.0
                              AND a.longitude_deg BETWEEN %s - 10.0 AND %s + 10.0
                              AND (a.iso_country NOT IN ('US', 'CA', 'MX') OR %s < -30.0)
                            ORDER BY (a.latitude_deg - %s)^2 + (a.longitude_deg - %s)^2 ASC
                            LIMIT 1
                        """, (start_lat, start_lat, start_lon, start_lon, start_lon, start_lat, start_lon))
                        wide_res = cur.fetchone()
                        if wide_res:
                            orig_icao = "----"
                            orig_name = f"Departed from {wide_res[2]}"
                            orig_country = wide_res[2]
                        else:
                            orig_icao, orig_name, orig_country = "----", "Unknown Airport", "Unknown Country"

                    _origin_airports_cache[hex_code] = (orig_icao, orig_name, orig_country, time.time(), curr_lat, curr_lon)

                # 2. DESTINATION / CURRENT LOOKUP
                # If hexdb already resolved a real destination from the callsign route, trust it
                # and only override if the aircraft is actively landing at a different airport.
                alt = r.get("alt_geom") or r.get("alt_baro")
                try:
                    alt_val = int(alt) if alt is not None and str(alt).strip().lower() != 'ground' else 0
                except:
                    alt_val = 0
                spd_val = float(r.get("ground_speed") or 0)
                is_landing = (alt_val < 5000 and spd_val < 120)

                if has_hexdb_dest and not is_landing:
                    # Keep the hexdb-resolved destination; only show the right-side as the destination airport
                    # Update the cruising status label but keep the airport ICAO/Name frozen
                    dest_icao = r["destination_airport_icao"]
                    dest_name = r.get("destination_airport_name", "")
                    dest_country = r.get("destination_country_code", "")
                    _last_destination_lookup[hex_code] = (curr_lat, curr_lon, dest_icao, dest_name, dest_country)
                else:
                    need_dest_lookup = True
                    if hex_code in _last_destination_lookup:
                        prev_lat, prev_lon, prev_icao, prev_name, prev_country = _last_destination_lookup[hex_code]
                        # If aircraft moved less than ~5 km (0.05 deg) and not landing, reuse the cached lookup
                        if not is_landing and abs(curr_lat - prev_lat) < 0.05 and abs(curr_lon - prev_lon) < 0.05:
                            dest_icao, dest_name, dest_country = prev_icao, prev_name, prev_country
                            need_dest_lookup = False

                    if need_dest_lookup:
                        # Find closest airport to current coordinate (within ~20 km)
                        cur.execute("""
                            SELECT a.ident, a.name, c.name
                            FROM flight_tracking_adsb.master_airport_locations a
                            LEFT JOIN flight_tracking_adsb.master_countries c ON a.iso_country = c.code
                            WHERE a.latitude_deg BETWEEN %s - 0.2 AND %s + 0.2
                              AND a.longitude_deg BETWEEN %s - 0.2 AND %s + 0.2
                              AND (a.iso_country NOT IN ('US', 'CA', 'MX') OR %s < -30.0)
                            ORDER BY (a.latitude_deg - %s)^2 + (a.longitude_deg - %s)^2 ASC
                            LIMIT 1
                        """, (curr_lat, curr_lat, curr_lon, curr_lon, curr_lon, curr_lat, curr_lon))
                        curr_res = cur.fetchone()

                        if curr_res:
                            curr_icao, curr_name, curr_country = curr_res

                            # Safeguard: if resolved destination is same as origin and aircraft is in the air, treat as EN ROUTE
                            if curr_icao == orig_icao and alt_val > 2000:
                                is_landing = False

                            if is_landing:
                                # Landed/Landing: set real destination
                                dest_icao, dest_name, dest_country = curr_icao, curr_name, curr_country
                                # Also clear origin cache so next takeoff starts fresh
                                _origin_airports_cache.pop(hex_code, None)
                            else:
                                # Cruising: show the country-level status on the right, but keep dest as EN ROUTE
                                dest_icao = "EN ROUTE"
                                dest_name = f"Flying over {curr_country}"
                                dest_country = curr_country
                        else:
                            # Wide fallback: look up within 10 degrees
                            cur.execute("""
                                SELECT a.ident, a.name, c.name
                                FROM flight_tracking_adsb.master_airport_locations a
                                LEFT JOIN flight_tracking_adsb.master_countries c ON a.iso_country = c.code
                                WHERE a.latitude_deg BETWEEN %s - 10.0 AND %s + 10.0
                                  AND a.longitude_deg BETWEEN %s - 10.0 AND %s + 10.0
                                  AND (a.iso_country NOT IN ('US', 'CA', 'MX') OR %s < -30.0)
                                ORDER BY (a.latitude_deg - %s)^2 + (a.longitude_deg - %s)^2 ASC
                                LIMIT 1
                            """, (curr_lat, curr_lat, curr_lon, curr_lon, curr_lon, curr_lat, curr_lon))
                            wide_res = cur.fetchone()
                            if wide_res:
                                dest_icao = "EN ROUTE"
                                dest_name = f"Flying over {wide_res[2]}"
                                dest_country = wide_res[2]
                            else:
                                dest_icao, dest_name, dest_country = "----", "Unknown Airport", "Unknown Country"

                        _last_destination_lookup[hex_code] = (curr_lat, curr_lon, dest_icao, dest_name, dest_country)

                # 3. Update the record in-memory so both write_flights and write_history receive it
                r["origin_airport_icao"] = orig_icao
                r["origin_airport_name"] = orig_name
                r["origin_country_code"] = orig_country
                
                r["destination_airport_icao"] = dest_icao
                r["destination_airport_name"] = dest_name
                r["destination_country_code"] = dest_country
                
                # Update reg_country if missing or default
                if not r.get("reg_country") or r.get("reg_country") in ("—", "----", ""):
                    r["reg_country"] = orig_country
                    r["is_country_predicted"] = True
                    
        conn.close()
    except Exception as e:
        print(f"[{datetime.now().strftime('%H:%M:%S')}] Proximity enrichment error: {e}", flush=True)


# ═══════════════════════════════════════════════════════════════════════════════
# ENTRY POINT
# ═══════════════════════════════════════════════════════════════════════════════

def persist_processed_batch(records, predictions, anomalies, *, collected_at=None):
    """Enrich routes and persist live flights, path/zone/area alerts, and 15s history."""
    enrich_records_proximity(records)
    write_flights(records, predictions, anomalies, collected_at=collected_at)
    _note_path_rule_candidates(records)
    run_live_path_rules(collected_at=collected_at)
    _run_zone_alerts(records)
    _area_track(records)
    _report_scope_drops()

    if records:
        write_history(records, collected_at=collected_at)

    uav_n = sum(1 for r in records if r.get("aircraft_type") == "uav")
    heli_n = sum(1 for r in records if "helicopter" in r.get("aircraft_type", ""))
    mil_n = sum(1 for r in records if "military" in r.get("aircraft_type", ""))
    opensky_n = sum(1 for r in records if r.get("last_seen_source") == "opensky")
    fr24_n = sum(1 for r in records if r.get("last_seen_source") == "flightradar24")
    adsb_n = sum(1 for r in records if (r.get("last_seen_source") or "").startswith(("airplanes.live", "adsb.lol")))
    anom_n = len(anomalies)
    crit_n = sum(1 for a in anomalies if a.get("severity_level") == "critical")

    print(
        f"[{_ts()}] Tracked: {len(records)} "
        f"(OpenSky: {opensky_n}, FR24: {fr24_n}, ADSB: {adsb_n}, Military: {mil_n}, Heli: {heli_n}, UAV: {uav_n}) | "
        f"Pred: {len(predictions)} | "
        f"Anomalies: {anom_n} (Critical: {crit_n})",
        flush=True,
    )


def main():
    diode_mode = os.getenv("ADSB_DIODE_MODE", "spool").strip().lower()
    print("═" * 80, flush=True)
    print("Military Flight Ingestion V3 Enhanced — ADSB + OpenSky + FlightRadar24", flush=True)
    print("═" * 80, flush=True)
    run_migrations()
    _area_track_start()
    if alert_delivery and alert_delivery.enabled():
        import threading
        def _delivery_conn(_state={}):
            c = _state.get("c")
            if c is None or c.closed:
                c = _state["c"] = psycopg2.connect(DB_URL)      # its own connection: the poll loop owns get_conn()
            return c
        threading.Thread(target=alert_delivery.loop, args=(_delivery_conn,), name="alert-delivery-v2", daemon=True).start()
    else:
        print("alert delivery v2 is off (ADSB_ALERT_DELIVERY_V2 not true): legacy notifier paths apply", flush=True)
    print(f"  Database  : {DB_URL.split('@')[1] if '@' in DB_URL else '?'}", flush=True)
    print(f"  Mode      : {diode_mode}", flush=True)
    print(f"  Model Dir : {MODEL_DIR}", flush=True)
    print(f"  Sources   : {len(FETCH_SOURCES)} ADSB feeds + OpenSky {'✓' if OPENSKY_ENABLED else '✗ (disabled)'}", flush=True)
    print(f"  Poll      : {POLL_INTERVAL_SEC}s | History: {HISTORY_SAMPLE_INTERVAL_SEC}s | TTL: {TACTICAL_TTL_MINUTES}m", flush=True)
    print(f"  Dedup     : {DEDUP_WINDOW_SEC}s window (cross-source, ADSB > OpenSky > FR24)", flush=True)

    if predictor and getattr(predictor, "available", False):
        print(f"  Predictor : ✓ Loaded (seq_len={predictor.seq_len}, device={predictor.device})", flush=True)
    else:
        print(f"  Predictor : Decoupled (GPU Path Prediction Service active in Backend)", flush=True)

    if OPENSKY_ENABLED and OPENSKY_AUTHENTICATED:
        print(f"  OpenSky   : ✓ Enabled + Auth (user: {OPENSKY_USERNAME[:10]}***) — {OPENSKY_TIER_LABEL}, {OPENSKY_CREDIT_COST} cred/req, active {OPENSKY_POLL_EVERY * POLL_INTERVAL_SEC}s cadence", flush=True)
    elif OPENSKY_ENABLED:
        print(f"  OpenSky   : ✓ Enabled (no auth) — active {OPENSKY_POLL_EVERY * POLL_INTERVAL_SEC}s cadence", flush=True)
    else:
        print(f"  OpenSky   : ✗ Disabled", flush=True)

    if FR24_ENABLED:
        print(f"  FR24      : ✓ Enabled (9 worldwide zones, every {FR24_POLL_EVERY * POLL_INTERVAL_SEC}s)", flush=True)
    else:
        print(f"  FR24      : ✗ Disabled (set FR24_API_TOKEN in .env to enable)", flush=True)

    print("Loading India boundary...", flush=True)
    india_feat = load_india_boundary()
    _load_registry_cache()
    print("Ready.", flush=True)
    print("═" * 80, flush=True)

    refresh_rules_cache(force=True)

    collector = consumer = None
    if diode_mode != "legacy":
        try:
            from .diode_spool import DiodeSpool
            from .diode_collector import DiodeCollector
            from .diode_consumer import DiodeConsumer
        except ImportError:
            from diode_spool import DiodeSpool
            from diode_collector import DiodeCollector
            from diode_consumer import DiodeConsumer
        spool = DiodeSpool()
        collector = DiodeCollector(spool=spool)
        consumer = DiodeConsumer(spool=spool)
        print(f"  Spool Dir : {spool.root} (compress={spool.compress}, ttl={spool.processed_ttl_hours}h)", flush=True)

    poll_count = -1
    history_poll_count = 0

    _last_registry_refresh = time.time()

    while True:
        refresh_rules_cache()
        if time.time() - _last_registry_refresh >= 120:   # pick up operator verifications without a restart
            _refresh_registry_verified()
            _last_registry_refresh = time.time()

        # Increment BEFORE poll so poll_count=0 on the first iteration
        poll_count += 1

        if collector is not None and consumer is not None:
            collector.collect_live_poll(poll_count=poll_count)
            consumer.drain_inbox(india_feat)
            consumer.tick_maintenance(poll_count)
        else:
            # Legacy direct in-memory mode
            records, predictions, anomalies = poll(india_feat, poll_count=poll_count)
            enrich_records_proximity(records)
            write_flights(records, predictions, anomalies)
            _note_path_rule_candidates(records)
            run_live_path_rules()
            _run_zone_alerts(records)
            _area_track(records)
            _report_scope_drops()

            history_poll_count += 1
            if history_poll_count >= 3 and records:
                write_history(records)
                history_poll_count = 0

            if poll_count % CLEANUP_EVERY_POLLS == 0:
                cleanup_stale_live_data()
                cleanup_3month_retention_data()

            uav_n = sum(1 for r in records if r.get("aircraft_type") == "uav")
            heli_n = sum(1 for r in records if "helicopter" in r.get("aircraft_type", ""))
            mil_n = sum(1 for r in records if "military" in r.get("aircraft_type", ""))
            opensky_n = sum(1 for r in records if r.get("last_seen_source") == "opensky")
            fr24_n = sum(1 for r in records if r.get("last_seen_source") == "flightradar24")
            adsb_n = sum(1 for r in records if (r.get("last_seen_source") or "").startswith(("airplanes.live", "adsb.lol")))
            anom_n = len(anomalies)
            crit_n = sum(1 for a in anomalies if a.get("severity_level") == "critical")

            print(
                f"[{_ts()}] Tracked: {len(records)} "
                f"(OpenSky: {opensky_n}, FR24: {fr24_n}, ADSB: {adsb_n}, Military: {mil_n}, Heli: {heli_n}, UAV: {uav_n}) | "
                f"Pred: {len(predictions)} | "
                f"Anomalies: {anom_n} (Critical: {crit_n})",
                flush=True,
            )

        time.sleep(POLL_INTERVAL_SEC)


if __name__ == "__main__":
    main()


# """
# Military flight ingestion V3 — Enhanced with deduplication, 15s history sampling, 
# anomaly detection, India boundary monitoring, and trajectory prediction.

# Sources  : adsb.lol/v2/mil, airplanes.live/v2/mil, adsb.lol/v2/ladd
# Enrichment: hexdb.io (aircraft metadata + route + airport)
# Prediction: iTransformer model (5-min, 10-min, 15-min horizons)
# Anomalies : Rule-based detection + boundary analysis
# DB        : ShaktiDB with persistent history + auto-cleanup of live data

# Poll cadence: 5s (tactical_flights), 15s sampling to history
# Auto-cleanup: tactical_flights data older than 120 minutes deleted
# Deduplication: Prevents duplicate submissions within 5s window
# """

# import asyncio
# import hashlib
# import json
# import os
# import math
# import time
# from collections import defaultdict
# from concurrent.futures import ThreadPoolExecutor, as_completed
# from datetime import datetime, timezone, timedelta
# import psycopg2
# import psycopg2.extras
# import requests
# from realtime_trajectory_predictor import RealtimeTrajectoryPredictor

# # ═══════════════════════════════════════════════════════════════════════════════
# # CONFIGURATION
# # ═══════════════════════════════════════════════════════════════════════════════

# DB_URL = os.getenv(
#     "DATABASE_URL",
#     "postgresql://<user>:<redacted>@<host>:<port>/fortress_ntxx_db",
# )
# MODEL_DIR = os.getenv(
#     "TRAJECTORY_MODEL_RUN_DIR",
#     os.path.join(os.path.dirname(os.path.abspath(__file__)), "models", "itransformer_5s_v1"),
# )

# # Sampling & Cleanup Configuration
# POLL_INTERVAL_SEC = 5          # Fetch & upsert tactical_flights every 5s
# HISTORY_SAMPLE_INTERVAL_SEC = 15  # Store to history table every 15s
# TACTICAL_TTL_MINUTES = 120     # Auto-delete tactical_flights after 120 min
# CLEANUP_EVERY_POLLS = 24       # Run cleanup every Nth poll (~120s)
# DEDUP_WINDOW_SEC = 5           # Dedup cache retention

# # Geographic Configuration
# CENTER_LAT = 21.15
# CENTER_LON = 79.09
# SEARCH_RADIUS = 250  # kilometers
# INDIA_GEOJSON_URL = "https://raw.githubusercontent.com/datasets/geo-countries/master/data/countries.geojson"
# HEXDB_BASE_URL = "https://hexdb.io/api/v1"
# USER_AGENT = "military-flight-tracker/3.0"

# # All military / government ADS-B feeds
# # Note: /v2/mil and /v2/ladd do NOT accept lat/lon/radius query params — they
# # return all aircraft globally; geographic filtering is done client-side.
# FETCH_SOURCES = [
#     ("adsb.lol/mil",      "https://api.adsb.lol/v2/mil"),
#     ("airplanes.live/mil","https://api.airplanes.live/v2/mil"),
#     ("adsb.lol/ladd",     "https://api.adsb.lol/v2/ladd"),
# ]

# # ═══════════════════════════════════════════════════════════════════════════════
# # ANOMALY DETECTION CONFIGURATION
# # ═══════════════════════════════════════════════════════════════════════════════

# # Rule thresholds for anomaly detection
# ANOMALY_RULES = {
#     "emergency_squawk": {
#         "codes": ["7700", "7600", "7500"],
#         "severity": "critical",
#     },
#     "unauthorized_boundary_crossing": {
#         "zone": "india",
#         "severity": "high",
#     },
#     "parallel_movement": {
#         "heading_stability_deg": 10,  # heading change < 10° over 5 samples
#         "duration_samples": 5,
#         "severity": "medium",
#     },
#     "circling_pattern": {
#         "heading_change_per_5s_deg": 20,  # significant turn rate
#         "min_circle_radius_m": 500,
#         "severity": "medium",
#     },
#     "unknown_operator": {
#         "registered_owner_null": True,
#         "reg_country_null": True,
#         "severity": "medium",
#     },
#     "non_india_origin_to_india": {
#         "origin_country_not_india": True,
#         "destination_india": True,
#         "severity": "high",
#     },
# }

# # ═══════════════════════════════════════════════════════════════════════════════
# # GLOBAL STATE & CACHES
# # ═══════════════════════════════════════════════════════════════════════════════

# session = requests.Session()
# session.headers.update({"User-Agent": USER_AGENT})

# india_boundary_feature = None
# aircraft_enrichment_cache = {}
# route_cache = {}
# airport_cache = {}

# # Track aircraft state for anomaly detection
# aircraft_state = {}  # hex → {was_inside, last_seen, heading_history, position_history, …}
# dedup_cache = {}  # hash_value → {hex, count, timestamp}
# last_history_write = {}  # hex → last timestamp written to history

# # Trajectory predictor
# predictor = RealtimeTrajectoryPredictor(
#     run_dir=MODEL_DIR,
#     center_lat=CENTER_LAT,
#     center_lon=CENTER_LON,
# )

# # Database connection
# _conn = None


# # ═══════════════════════════════════════════════════════════════════════════════
# # UTILITY FUNCTIONS
# # ═══════════════════════════════════════════════════════════════════════════════

# def get_conn():
#     """Get or create persistent DB connection."""
#     global _conn
#     try:
#         if _conn is None or _conn.closed:
#             raise psycopg2.OperationalError
#         _conn.isolation_level
#     except Exception:
#         _conn = psycopg2.connect(DB_URL)
#     return _conn


# def _ts():
#     """Formatted timestamp for logging."""
#     return datetime.now(timezone.utc).strftime("%H:%M:%S")


# def _compute_record_hash(ac_dict):
#     """Compute hash of key fields for deduplication."""
#     key_fields = f"{ac_dict.get('hex')}{ac_dict.get('lat')}{ac_dict.get('lon')}{ac_dict.get('alt_baro')}{ac_dict.get('ground_speed')}"
#     return hashlib.md5(key_fields.encode()).hexdigest()


# # ═══════════════════════════════════════════════════════════════════════════════
# # INDIA BOUNDARY DETECTION
# # ═══════════════════════════════════════════════════════════════════════════════

# def load_india_boundary():
#     """Load India geopolitical boundary from external source."""
#     global india_boundary_feature
#     if india_boundary_feature is not None:
#         return india_boundary_feature
    
#     try:
#         resp = session.get(INDIA_GEOJSON_URL, timeout=30)
#         resp.raise_for_status()
#         for feat in resp.json().get("features", []):
#             p = feat.get("properties", {})
#             if (p.get("ADMIN") == "India" or p.get("name") == "India"
#                     or p.get("ISO_A3") == "IND" or p.get("ISO3166_1_Alpha_3") == "IND"):
#                 india_boundary_feature = feat
#                 return feat
#         raise RuntimeError("India boundary not found in GeoJSON")
#     except Exception as e:
#         print(f"[{_ts()}] Warning: Could not load India boundary: {e}", flush=True)
#         # Fallback to simple bounding box
#         return None


# def _in_ring(lat, lon, ring) -> bool:
#     """Point-in-polygon test using ray casting."""
#     inside = False
#     n = len(ring)
#     for i in range(n):
#         j = n - 1 if i == 0 else i - 1
#         xi, yi = ring[i]
#         xj, yj = ring[j]
#         if ((yi > lat) != (yj > lat)) and (lon < ((xj - xi) * (lat - yi)) / ((yj - yi) or 1e-12) + xi):
#             inside = not inside
#     return inside


# def is_inside_india(lat, lon, feature) -> bool:
#     """Check if coordinates are inside India using GeoJSON or bounding box."""
#     if not feature:
#         # Fallback: India bounding box
#         return 8.0 <= lat <= 37.5 and 67.0 <= lon <= 97.5
    
#     geom = feature.get("geometry", {})
#     gtype = geom.get("type")
#     coords = geom.get("coordinates", [])
    
#     if gtype == "Polygon":
#         return _in_ring(lat, lon, coords[0]) and all(not _in_ring(lat, lon, h) for h in coords[1:])
#     if gtype == "MultiPolygon":
#         return any(
#             _in_ring(lat, lon, poly[0]) and all(not _in_ring(lat, lon, h) for h in poly[1:])
#             for poly in coords
#         )
#     return 8.0 <= lat <= 37.5 and 67.0 <= lon <= 97.5  # Fallback


# def _haversine_m(lat1, lon1, lat2, lon2) -> float:
#     """Calculate distance in meters between two coordinates."""
#     R = 6_371_000
#     φ1, φ2 = math.radians(lat1), math.radians(lat2)
#     dφ = math.radians(lat2 - lat1)
#     dλ = math.radians(lon2 - lon1)
#     a = math.sin(dφ/2)**2 + math.cos(φ1)*math.cos(φ2)*math.sin(dλ/2)**2
#     return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1-a))


# def _normalize_heading_diff(h1, h2) -> float:
#     """Calculate minimum heading change (accounts for 360° wrap)."""
#     diff = abs(h1 - h2)
#     return min(diff, 360 - diff)


# # ═══════════════════════════════════════════════════════════════════════════════
# # AIRCRAFT CLASSIFICATION (ENHANCED)
# # ═══════════════════════════════════════════════════════════════════════════════

# _HELI_CATS = {"A7"}
# _UAV_CATS = {"B6", "B7"}
# _LIGHT_CATS = {"A1", "A2"}
# _HIGHPERF_CATS = {"A6"}
# _LARGE_CATS = {"A3", "A4", "A5"}

# _HELI_PREFIXES = ("H", "EC", "AS", "SA", "BK", "R22", "R44", "R66", "B06", "B407", "B412", "B429", "B430")
# _PRIVATE_JET_PFX = ("C25", "C26", "C27", "C28", "C30", "C50", "C55", "C56", "CL", "GL", "GALX", "GLEX", "GLF", "FA", "LJ")
# _MIL_EXACT = {"C130", "C17", "C5", "KC46", "KC135", "P8", "E3TF", "B52", "B1", "F16", "F18", "A400",
#               "A400M", "C27J", "C295", "IL76", "AN12", "AN26", "AN32", "H60", "UH60", "CH47", "AH64",
#               "MQ9", "RQ4", "RQ7", "MQ1"}
# _MIL_PREFIXES = ("KC", "RC", "MC", "AC", "CH", "UH", "AH", "MH", "SH", "HH", "RQ", "MQ")


# def classify_aircraft(ac: dict, source_name: str) -> str:
#     """Classify aircraft type with enhanced rules."""
#     icao = (ac.get("t") or "").upper()
#     cat = (ac.get("category") or "").upper()

#     # Military feed has highest confidence
#     if source_name.lower().startswith(("adsb.lol/mil", "airplanes.live/mil")):
#         if cat in _HELI_CATS or any(icao.startswith(p) for p in _HELI_PREFIXES):
#             return "military_helicopter"
#         return "military"

#     # Check dbFlags bit 0 (military flag)
#     if (ac.get("dbFlags") or 0) & 1:
#         if cat in _HELI_CATS or any(icao.startswith(p) for p in _HELI_PREFIXES):
#             return "military_helicopter"
#         return "military"

#     # Known military type codes
#     if icao in _MIL_EXACT or any(icao.startswith(p) for p in _MIL_PREFIXES):
#         if cat in _HELI_CATS:
#             return "military_helicopter"
#         return "military"

#     if cat in _UAV_CATS:
#         return "uav"
#     if cat in _HELI_CATS or any(icao.startswith(p) for p in _HELI_PREFIXES):
#         return "helicopter"
#     if any(icao.startswith(p) for p in _PRIVATE_JET_PFX):
#         return "private_jet"
#     if cat in _LIGHT_CATS:
#         return "light_aircraft"
#     if cat in _HIGHPERF_CATS:
#         return "high_performance_airplane"
#     if cat in _LARGE_CATS:
#         return "airplane"
    
#     return "unknown"


# # ═══════════════════════════════════════════════════════════════════════════════
# # HEXDB ENRICHMENT
# # ═══════════════════════════════════════════════════════════════════════════════

# def _hexdb_get(url: str):
#     """Fetch from hexdb.io with timeout."""
#     try:
#         resp = session.get(url, timeout=10)
#         resp.raise_for_status()
#         payload = resp.json()
#         return None if str(payload.get("status")) == "404" else payload
#     except Exception:
#         return None


# def enrich_aircraft(hex_code: str):
#     """Get aircraft metadata from hexdb.io cache."""
#     if hex_code not in aircraft_enrichment_cache:
#         aircraft_enrichment_cache[hex_code] = _hexdb_get(f"{HEXDB_BASE_URL}/aircraft/{hex_code.lower()}")
#     return aircraft_enrichment_cache[hex_code]


# def enrich_route(callsign: str):
#     """Get route from hexdb.io cache."""
#     if callsign not in route_cache:
#         route_cache[callsign] = _hexdb_get(f"{HEXDB_BASE_URL}/route/icao/{callsign}")
#     return route_cache[callsign]


# def enrich_airport(icao: str):
#     """Get airport metadata from hexdb.io cache."""
#     if not icao:
#         return None
#     if icao not in airport_cache:
#         airport_cache[icao] = _hexdb_get(f"{HEXDB_BASE_URL}/airport/icao/{icao}")
#     return airport_cache[icao]


# # ═══════════════════════════════════════════════════════════════════════════════
# # BUILD FLIGHT RECORD
# # ═══════════════════════════════════════════════════════════════════════════════

# def build_record(ac: dict, source_name: str, india_feat) -> dict:
#     """Build complete flight record with enrichment and geofencing."""
#     lat, lon = ac.get("lat"), ac.get("lon")
#     hex_code = (ac.get("hex") or "").strip().upper()
#     callsign = str(ac.get("flight") or "").strip()
#     reg = ac.get("r")
#     aircraft_type = classify_aircraft(ac, source_name)
#     in_india = is_inside_india(lat, lon, india_feat) if (lat and lon) else False

#     # Enrichment: aircraft metadata
#     meta = enrich_aircraft(hex_code) if hex_code else None
#     route = enrich_route(callsign) if callsign else None

#     route_text = route.get("route") if route else None
#     orig_icao = dest_icao = None
#     if route_text and "-" in route_text:
#         parts = route_text.split("-", 1)
#         orig_icao, dest_icao = parts[0].strip(), parts[1].strip()

#     orig_ap = enrich_airport(orig_icao)
#     dest_ap = enrich_airport(dest_icao)

#     # Normalize altitude
#     alt_raw = ac.get("alt_baro")
#     if isinstance(alt_raw, (int, float)):
#         alt_baro = str(round(alt_raw))
#     elif str(alt_raw).lower() == "ground":
#         alt_baro = "ground"
#     else:
#         alt_baro = None

#     # Determine region category based on coordinates and boundaries
#     region_category = "unknown"
#     if in_india:
#         region_category = "india"
#     elif lat and lon:
#         # Check if in neighboring regions (simplified)
#         if (28 <= lat <= 36) and (73 <= lon <= 86):
#             region_category = "neighbor"

#     return {
#         "hex": hex_code,
#         "callsign": callsign,
#         "registration": reg,
#         "aircraft_type": aircraft_type,
#         "db_flags": 1,
#         "category": ac.get("category"),
#         "lat": lat,
#         "lon": lon,
#         "alt_baro": alt_baro,
#         "alt_geom": ac.get("alt_geom"),
#         "ground_speed": ac.get("gs"),
#         "ias": ac.get("ias"),
#         "tas": ac.get("tas"),
#         "mach": ac.get("mach"),
#         "vertical_rate": ac.get("baro_rate"),
#         "geom_rate": ac.get("geom_rate"),
#         "heading": ac.get("track"),
#         "track_rate": ac.get("track_rate"),
#         "roll": ac.get("roll"),
#         "mag_heading": ac.get("mag_heading"),
#         "true_heading": ac.get("true_heading"),
#         "target_altitude": ac.get("nav_altitude_mcp"),
#         "target_heading": ac.get("nav_heading"),
#         "nav_modes": ac.get("nav_modes"),
#         "squawk": ac.get("squawk"),
#         "emergency": ac.get("emergency") or "none",
#         "seen_pos": ac.get("seen_pos"),
#         "seen": ac.get("seen"),
#         "nic": ac.get("nic"),
#         "wind_direction": ac.get("wd"),
#         "wind_speed": ac.get("ws"),
#         "oat": ac.get("oat"),
#         "tat": ac.get("tat"),
#         "in_inner_zone": in_india,
#         "in_restricted_zone": False,  # Can be enhanced with restricted airspace DB
#         "region_category": region_category,
#         # Enrichment
#         "registered_owner": meta.get("RegisteredOwners") if meta else None,
#         "operator_code": meta.get("OperatorFlagCode") if meta else None,
#         "icao_type_code": meta.get("ICAOTypeCode") if meta else None,
#         "aircraft_model": meta.get("Type") if meta else None,
#         "manufacturer": meta.get("Manufacturer") if meta else None,
#         "reg_country": meta.get("RegisteredCountry") if meta else None,
#         "route_code": route_text,
#         "origin_airport_icao": orig_icao,
#         "destination_airport_icao": dest_icao,
#         "origin_airport_name": orig_ap.get("airport") if orig_ap else None,
#         "destination_airport_name": dest_ap.get("airport") if dest_ap else None,
#         "origin_airport_iata": orig_ap.get("iata") if orig_ap else None,
#         "destination_airport_iata": dest_ap.get("iata") if dest_ap else None,
#         "origin_country_code": orig_ap.get("country_code") if orig_ap else None,
#         "destination_country_code": dest_ap.get("country_code") if dest_ap else None,
#         "origin_region_name": orig_ap.get("region_name") if orig_ap else None,
#         "destination_region_name": dest_ap.get("region_name") if dest_ap else None,
#         "last_seen_source": source_name,
#         "duplicate_count": 0,
#         "timestamp": datetime.now(timezone.utc).isoformat(),
#     }


# # ═══════════════════════════════════════════════════════════════════════════════
# # DEDUPLICATION LOGIC
# # ═══════════════════════════════════════════════════════════════════════════════

# def check_and_register_dedup(rec: dict) -> bool:
#     """
#     Check if record is duplicate. Update count if so. Return True if UNIQUE.
#     Dedup window: 5 seconds per hex.
#     """
#     hex_code = rec.get("hex")
#     if not hex_code:
#         return True

#     hash_val = _compute_record_hash(rec)
#     now = datetime.now(timezone.utc).timestamp()

#     # Cleanup old cache entries (older than 5 sec)
#     to_delete = [h for h, d in dedup_cache.items() if (now - d.get("timestamp", now)) > DEDUP_WINDOW_SEC]
#     for h in to_delete:
#         dedup_cache.pop(h, None)

#     if hash_val in dedup_cache:
#         dedup_cache[hash_val]["count"] += 1
#         rec["duplicate_count"] = dedup_cache[hash_val]["count"]
#         return False  # DUPLICATE

#     # New record
#     dedup_cache[hash_val] = {
#         "hex": hex_code,
#         "timestamp": now,
#         "count": 0,
#     }
#     return True  # UNIQUE


# # ═══════════════════════════════════════════════════════════════════════════════
# # ANOMALY DETECTION
# # ═══════════════════════════════════════════════════════════════════════════════

# def detect_anomalies(rec: dict, prev_state: dict) -> list:
#     """
#     Detect all applicable anomalies for this record.
#     Returns list of anomaly dicts ready for insertion.
#     """
#     anomalies = []
#     hex_code = rec.get("hex")
#     callsign = rec.get("callsign")
    
#     # 1. Emergency Squawk Detection
#     squawk = rec.get("squawk", "")
#     if squawk in ["7700", "7600", "7500"]:
#         anomalies.append({
#             "hex": hex_code,
#             "callsign": callsign,
#             "registration": rec.get("registration"),
#             "aircraft_type": rec.get("aircraft_type"),
#             "manufacturer": rec.get("manufacturer"),
#             "reg_country": rec.get("reg_country"),
#             "anomaly_type": "emergency_squawk",
#             "severity_level": "critical",
#             "description": f"Emergency squawk {squawk} detected",
#             "detected_lat": rec.get("lat"),
#             "detected_lon": rec.get("lon"),
#             "in_india_airspace": rec.get("in_inner_zone", False),
#             "region_info": rec.get("region_category"),
#             "heading": rec.get("heading"),
#             "ground_speed": rec.get("ground_speed"),
#             "vertical_rate": rec.get("vertical_rate"),
#             "altitude_ft": rec.get("alt_geom"),
#             "origin_airport": rec.get("origin_airport_iata"),
#             "destination_airport": rec.get("destination_airport_iata"),
#             "origin_country": rec.get("origin_country_code"),
#             "destination_country": rec.get("destination_country_code"),
#             "rule_triggered": "emergency_squawk",
#             "rule_parameters": {"squawk_code": squawk},
#             "source_api": rec.get("last_seen_source"),
#         })
    
#     # 2. Unauthorized Boundary Crossing (India entry from non-India)
#     in_india = rec.get("in_inner_zone", False)
#     was_in_india = prev_state.get("was_in_india", False) if prev_state else False
    
#     if in_india and not was_in_india and rec.get("origin_country_code") and rec.get("origin_country_code") != "IN":
#         anomalies.append({
#             "hex": hex_code,
#             "callsign": callsign,
#             "registration": rec.get("registration"),
#             "aircraft_type": rec.get("aircraft_type"),
#             "manufacturer": rec.get("manufacturer"),
#             "reg_country": rec.get("reg_country"),
#             "anomaly_type": "unauthorized_boundary_crossing",
#             "severity_level": "high",
#             "description": f"Aircraft from {rec.get('origin_country_code')} entered India airspace",
#             "detected_lat": rec.get("lat"),
#             "detected_lon": rec.get("lon"),
#             "in_india_airspace": True,
#             "region_info": "india",
#             "heading": rec.get("heading"),
#             "ground_speed": rec.get("ground_speed"),
#             "altitude_ft": rec.get("alt_geom"),
#             "origin_airport": rec.get("origin_airport_iata"),
#             "destination_airport": rec.get("destination_airport_iata"),
#             "origin_country": rec.get("origin_country_code"),
#             "destination_country": rec.get("destination_country_code"),
#             "rule_triggered": "unauthorized_boundary_crossing",
#             "rule_parameters": {"origin_country": rec.get("origin_country_code")},
#             "source_api": rec.get("last_seen_source"),
#         })
    
#     # 3. Parallel Movement Pattern (steady heading, minimal turn rate)
#     if prev_state and prev_state.get("heading_history"):
#         heading_history = prev_state["heading_history"][-10:]  # Last 10 samples
#         if len(heading_history) >= 5:
#             heading_changes = [_normalize_heading_diff(heading_history[i], heading_history[i-1])
#                              for i in range(1, len(heading_history))]
#             avg_heading_change = sum(heading_changes) / len(heading_changes)
            
#             # if avg_heading_change < 10 and rec.get("ground_speed", 0) > 100:
#             if avg_heading_change < 10 and (rec.get("ground_speed") or 0) > 100:  # Moving, stable heading
#                 anomalies.append({
#                     "hex": hex_code,
#                     "callsign": callsign,
#                     "registration": rec.get("registration"),
#                     "aircraft_type": rec.get("aircraft_type"),
#                     "manufacturer": rec.get("manufacturer"),
#                     "reg_country": rec.get("reg_country"),
#                     "anomaly_type": "parallel_movement_pattern",
#                     "severity_level": "medium",
#                     "description": f"Sustained parallel movement detected (heading stability: {avg_heading_change:.1f}°)",
#                     "detected_lat": rec.get("lat"),
#                     "detected_lon": rec.get("lon"),
#                     "in_india_airspace": rec.get("in_inner_zone", False),
#                     "heading": rec.get("heading"),
#                     "ground_speed": rec.get("ground_speed"),
#                     "vertical_rate": rec.get("vertical_rate"),
#                     "altitude_ft": rec.get("alt_geom"),
#                     "rule_triggered": "parallel_movement",
#                     "rule_parameters": {"avg_heading_change_deg": avg_heading_change, "sample_count": len(heading_history)},
#                     "source_api": rec.get("last_seen_source"),
#                 })
    
#     # 4. Circling Pattern (high turn rate, circular path)
#     if prev_state and prev_state.get("heading_history"):
#         heading_history = prev_state["heading_history"][-5:]
#         if len(heading_history) >= 2:
#             heading_changes = [_normalize_heading_diff(heading_history[i], heading_history[i-1])
#                              for i in range(1, len(heading_history))]
#             avg_turn_rate = sum(heading_changes) / len(heading_changes)
            
#             # if avg_turn_rate > 20 and rec.get("ground_speed", 0) > 80:
#             if avg_turn_rate > 20 and (rec.get("ground_speed") or 0) > 80:  # Significant turn + moving
#                 anomalies.append({
#                     "hex": hex_code,
#                     "callsign": callsign,
#                     "registration": rec.get("registration"),
#                     "aircraft_type": rec.get("aircraft_type"),
#                     "manufacturer": rec.get("manufacturer"),
#                     "reg_country": rec.get("reg_country"),
#                     "anomaly_type": "circling_pattern",
#                     "severity_level": "medium",
#                     "description": f"Circling/loitering pattern detected (turn rate: {avg_turn_rate:.1f}°/5s)",
#                     "detected_lat": rec.get("lat"),
#                     "detected_lon": rec.get("lon"),
#                     "in_india_airspace": rec.get("in_inner_zone", False),
#                     "heading": rec.get("heading"),
#                     "ground_speed": rec.get("ground_speed"),
#                     "altitude_ft": rec.get("alt_geom"),
#                     "rule_triggered": "circling_pattern",
#                     "rule_parameters": {"avg_turn_rate_deg_per_5s": avg_turn_rate},
#                     "source_api": rec.get("last_seen_source"),
#                 })
    
#     # 5. Unknown Operator (missing registration owner/country)
#     if not rec.get("registered_owner") or not rec.get("reg_country"):
#         anomalies.append({
#             "hex": hex_code,
#             "callsign": callsign,
#             "registration": rec.get("registration"),
#             "aircraft_type": rec.get("aircraft_type"),
#             "manufacturer": rec.get("manufacturer"),
#             "reg_country": rec.get("reg_country"),
#             "anomaly_type": "unknown_operator",
#             "severity_level": "low",
#             "description": "Aircraft operator information not available in registries",
#             "detected_lat": rec.get("lat"),
#             "detected_lon": rec.get("lon"),
#             "in_india_airspace": rec.get("in_inner_zone", False),
#             "rule_triggered": "unknown_operator",
#             "rule_parameters": {"owner_null": not rec.get("registered_owner"), "country_null": not rec.get("reg_country")},
#             "source_api": rec.get("last_seen_source"),
#         })
    
#     return anomalies


# def update_aircraft_state(rec: dict):
#     """Update tracking state for anomaly detection."""
#     hex_code = rec.get("hex")
#     if not hex_code:
#         return

#     current_state = aircraft_state.get(hex_code, {})

#     # Maintain heading history (last 20 samples for pattern detection)
#     heading_history = current_state.get("heading_history", [])
#     if rec.get("heading") is not None:
#         heading_history.append(rec["heading"])
#         if len(heading_history) > 20:
#             heading_history = heading_history[-20:]

#     # Maintain position history for movement analysis
#     position_history = current_state.get("position_history", [])
#     if rec.get("lat") and rec.get("lon"):
#         position_history.append({"lat": rec["lat"], "lon": rec["lon"], "ts": datetime.now(timezone.utc)})
#         if len(position_history) > 30:
#             position_history = position_history[-30:]

#     aircraft_state[hex_code] = {
#         "was_in_india": rec.get("in_inner_zone", False),
#         "heading_history": heading_history,
#         "position_history": position_history,
#         "last_seen": rec.get("timestamp"),
#         "aircraft_type": rec.get("aircraft_type"),
#         "origin_country": rec.get("origin_country_code"),
#     }


# # ═══════════════════════════════════════════════════════════════════════════════
# # DATABASE OPERATIONS
# # ═══════════════════════════════════════════════════════════════════════════════

# def _live_tuple(r: dict):
#     """Create tuple for tactical_flights insertion."""
#     now = datetime.now(timezone.utc).isoformat()
#     return (
#         r["hex"], r["callsign"], r["registration"], r["aircraft_type"],
#         r["db_flags"], r["category"],
#         r["lat"], r["lon"], r["alt_baro"], r["alt_geom"],
#         r["ground_speed"], r["ias"], r["tas"], r["mach"],
#         r["vertical_rate"], r["geom_rate"], r["heading"],
#         r["track_rate"], r["roll"], r["mag_heading"], r["true_heading"],
#         r["target_altitude"], r["target_heading"], r["nav_modes"],
#         r["squawk"], r["emergency"],
#         r["seen_pos"], r["seen"], r["nic"],
#         r["wind_direction"], r["wind_speed"], r["oat"], r["tat"],
#         r["in_inner_zone"], r["in_restricted_zone"], r["region_category"],
#         r["registered_owner"], r["operator_code"], r["icao_type_code"],
#         r["aircraft_model"], r["manufacturer"], r["route_code"],
#         r["origin_airport_icao"], r["destination_airport_icao"],
#         r["origin_airport_name"], r["destination_airport_name"],
#         r["origin_airport_iata"], r["destination_airport_iata"],
#         r["origin_country_code"], r["destination_country_code"],
#         r["origin_region_name"], r["destination_region_name"],
#         r["reg_country"],
#         r["last_seen_source"], r["duplicate_count"],
#         r["timestamp"], now,
#     )


# def _history_tuple(r: dict):
#     """Create tuple for tactical_flight_history insertion."""
#     return (
#         r["hex"], r["callsign"], r["registration"], r["aircraft_type"],
#         r["lat"], r["lon"],
#         r["alt_baro"], r["alt_geom"], r["ground_speed"],
#         r["heading"], r["vertical_rate"], r["squawk"],
#         r["emergency"], r["in_inner_zone"], r["region_category"],
#         r["db_flags"], r["category"],
#         r["registered_owner"], r["operator_code"], r["icao_type_code"],
#         r["aircraft_model"], r["manufacturer"],
#         r["origin_airport_icao"], r["destination_airport_icao"],
#         r["reg_country"],
#         r["duplicate_count"], r["last_seen_source"],
#         r["timestamp"],
#     )


# def _anomaly_tuple(a: dict):
#     """Create tuple for flight_anomalies insertion."""
#     return (
#         a["hex"], a["callsign"], a["registration"], a["aircraft_type"],
#         a["manufacturer"], a["reg_country"],
#         a["anomaly_type"], a["severity_level"], a.get("description"),
#         a.get("detected_lat"), a.get("detected_lon"), a.get("in_india_airspace"),
#         a.get("region_info"), a.get("heading"), a.get("ground_speed"),
#         a.get("vertical_rate"), a.get("altitude_ft"),
#         a.get("origin_airport"), a.get("destination_airport"),
#         a.get("origin_country"), a.get("destination_country"),
#         a.get("route_code"),
#         a["rule_triggered"],
#         json.dumps(a.get("rule_parameters", {})),
#         None,  # anomaly_start_time (set to detected_at in trigger)
#         None,  # anomaly_end_time
#         None,  # duration_seconds
#         a.get("source_api"),
#         "active",  # alert_status
#     )


# _UPSERT_LIVE_SQL = """
# INSERT INTO tactical_flights (
#     hex, callsign, registration, aircraft_type, db_flags, category,
#     lat, lon, alt_baro, alt_geom, ground_speed, ias, tas, mach,
#     vertical_rate, geom_rate, heading, track_rate, roll, mag_heading,
#     true_heading, target_altitude, target_heading, nav_modes,
#     squawk, emergency, seen_pos, seen, nic,
#     wind_direction, wind_speed, oat, tat,
#     in_inner_zone, in_restricted_zone, region_category,
#     registered_owner, operator_code, icao_type_code,
#     aircraft_model, manufacturer, route_code,
#     origin_airport_icao, destination_airport_icao,
#     origin_airport_name, destination_airport_name,
#     origin_airport_iata, destination_airport_iata,
#     origin_country_code, destination_country_code,
#     origin_region_name, destination_region_name,
#     reg_country, last_seen_source, duplicate_count,
#     timestamp, updated_at
# ) VALUES %s
# ON CONFLICT (hex) DO UPDATE SET
#     callsign = EXCLUDED.callsign,
#     lat = EXCLUDED.lat,
#     lon = EXCLUDED.lon,
#     alt_baro = EXCLUDED.alt_baro,
#     alt_geom = EXCLUDED.alt_geom,
#     ground_speed = EXCLUDED.ground_speed,
#     ias = EXCLUDED.ias,
#     tas = EXCLUDED.tas,
#     mach = EXCLUDED.mach,
#     vertical_rate = EXCLUDED.vertical_rate,
#     geom_rate = EXCLUDED.geom_rate,
#     heading = EXCLUDED.heading,
#     track_rate = EXCLUDED.track_rate,
#     roll = EXCLUDED.roll,
#     mag_heading = EXCLUDED.mag_heading,
#     true_heading = EXCLUDED.true_heading,
#     target_altitude = EXCLUDED.target_altitude,
#     target_heading = EXCLUDED.target_heading,
#     nav_modes = EXCLUDED.nav_modes,
#     squawk = EXCLUDED.squawk,
#     emergency = EXCLUDED.emergency,
#     seen_pos = EXCLUDED.seen_pos,
#     seen = EXCLUDED.seen,
#     nic = EXCLUDED.nic,
#     wind_direction = EXCLUDED.wind_direction,
#     wind_speed = EXCLUDED.wind_speed,
#     oat = EXCLUDED.oat,
#     tat = EXCLUDED.tat,
#     in_inner_zone = EXCLUDED.in_inner_zone,
#     in_restricted_zone = EXCLUDED.in_restricted_zone,
#     region_category = EXCLUDED.region_category,
#     registered_owner = COALESCE(EXCLUDED.registered_owner, tactical_flights.registered_owner),
#     operator_code = COALESCE(EXCLUDED.operator_code, tactical_flights.operator_code),
#     icao_type_code = COALESCE(EXCLUDED.icao_type_code, tactical_flights.icao_type_code),
#     aircraft_model = COALESCE(EXCLUDED.aircraft_model, tactical_flights.aircraft_model),
#     manufacturer = COALESCE(EXCLUDED.manufacturer, tactical_flights.manufacturer),
#     route_code = EXCLUDED.route_code,
#     origin_airport_icao = EXCLUDED.origin_airport_icao,
#     destination_airport_icao = EXCLUDED.destination_airport_icao,
#     origin_airport_name = EXCLUDED.origin_airport_name,
#     destination_airport_name = EXCLUDED.destination_airport_name,
#     origin_airport_iata = EXCLUDED.origin_airport_iata,
#     destination_airport_iata = EXCLUDED.destination_airport_iata,
#     origin_country_code = EXCLUDED.origin_country_code,
#     destination_country_code = EXCLUDED.destination_country_code,
#     origin_region_name = EXCLUDED.origin_region_name,
#     destination_region_name = EXCLUDED.destination_region_name,
#     reg_country = COALESCE(EXCLUDED.reg_country, tactical_flights.reg_country),
#     aircraft_type = EXCLUDED.aircraft_type,
#     category = EXCLUDED.category,
#     last_seen_source = EXCLUDED.last_seen_source,
#     duplicate_count = EXCLUDED.duplicate_count,
#     db_flags = 1,
#     timestamp = EXCLUDED.timestamp,
#     updated_at = NOW()
# """

# _INSERT_HISTORY_SQL = """
# INSERT INTO tactical_flight_history (
#     hex, callsign, registration, aircraft_type,
#     lat, lon, alt_baro, alt_geom, ground_speed,
#     heading, vertical_rate, squawk,
#     emergency, in_inner_zone, region_category,
#     db_flags, category,
#     registered_owner, operator_code, icao_type_code,
#     aircraft_model, manufacturer,
#     origin_airport_icao, destination_airport_icao,
#     reg_country, duplicate_count, last_seen_source,
#     timestamp
# ) VALUES %s
# """

# _INSERT_ANOMALIES_SQL = """
# INSERT INTO flight_anomalies (
#     hex, callsign, registration, aircraft_type,
#     manufacturer, reg_country,
#     anomaly_type, severity_level, description,
#     detected_lat, detected_lon, in_india_airspace,
#     region_info, heading, ground_speed,
#     vertical_rate, altitude_ft,
#     origin_airport, destination_airport,
#     origin_country, destination_country,
#     route_code,
#     rule_triggered, rule_parameters,
#     anomaly_start_time, anomaly_end_time, duration_seconds,
#     source_api, alert_status
# ) VALUES %s
# """


# def write_flights(records: list, predictions: list, anomalies: list):
#     """Write records to tactical_flights, predictions, and anomalies."""
#     if not records:
#         return

#     try:
#         conn = get_conn()
#         with conn.cursor() as cur:
#             # Write to tactical_flights (live, 5s sample)
#             psycopg2.extras.execute_values(cur, _UPSERT_LIVE_SQL, [_live_tuple(r) for r in records])
            
#             # Write predictions if available
#             if predictions:
#                 psycopg2.extras.execute_values(
#                     cur,
#                     """INSERT INTO tactical_flight_predictions
#                        (hex, callsign, source_timestamp, prediction_generated_at, model_run_tag,
#                         horizon_minutes, current_lat, current_lon, predicted_lat, predicted_lon,
#                         delta_north_m, delta_east_m, created_at)
#                        VALUES %s""",
#                     [(p["hex"], p.get("callsign"), p.get("source_timestamp"),
#                       p.get("prediction_generated_at"), p.get("model_run_tag"),
#                       p.get("horizon_minutes"), p.get("current_lat"), p.get("current_lon"),
#                       p.get("predicted_lat"), p.get("predicted_lon"),
#                       p.get("delta_north_m"), p.get("delta_east_m"), datetime.now(timezone.utc))
#                      for p in predictions]
#                 )
            
#             # Write anomalies if detected
#             if anomalies:
#                 psycopg2.extras.execute_values(cur, _INSERT_ANOMALIES_SQL, [_anomaly_tuple(a) for a in anomalies])
        
#         conn.commit()
#     except Exception as e:
#         print(f"[{_ts()}] DB write error: {e}", flush=True)
#         try:
#             get_conn().rollback()
#         except Exception:
#             pass


# def write_history(records: list):
#     """Write sampled records to history table (15s cadence)."""
#     if not records:
#         return

#     try:
#         conn = get_conn()
#         with conn.cursor() as cur:
#             psycopg2.extras.execute_values(cur, _INSERT_HISTORY_SQL, [_history_tuple(r) for r in records])
#         conn.commit()
#     except Exception as e:
#         print(f"[{_ts()}] History write error: {e}", flush=True)
#         try:
#             get_conn().rollback()
#         except Exception:
#             pass


# def cleanup_stale_live_data():
#     """Delete tactical_flights data older than 120 minutes."""
#     cutoff_ts = datetime.now(timezone.utc) - timedelta(minutes=TACTICAL_TTL_MINUTES)
#     try:
#         conn = get_conn()
#         with conn.cursor() as cur:
#             cur.execute(
#                 "DELETE FROM tactical_flights WHERE updated_at < %s",
#                 (cutoff_ts,)
#             )
#             deleted = cur.rowcount
#         conn.commit()
#         if deleted > 0:
#             print(f"[{_ts()}] Cleaned up {deleted} stale live records (>120 min old)", flush=True)
#     except Exception as e:
#         print(f"[{_ts()}] Cleanup error: {e}", flush=True)
#         try:
#             get_conn().rollback()
#         except Exception:
#             pass


# # ═══════════════════════════════════════════════════════════════════════════════
# # MAIN POLLING LOOP
# # ═══════════════════════════════════════════════════════════════════════════════

# def poll(india_feat):
#     """
#     Single poll cycle:
#     1. Fetch from all sources, deduplicate by hex
#     2. Build enriched records in parallel
#     3. Detect anomalies
#     4. Run trajectory predictor
#     """
#     # Step 1: Fetch from all sources
#     seen = set()
#     raw_ac = []

#     for source_name, url in FETCH_SOURCES:
#         try:
#             resp = session.get(url, timeout=10)
#             resp.raise_for_status()
#             data = resp.json()
#             # adsb.lol and airplanes.live both return the array under "ac"
#             ac_list = data.get("ac", data.get("aircraft", []))
#             for ac in ac_list:
#                 if ac.get("lat") is None or ac.get("lon") is None:
#                     continue
#                 hex_code = (ac.get("hex") or "").strip().upper()
#                 if hex_code and hex_code not in seen:
#                     seen.add(hex_code)
#                     raw_ac.append((ac, source_name))
#         except Exception as e:
#             print(f"[{_ts()}] Fetch error ({source_name}): {e}", flush=True)

#     if not raw_ac:
#         return [], [], []

#     # Step 2: Build records in parallel
#     records = []
#     with ThreadPoolExecutor(max_workers=30) as pool:
#         futures = {pool.submit(build_record, ac, src, india_feat): (ac, src) for ac, src in raw_ac}
#         for fut in as_completed(futures):
#             try:
#                 rec = fut.result()
#                 records.append(rec)
#             except Exception as e:
#                 print(f"[{_ts()}] Build error: {e}", flush=True)

#     # Step 3: Deduplication - filter unique records
#     unique_records = []
#     for rec in records:
#         if check_and_register_dedup(rec):
#             unique_records.append(rec)

#     # Step 4: Anomaly detection + state update
#     anomalies = []
#     for rec in unique_records:
#         prev = aircraft_state.get(rec.get("hex"))
#         anoms = detect_anomalies(rec, prev)
#         anomalies.extend(anoms)
#         update_aircraft_state(rec)

#     # Step 5: Trajectory prediction
#     predictions = []
#     if predictor.available:
#         for rec in unique_records:
#             try:
#                 preds = predictor.update_and_predict(rec)
#                 predictions.extend(preds)
#             except Exception as e:
#                 print(f"[{_ts()}] Prediction error ({rec.get('hex')}): {e}", flush=True)

#     return unique_records, predictions, anomalies


def poll(india_feat, poll_count: int = 0):
    """Single poll cycle: fetch all sources, then run process_raw_batch()."""
    raw_ac = fetch_all_sources(poll_count=poll_count)
    return process_raw_batch(raw_ac, india_feat)


# # ═══════════════════════════════════════════════════════════════════════════════
# # ENTRY POINT
# # ═══════════════════════════════════════════════════════════════════════════════

# def main():
#     print("═" * 80, flush=True)
#     print("Military Flight Ingestion V3 - Starting", flush=True)
#     print("═" * 80, flush=True)
#     print(f"  Database  : {DB_URL.split('@')[1] if '@' in DB_URL else '?'}", flush=True)
#     print(f"  Model Dir : {MODEL_DIR}", flush=True)
#     print(f"  Sources   : {len(FETCH_SOURCES)} feeds", flush=True)
#     print(f"  Poll      : {POLL_INTERVAL_SEC}s | History: {HISTORY_SAMPLE_INTERVAL_SEC}s | TTL: {TACTICAL_TTL_MINUTES}m", flush=True)
#     print(f"  Dedup     : {DEDUP_WINDOW_SEC}s window", flush=True)

#     if predictor.available:
#         print(f"  Predictor : ✓ Loaded (seq_len={predictor.seq_len}, device={predictor.device})", flush=True)
#     else:
#         print(f"  Predictor : ✗ Unavailable ({predictor.last_error})", flush=True)

#     print("Loading India boundary...", flush=True)
#     india_feat = load_india_boundary()
#     print("Ready.", flush=True)
#     print("═" * 80, flush=True)

#     poll_count = 0
#     history_poll_count = 0

#     while True:
#         # Poll aircraft
#         records, predictions, anomalies = poll(india_feat)

#         # Always write to tactical_flights
#         write_flights(records, predictions, anomalies)

#         # Write to history every 3 polls (15s / 5s = 3)
#         history_poll_count += 1
#         if history_poll_count >= 3 and records:
#             write_history(records)
#             history_poll_count = 0

#         # Cleanup old live data every N polls
#         poll_count += 1
#         if poll_count % CLEANUP_EVERY_POLLS == 0:
#             cleanup_stale_live_data()

#         # Log status
#         uav_n = sum(1 for r in records if r.get("aircraft_type") == "uav")
#         heli_n = sum(1 for r in records if "helicopter" in r.get("aircraft_type", ""))
#         mil_n = sum(1 for r in records if "military" in r.get("aircraft_type", ""))
#         anom_n = len(anomalies)
#         crit_n = sum(1 for a in anomalies if a.get("severity_level") == "critical")

#         print(
#             f"[{_ts()}] Tracked: {len(records)}  "
#             f"(Military: {mil_n}, Heli: {heli_n}, UAV: {uav_n})  "
#             f"Pred: {len(predictions)}  "
#             f"Anomalies: {anom_n} (Critical: {crit_n})",
#             flush=True,
#         )

#         time.sleep(POLL_INTERVAL_SEC)


# if __name__ == "__main__":
#     main()
