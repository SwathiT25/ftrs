"""Fortress add-on `osm`: OpenStreetMap changes inside watched AREAS (geofences drawn or uploaded in the app, or an OSM relation).

The internet-facing collector is `ingestion_service` (workers/osm_sync, Overpass). It reads the areas from `api/internal.py` and hands every edited
version back to it. This package owns what the customer cares about: the areas, the rules (sensitive tags, displacement, bulk edits), the stored
changes, the in-app alerts and the e-mail. It never touches the internet itself.

Layers: domain/ (pure rules and shape checks) - infrastructure/ (tables) - application/ (ingest, alerts, queries) - api/ (user routes + internal ingest).

Planned extension: docs/OSM_GEOCODING_SEARCH_PLAN.md (OSM Monitor `2 · Time range & search` integration with offline `gazatteer.duckdb`, modeled after `geoint.modules.osm.geocoding`).
"""
