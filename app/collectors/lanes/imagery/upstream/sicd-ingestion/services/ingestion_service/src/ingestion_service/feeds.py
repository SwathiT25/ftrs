"""Feed registry: name -> factory. Real sources are plugged in here when they exist; until then they are NotConfigured."""
from __future__ import annotations

import os
from pathlib import Path

from .infrastructure.delivery.http import HttpAreas, HttpJson, HttpSink
from .infrastructure.egress import Egress
from .infrastructure.nightlight import auto_state as nightlight_auto
from .infrastructure.nightlight import laads as jpss_download
from .runner.schedule import parse_schedule
from .workers.osm_overpass import OverpassSource
from .platform.config import Settings
from .platform.errors import NotConfigured
from .runner.feed import Feed
from .workers import annotations, imagery_catalog, nightlight, osm_sync, sentinel_basemap

# What every feed is, in one place: shown by GET /feeds even when the feed is not configured. `options` are the feed's own extras
# (the common ones, quiet / dry_run / hours, are added by runner.options). Add a feed here and in build_feed(); nothing else changes.
FEED_INFO: dict[str, dict] = {
    osm_sync.NAME: {
        "kind": "scraper", "title": "OpenStreetMap monitor",
        "description": "Watches OpenStreetMap for edits inside the areas drawn in the app and hands them to Fortress (rules, alerts, e-mail).",
        "schedule": "daily 02:30 IST (INGEST_OSM_RUN_AT)", "time_limit_s": 6 * 3600,
        "options": {"area_ids": {"type": "str_list", "help": "read only these watched areas (a newly added area loads its own history without re-reading every other area)"}}},
    nightlight.NAME: {
        "kind": "scraper", "title": "Night-light",
        "description": "Checks NASA every hour: downloads new VIIRS granules, processes the nightly rasters onto the NAS and registers them in nightlight.duckdb. The scheduler switch is in the front end (auto-pipeline).",
        "schedule": "every hour on the hour, IST (INGEST_NIGHTLIGHT_RUN_AT); daily trigger 06:00 IST", "options": nightlight.OPTIONS, "time_limit_s": 3 * 3600},
}
FEED_INFO[imagery_catalog.NAME] = {
    "kind": "scanner", "title": "Imagery catalog (NAS)",
    "description": "Reads the NAS (read-only) for pictures the database does not have yet and hands them to Fortress to register. Runs only when triggered.",
    "schedule": "manual (trigger through the API)", "options": imagery_catalog.OPTIONS, "time_limit_s": 4 * 3600}
FEED_INFO[annotations.NAME] = {
    "kind": "scanner", "title": "Change annotations (NAS)",
    "description": "Reads the change annotations (zips / folders on the NAS, read-only) for pairs whose pictures are already in the database, and hands the shapes to Fortress.",
    "schedule": "manual (trigger through the API)", "options": annotations.OPTIONS, "time_limit_s": 6 * 3600}
FEED_INFO[sentinel_basemap.NAME] = {
    "kind": "scraper", "title": "Satellite basemap (Sentinel-2 STAC)",
    "description": "The internet-facing half of the Sentinel-2 basemap: searches Planetary Computer for the scenes of every pending block and caches them for the app-side processor. Runs only when triggered unless INGEST_SENTINEL_RUN_AT is set.",
    "schedule": "manual (INGEST_SENTINEL_RUN_AT)", "options": sentinel_basemap.OPTIONS, "time_limit_s": 6 * 3600}
FEED_NAMES = tuple(FEED_INFO)


def _build(name: str, s: Settings) -> Feed:
    if name == osm_sync.NAME:
        osm_base = os.environ.get("INGEST_OSM_DELIVERY_BASE_URL") or s.delivery_base_url
        egress = Egress(s.egress_hosts(), s.user_agent, s.egress_min_interval_s, s.egress_max_response_mb * 1024 * 1024, host_intervals={"api.openstreetmap.org": s.egress_api_interval_s})
        return osm_sync.OsmSyncFeed(
            HttpAreas(osm_base, "/internal/v1/osm/watch-areas", s.delivery_token),
            OverpassSource(egress, s.overpass_all, s.osm_api_url, s.osm_max_history_calls, s.osm_history_max_mb * 1024 * 1024),
            events_sink=HttpSink(osm_base, "/internal/v1/ingest/osm-events", s.delivery_token, timeout=90.0),
            status_sink=HttpSink(osm_base, "/internal/v1/ingest/osm-status", s.delivery_token, timeout=60.0),
            lookback_hours=s.osm_lookback_hours, overlap_hours=s.osm_overlap_hours,
            attempts=s.max_attempts, base=s.backoff_base_s, cap=s.backoff_max_s, schedule=parse_schedule(s.osm_run_at))
    if name == nightlight.NAME:
        if not s.nightlight_root:
            raise NotConfigured("INGEST_NIGHTLIGHT_ROOT is not set: the night-light folder is not mounted into this container")
        pipe = jpss_download.normalize_pipeline(s.nightlight_pipeline)
        nl_owner = os.environ.get("INGEST_NIGHTLIGHT_DELIVERY_BASE_URL", "").strip()          # GeoInt's night-light owner (backend-nl): also gets every night; empty = the database alone
        nightlight_auto.ensure_db(s.nightlight_db, s.nightlight_db_seed or None)          # the service's own nightlight.duckdb (created / seeded once)
        return nightlight.NightLightFeed(
            nightlight.NightScanner(s.nightlight_root),
            nightlight.OwnerAndDuckKnownNights(nightlight.DuckDbKnownNights(s.nightlight_db), HttpJson(nl_owner, "/internal/v1/nightlight/known-nights", s.delivery_token)) if nl_owner else nightlight.DuckDbKnownNights(s.nightlight_db),
            nightlight.DuckDbAndOwnerSink(nightlight.DuckDbNightSink(s.nightlight_db, s.nightlight_root), HttpSink(nl_owner, "/internal/v1/ingest/nightlight", s.delivery_token), nightlight.DuckDbKnownNights(s.nightlight_db)) if nl_owner else nightlight.DuckDbNightSink(s.nightlight_db, s.nightlight_root),
            source=jpss_download.make_source(pipe, dict(os.environ)) if s.nightlight_acquire else nightlight.NoSource(),          # NASA is reachable only when INGEST_NIGHTLIGHT_ACQUIRE is on
            data_dir=s.nightlight_data_dir or None,
            pipeline=pipe,
            state_dir=s.nightlight_state_dir, gated=True,                      # the scheduler switch (auto_pipeline_config.json) decides whether a scheduled run acts
            attempts=s.max_attempts, base=s.backoff_base_s, cap=s.backoff_max_s, schedule=parse_schedule(s.nightlight_run_at))

    if name == sentinel_basemap.NAME:
        missing = [var for var, val in (("INGEST_SENTINEL_CONFIG", s.sentinel_config_path), ("INGEST_SENTINEL_COUNTRIES_DIR", s.sentinel_countries_dir),
                                       ("INGEST_SENTINEL_CACHE_DIR", s.sentinel_cache_dir), ("INGEST_SENTINEL_BLOCKS_DIR", s.sentinel_blocks_dir)) if not val]
        if missing:
            raise NotConfigured(f"{', '.join(missing)} not set: the satellite basemap folders are not mounted into this container")
        return sentinel_basemap.SentinelBasemapFeed(
            config_path=s.sentinel_config_path,
            countries_dir=Path(s.sentinel_countries_dir),
            cache_dir=Path(s.sentinel_cache_dir),
            blocks_dir=Path(s.sentinel_blocks_dir),
            stac_url=s.sentinel_stac_url,
            max_cloud=s.sentinel_max_cloud or None,
            schedule=parse_schedule(s.sentinel_run_at))
    if name == imagery_catalog.NAME:
        if not s.imagery_root:
            raise NotConfigured("INGEST_IMAGERY_ROOT is not set: the NAS pictures are not mounted into this container")
        return imagery_catalog.ImageryCatalogFeed(
            imagery_catalog.NasScanner(s.imagery_root, s.nas_server, s.nas_share, s.nas_unc_prefix),
            HttpJson(s.delivery_base_url, "/internal/v1/imagery/known-mosaics", s.delivery_token),
            HttpSink(s.delivery_base_url, "/internal/v1/ingest/mosaics", s.delivery_token),
            attempts=s.max_attempts, base=s.backoff_base_s, cap=s.backoff_max_s)
    if name == annotations.NAME:
        if not s.annotations_root:
            raise NotConfigured("INGEST_ANNOTATIONS_ROOT is not set: the annotations are not mounted into this container")
        return annotations.AnnotationsFeed(
            annotations.AnnotationScanner(s.annotations_root),
            HttpJson(s.delivery_base_url, "/internal/v1/imagery/known-mosaics", s.delivery_token),
            HttpJson(s.delivery_base_url, "/internal/v1/imagery/known-annotations", s.delivery_token),
            HttpSink(s.delivery_base_url, "/internal/v1/ingest/annotations", s.delivery_token),
            attempts=s.max_attempts, base=s.backoff_base_s, cap=s.backoff_max_s)
    raise KeyError(f"unknown feed {name!r}; known: {', '.join(FEED_NAMES)}")


def build_feed(name: str, s: Settings) -> Feed:
    feed = _build(name, s)
    feed.time_limit_s = FEED_INFO[name]["time_limit_s"]          # type: ignore[attr-defined]  (a run that outlives it is stopped and reported failed)
    return feed


def sinks_of(name: str, s: Settings) -> "dict[str, object]":
    """Ledger feed key -> sink, so a dead-lettered unit can be sent again (`osm_sync` also delivers under `osm_sync:status`)."""
    feed = build_feed(name, s)
    return feed.sinks() if hasattr(feed, "sinks") else {}


def safe_build(name: str, s: Settings):
    """Build a feed, or return the NotConfigured reason (the service still starts and reports it on /health)."""
    try:
        return build_feed(name, s), None
    except NotConfigured as exc:
        return None, str(exc)
