from __future__ import annotations

import os
from dataclasses import dataclass, field
from urllib.parse import urlparse


DEFAULT_NIGHTLIGHT_RUN_AT = "times:" + ",".join(f"{h:02d}:00" for h in range(24)) + "@330"      # NASA is checked every hour (IST); the scheduler switch decides whether a check acts
NIGHTLIGHT_NAS = "/mnt/satellite_nets_2/Medium_Satellite_Image/Common_Team/Night_Light_data"      # the night-light folder (same path inside and outside the container)
DEFAULT_NIGHTLIGHT_STATE_DIR = NIGHTLIGHT_NAS + "/data/crawler"                                  # auto_pipeline_config.json, auto_pipeline.log and nightlight.duckdb
DEFAULT_NIGHTLIGHT_DB = DEFAULT_NIGHTLIGHT_STATE_DIR + "/nightlight.duckdb"
DEFAULT_NIGHTLIGHT_DB_SEED = NIGHTLIGHT_NAS + "/data/nightlight.duckdb"                         # copied once when the service's own file is new
DEFAULT_NIGHTLIGHT_PIPELINE = "primary"  # primary = NASA Bearer token (CMR+NRT); secondary = earthaccess user/pass; auto = token then earthaccess


@dataclass(frozen=True)
class Settings:
    ledger_path: str
    delivery_base_url: str          # the owning service's internal base URL (satellite_imagery_service `web`)
    delivery_token: str             # shared secret for the owner's internal endpoints (sent as a Bearer token)
    max_attempts: int
    backoff_base_s: float
    backoff_max_s: float
    control_token: str = ""         # Bearer token the control API demands (everything except /health/live); empty = control API refuses all
    # --- internet egress (the ONLY place this stack talks to the public internet) ---
    overpass_url: str = "https://overpass-api.de/api/interpreter"
    overpass_urls_extra: tuple = ()                # more Overpass servers, tried in order when the first is busy (INGEST_OVERPASS_URLS, comma separated)
    osm_api_url: str = "https://api.openstreetmap.org/api/0.6"
    egress_extra_hosts: tuple[str, ...] = ()       # more allowed hosts (e.g. an internal Overpass mirror)
    user_agent: str = "GeoInt-OSM-Monitor/1.0"
    egress_api_interval_s: float = 0.4             # the OSM API (object histories: thousands of small calls) is paced faster than Overpass, still politely
    egress_min_interval_s: float = 1.0             # politeness gap between two requests to the same host
    egress_max_response_mb: int = 256
    # --- osm_sync (Overpass monitor) ---
    osm_run_at: str = "daily:02:30:330"            # schedule text, see runner.schedule.parse_schedule
    osm_lookback_hours: float = 26.0               # first run / no earlier success: look this far back
    osm_overlap_hours: float = 2.0                 # a normal run re-reads this much before the last success (late-arriving edits)
    osm_max_history_calls: int = 4000              # per run; more than that and the run is reported partial
    osm_history_max_mb: int = 160                  # one object's history larger than this is reported without a tag comparison instead of being read

    # --- imagery_catalog (the NAS pictures; read-only mount) ---
    imagery_root: str = ""                         # the mounted "All locations images" folder (or an ancestor); empty = the feed says it is not configured
    nas_server: str = ""                           # only the *stored* path string (mosaics.mosaic_path), never used to read
    nas_share: str = ""
    nas_unc_prefix: tuple[str, ...] = ()
    annotations_root: str = ""                     # the mounted annotations folder (read-only); empty = the annotations feed says it is not configured
    nightlight_root: str = NIGHTLIGHT_NAS                      # the night-light folder (the one place this service writes products); empty = the nightlight feed says it is not configured
    nightlight_run_at: str = DEFAULT_NIGHTLIGHT_RUN_AT
    nightlight_state_dir: str = DEFAULT_NIGHTLIGHT_STATE_DIR      # auto_pipeline_config.json (switch, daily hour, per-night state, stops, history)
    nightlight_db_seed: str = DEFAULT_NIGHTLIGHT_DB_SEED
    nightlight_db: str = DEFAULT_NIGHTLIGHT_DB      # nightlight.duckdb: nights are registered / looked up there directly
    nightlight_data_dir: str = NIGHTLIGHT_NAS                  # where the NASA download writes (raw/ and preprocessed/ under it); empty = a download can only be a dry run
    nightlight_acquire: bool = False               # the switch for talking to NASA at all (INGEST_NIGHTLIGHT_ACQUIRE=on); off = the feed only catalogues the folder
    nightlight_pipeline: str = DEFAULT_NIGHTLIGHT_PIPELINE

    # --- sentinel (the Sentinel-2 satellite basemap: STAC discovery only, processing is the app's) ---
    sentinel_config_path: str = ""                 # the pipeline config JSON/YAML; empty = the feed says it is not configured
    sentinel_countries_dir: str = ""                # folder with <slug>_aoi.geojson + <slug>_blocks.json
    sentinel_cache_dir: str = ""                    # STAC SQLite cache, shared with the app-side processor
    sentinel_blocks_dir: str = ""                   # finished block markers (block_*.mbtiles + .done_v2), read-only here
    sentinel_stac_url: str = "https://planetarycomputer.microsoft.com/api/stac/v1"
    sentinel_run_at: str = "manual"                 # only when triggered; a "times:..." value schedules it
    sentinel_max_cloud: float = 0.0                 # >0 overrides the config's own cloud limit

    @property
    def overpass_all(self) -> "list[str]":
        """Every Overpass server to try, the main one first."""
        return [self.overpass_url, *[u for u in self.overpass_urls_extra if u != self.overpass_url]]

    def egress_hosts(self) -> frozenset[str]:
        hosts = {urlparse(self.overpass_url).hostname, urlparse(self.osm_api_url).hostname, *(urlparse(u).hostname for u in self.overpass_urls_extra), *self.egress_extra_hosts}
        return frozenset(h.lower() for h in hosts if h)


def _f(e, key: str, default: float) -> float:
    return float(e.get(key, default))


def load_settings(env: "dict[str, str] | None" = None) -> Settings:
    e = os.environ if env is None else env
    return Settings(
        ledger_path=e.get("INGEST_LEDGER_PATH", "/data/ingest/ledger.sqlite"),
        delivery_base_url=e.get("INGEST_DELIVERY_BASE_URL", ""),
        delivery_token=e.get("INGEST_DELIVERY_TOKEN", ""),
        max_attempts=int(e.get("INGEST_MAX_ATTEMPTS", "5")),
        backoff_base_s=_f(e, "INGEST_BACKOFF_BASE_S", 2),
        backoff_max_s=_f(e, "INGEST_BACKOFF_MAX_S", 900),
        control_token=e.get("INGEST_CONTROL_TOKEN", ""),
        overpass_url=e.get("INGEST_OVERPASS_URL", "https://overpass-api.de/api/interpreter"),
        overpass_urls_extra=tuple(u.strip() for u in e.get("INGEST_OVERPASS_URLS", "").split(",") if u.strip()),
        osm_api_url=e.get("INGEST_OSM_API_URL", "https://api.openstreetmap.org/api/0.6"),
        egress_extra_hosts=tuple(h.strip() for h in e.get("INGEST_EGRESS_EXTRA_HOSTS", "").split(",") if h.strip()),
        user_agent=e.get("INGEST_USER_AGENT", "GeoInt-OSM-Monitor/1.0"),
        egress_min_interval_s=_f(e, "INGEST_EGRESS_MIN_INTERVAL_S", 1.0),
        egress_api_interval_s=_f(e, "INGEST_EGRESS_API_INTERVAL_S", 0.4),
        egress_max_response_mb=int(e.get("INGEST_EGRESS_MAX_RESPONSE_MB", "256")),
        osm_run_at=e.get("INGEST_OSM_RUN_AT", "daily:02:30:330"),
        osm_lookback_hours=_f(e, "INGEST_OSM_LOOKBACK_HOURS", 26),
        osm_overlap_hours=_f(e, "INGEST_OSM_OVERLAP_HOURS", 2),
        osm_max_history_calls=int(e.get("INGEST_OSM_MAX_HISTORY_CALLS", "4000")),
        osm_history_max_mb=int(e.get("INGEST_OSM_HISTORY_MAX_MB", "160")),
        imagery_root=e.get("INGEST_IMAGERY_ROOT", ""),
        nas_server=e.get("INGEST_NAS_SERVER", ""),
        nas_share=e.get("INGEST_NAS_SHARE", ""),
        nas_unc_prefix=tuple(p for p in e.get("INGEST_NAS_UNC_PREFIX", "").split("/") if p),
        annotations_root=e.get("INGEST_ANNOTATIONS_ROOT", ""),
        nightlight_root=e.get("INGEST_NIGHTLIGHT_ROOT", NIGHTLIGHT_NAS),
        nightlight_run_at=e.get("INGEST_NIGHTLIGHT_RUN_AT", DEFAULT_NIGHTLIGHT_RUN_AT),
        nightlight_db=e.get("INGEST_NIGHTLIGHT_DB", DEFAULT_NIGHTLIGHT_DB).strip(),
        nightlight_state_dir=e.get("INGEST_NIGHTLIGHT_STATE_DIR", DEFAULT_NIGHTLIGHT_STATE_DIR).strip(),
        nightlight_db_seed=e.get("INGEST_NIGHTLIGHT_DB_SEED", DEFAULT_NIGHTLIGHT_DB_SEED).strip(),
        nightlight_data_dir=e.get("INGEST_NIGHTLIGHT_DATA", NIGHTLIGHT_NAS),
        nightlight_acquire=e.get("INGEST_NIGHTLIGHT_ACQUIRE", "").strip().lower() in ("1", "true", "yes", "on"),
        nightlight_pipeline=(e.get("INGEST_NIGHTLIGHT_PIPELINE") or DEFAULT_NIGHTLIGHT_PIPELINE).strip().lower(),
        sentinel_config_path=e.get("INGEST_SENTINEL_CONFIG", ""),
        sentinel_countries_dir=e.get("INGEST_SENTINEL_COUNTRIES_DIR", ""),
        sentinel_cache_dir=e.get("INGEST_SENTINEL_CACHE_DIR", ""),
        sentinel_blocks_dir=e.get("INGEST_SENTINEL_BLOCKS_DIR", ""),
        sentinel_stac_url=e.get("INGEST_SENTINEL_STAC_URL", "https://planetarycomputer.microsoft.com/api/stac/v1"),
        sentinel_run_at=e.get("INGEST_SENTINEL_RUN_AT", "manual"),
        sentinel_max_cloud=_f(e, "INGEST_SENTINEL_MAX_CLOUD", 0.0),
    )
