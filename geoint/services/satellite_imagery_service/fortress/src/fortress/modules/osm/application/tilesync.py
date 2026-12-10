"""Application service for integrating `osm_liveserver_nas` tile-replication telemetry & diffs into GeoInt OSM Monitor."""
from __future__ import annotations

import re
from typing import Any, Optional

from fortress.modules.osm.domain import areas as dom, borders
from fortress.modules.osm.infrastructure import store, tilesync_client as client

_INTERNAL_TILE_HOST = re.compile(r"^https?://[^/]+:(?:8091|8093)(?=/|$)")


def sanitize_tile_url(raw_url: Optional[str]) -> Optional[str]:
    """Rewrite hardcoded internal TileServer URLs (e.g. http://10.10.180.241:8091/...) to same-origin `/osm-tiles/...`."""
    if not raw_url:
        return None
    text = str(raw_url).strip()
    if text.startswith("/map-viewer"):
        return None
    if _INTERNAL_TILE_HOST.match(text):
        rest = _INTERNAL_TILE_HOST.sub("", text)
        return f"/osm-tiles{rest}" if rest else "/osm-tiles/"
    return text


def _clean_region(r: dict[str, Any]) -> dict[str, Any]:
    return {
        **r,
        "map_url": sanitize_tile_url(r.get("map_url")),
        "xray_url": sanitize_tile_url(r.get("xray_url")),
    }


def status_view() -> dict[str, Any]:
    raw = client.get_status()
    return {**raw, "tileserver_url": sanitize_tile_url(raw.get("tileserver_url"))}


def regions_view() -> dict[str, Any]:
    raw = client.get_regions()
    return {**raw, "regions": [_clean_region(r) for r in (raw.get("regions") or [])]}


def sequences_view(region: str) -> dict[str, Any]:
    if region != "all" and region not in client.VALID_REGION_IDS:
        raise client.TileSyncBadRequest(f"Unknown continent region {region!r}.")
    return client.get_sequences(region)


def changes_view(
    region: str = "asia",
    filename: Optional[str] = None,
    border: Optional[str] = None,
    only_created_by: Optional[str] = None,
    visible_location_ids: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Return continental diff summary + notable features annotated against GeoInt's watched areas/borders."""
    if region != "all" and region not in client.VALID_REGION_IDS:
        raise client.TileSyncBadRequest(f"Unknown continent region {region!r}.")
    raw = client.get_changes(region, filename)
    map_view = dict(raw.get("map_view") or {})
    if map_view:
        map_view["map_url"] = sanitize_tile_url(map_view.get("map_url"))

    watched = store.list_areas(only_created_by=only_created_by, visible_location_ids=visible_location_ids, active_only=True)
    border_code: Optional[str] = None
    if border and border.upper() != "ALL":
        normalized = borders.normalize_border_codes([border])
        border_code = normalized[0] if normalized else None
        watched = [a for a in watched if border_code in (a.get("border_codes") or ())]
    elif border and border.upper() == "ALL":
        watched = [a for a in watched if a.get("border_codes")]

    prepared = []
    for a in watched:
        prep_geom = dom.prep_area(a)
        bb = a.get("bbox")
        has_bbox = isinstance(bb, (list, tuple)) and len(bb) == 4
        # Only spatially match areas with real bounds; dom.point_in_area fails open when bounds are absent.
        if prep_geom is not None or has_bbox:
            prepared.append((a, prep_geom))
    features_out: list[dict[str, Any]] = []
    watched_hits = 0
    for feat in raw.get("changed_features") or []:
        lat = feat.get("lat")
        lon = feat.get("lon")
        matched_names: list[str] = []
        matched_borders: list[str] = []
        if lat is not None and lon is not None:
            for a, prep_geom in prepared:
                if dom.point_in_area(a, lat, lon, prepared=prep_geom):
                    matched_names.append(a["name"])
                    for code in a.get("border_codes") or ():
                        if code not in matched_borders:
                            matched_borders.append(code)
        in_watched = bool(matched_names)
        if in_watched:
            watched_hits += 1
        features_out.append({
            **feat,
            "map_url": sanitize_tile_url(feat.get("map_url")),
            "in_watched_area": in_watched,
            "matched_areas": matched_names,
            "matched_borders": matched_borders,
        })

    return {
        **raw,
        "map_view": map_view,
        "changed_features": features_out,
        "watched_hits": watched_hits,
        "border_filter": border_code,
    }


def logs_view() -> dict[str, Any]:
    return client.get_logs()


def report_csv() -> str:
    return client.get_report_csv()


def run_region(region: str = "all") -> dict[str, Any]:
    return client.start_pipeline(region)


def stop_run() -> dict[str, Any]:
    return client.stop_pipeline()
