"""LAADS dry-run planning with local-solar midnight handling."""

from __future__ import annotations

import shutil
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import requests

from .catalog import CatalogClient, CatalogError
from .cmr import CMRClient, granule_center_longitude, granule_data_links, granule_time
from .time_window import night_id


def parse_time(record: dict[str, Any]) -> datetime | None:
    for key in ("startTime", "start_time", "time_start", "beginningDateTime", "time"):
        value = record.get(key)
        if not value:
            continue
        text = str(value).replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(text)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def record_name(record: dict[str, Any]) -> str:
    for key in ("name", "fileName", "filename", "id", "path"):
        if record.get(key):
            return str(record[key])
    return ""


def record_size(record: dict[str, Any]) -> int | None:
    for key in ("size", "fileSize", "file_size", "bytes"):
        try:
            if record.get(key) is not None:
                return int(record[key])
        except (TypeError, ValueError):
            pass
    return None


def bbox_region(bbox: list[float]) -> str:
    west, south, east, north = bbox
    return f"[BBOX]W{west} N{north} E{east} S{south}"


def nights(start: date, end: date) -> list[date]:
    return [start + timedelta(days=offset) for offset in range((end - start).days + 1)]


def selected_nights(config: dict[str, Any], start: date, end: date) -> list[date]:
    values = config.get("selected_dates")
    if values:
        return [date.fromisoformat(str(value)) for value in values]
    return nights(start, end)


def _support_period_matches(cadence: str, when: datetime, start: date, end: date, selected: set[date] | None = None) -> bool:
    """Return whether a supporting granule belongs to the selected date range."""
    observed = when.date()
    if cadence == "daily":
        return observed in selected if selected else start <= observed <= end
    if cadence == "monthly":
        if selected:
            return (observed.year, observed.month) in {(value.year, value.month) for value in selected}
        return (start.year, start.month) <= (observed.year, observed.month) <= (end.year, end.month)
    if cadence == "annual":
        if selected:
            return observed.year in {value.year for value in selected}
        return start.year <= observed.year <= end.year
    return start <= observed <= end


def _support_relative_path(family: str, short_name: str, filename: str) -> str:
    """Keep optional products separate from the core JPSS raw tree on the NAS."""
    return f"supporting/{family}/{short_name}/{filename}"


def _reference_bbox(config: dict[str, Any]) -> tuple[float, float, float, float]:
    values = config.get("supporting_reference_bbox") or [65.7, 4.9, 99.9, 38.8]
    if len(values) != 4:
        raise ValueError("supporting_reference_bbox must contain west, south, east, north")
    west, south, east, north = (float(value) for value in values)
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise ValueError("supporting_reference_bbox is invalid")
    return west, south, east, north


def _tile_code(latitude: int, longitude: int) -> str:
    lat_code = f"N{latitude:02d}" if latitude >= 0 else f"S{abs(latitude):02d}"
    lon_code = f"E{longitude:03d}" if longitude >= 0 else f"W{abs(longitude):03d}"
    return f"{lat_code}{lon_code}"


def _supporting_reference_rows(config: dict[str, Any], project_root: Path, start: date) -> list[dict[str, Any]]:
    """Build public reference-layer rows for the optional supporting bundle.

    These sources do not use the NASA token.  They are intentionally kept as
    explicit download rows with their own provider and path so the manifest
    says exactly which non-NASA references were requested.
    """
    west, south, east, north = _reference_bbox(config)
    timestamp = datetime.combine(start, time.min, tzinfo=timezone.utc).isoformat()
    rows: list[dict[str, Any]] = []

    def add(product: str, provider: str, url: str, relative_path: str, note: str = "") -> None:
        rows.append(
            {
                "night_id": start.isoformat(),
                "satellite": "REFERENCE",
                "role": "ground_reference",
                "family": "ground_reference",
                "provider": provider,
                "product": product,
                "granule_id": product,
                "start_time_utc": timestamp,
                "granule_size_mb": None,
                "download_url": url,
                "relative_path": relative_path,
                "local_path": str(project_root / "data/raw" / relative_path),
                "already_present": (project_root / "data/raw" / relative_path).exists(),
                "requires_token": False,
                "source_note": note,
                "status": "planned",
            }
        )

    # India district boundaries: discover the current geoBoundaries URL so a
    # stale GitHub commit is not embedded in the downloader.
    try:
        metadata = requests.get(
            "https://www.geoboundaries.org/api/current/gbOpen/IND/ADM2/",
            timeout=30,
        ).json()
        district_url = str(metadata.get("gjDownloadURL", "")).strip()
        if district_url:
            add(
                "IND_ADM2_DISTRICTS",
                "geoBoundaries",
                district_url,
                "supporting/ground_reference/administrative/india_districts.geojson",
                "India district boundaries; geoBoundaries gbOpen ADM2.",
            )
    except (requests.RequestException, ValueError, TypeError):
        pass

    add(
        "NATURAL_EARTH_PORTS",
        "Natural Earth",
        "https://naturalearth.s3.amazonaws.com/10m_cultural/ne_10m_ports.zip",
        "supporting/ground_reference/ports/ne_10m_ports.zip",
        "Global port point reference; use OSM port polygons below for area boundaries.",
    )

    # Public OSM geometry for industrial and port areas.  The configured
    # reference bbox defaults to India, preventing an accidental world-wide
    # Overpass request when the NASA swath bbox is broad.
    osm_query = f"[out:json][timeout:300];(way[\"landuse\"=\"industrial\"]({south},{west},{north},{east});relation[\"landuse\"=\"industrial\"]({south},{west},{north},{east}););out body geom;"
    add(
        "OSM_INDUSTRIAL_AREAS",
        "OpenStreetMap Overpass",
        "https://overpass-api.de/api/interpreter?" + urlencode({"data": osm_query}),
        "supporting/ground_reference/industrial/osm_industrial_areas.json",
        "OpenStreetMap industrial polygons in the supporting reference bbox.",
    )
    port_query = f"[out:json][timeout:300];(way[\"landuse\"=\"port\"]({south},{west},{north},{east});relation[\"landuse\"=\"port\"]({south},{west},{north},{east});way[\"harbour\"]({south},{west},{north},{east});relation[\"harbour\"]({south},{west},{north},{east}););out body geom;"
    add(
        "OSM_PORT_AREAS",
        "OpenStreetMap Overpass",
        "https://overpass-api.de/api/interpreter?" + urlencode({"data": port_query}),
        "supporting/ground_reference/ports/osm_port_areas.json",
        "OpenStreetMap port/harbour polygons in the supporting reference bbox.",
    )

    # ESA WorldCover uses 3x3-degree tiles.  The explicit tile list keeps the
    # download scoped to the reference region instead of syncing the globe.
    lon_start = int(west // 3) * 3
    lon_end = int((east - 1e-9) // 3) * 3
    lat_start = int(south // 3) * 3
    lat_end = int((north - 1e-9) // 3) * 3
    for latitude in range(lat_start, lat_end + 1, 3):
        for longitude in range(lon_start, lon_end + 1, 3):
            tile = _tile_code(latitude, longitude)
            filename = f"ESA_WorldCover_10m_2021_v200_{tile}_Map.tif"
            url = f"https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/{filename}"
            # WorldCover publishes land tiles only.  Skip known ocean tiles
            # (404) during planning so the downloader does not repeatedly
            # pause on files that cannot exist.  A transient response keeps
            # the tile in the plan and lets the downloader retry it.
            try:
                response = requests.head(url, timeout=30, allow_redirects=True)
                if response.status_code == 404:
                    continue
            except requests.RequestException:
                pass
            add(
                f"ESA_WORLDCOVER_2021_{tile}",
                "ESA WorldCover",
                url,
                f"supporting/ground_reference/worldcover/2021/{filename}",
                "ESA WorldCover 2021 v200 10 m land-cover tile.",
            )

    # GHSL's 30 arc-second WGS84 rasters are compact global reference layers.
    # Keep both total and non-residential built-up surfaces for the two latest
    # five-year epochs relevant to the project's continuity checks.
    for epoch in (2020, 2025):
        for family, bucket in (("GHS_BUILT_S", "ghs-built-s"), ("GHS_BUILT_S_NRES", "ghs-built-s-nres")):
            filename = f"{family}_E{epoch}_GLOBE_R2023A_4326_30ss_V1_0.tif"
            add(
                f"{family}_{epoch}",
                "GHSL",
                f"https://jrc-ghsl.s3.eu-central-1.amazonaws.com/{bucket}/r2023a/4326/30asec/{epoch}/{filename}",
                f"supporting/ground_reference/ghsl/{filename}",
                "GHSL R2023A built-up surface at 30 arc-second WGS84 resolution.",
            )
    return rows


def plan_download(config: dict[str, Any], products: dict[str, Any], client: CatalogClient) -> dict[str, Any]:
    bbox = [float(value) for value in config["region_bbox"]]
    start = date.fromisoformat(config["dates"]["start"])
    end = date.fromisoformat(config["dates"]["end"])
    project_root = Path(config["project_root"])
    free_bytes = shutil.disk_usage(project_root).free
    plan_rows: list[dict[str, Any]] = []
    for satellite in config["satellites"]:
        satellite_info = products["satellites"].get(satellite, {})
        for role, entries in satellite_info.get("products", {}).items():
            for entry in entries:
                archives = entry.get("archive_sets", [])
                if not archives:
                    continue
                for night in nights(start, end):
                    # Expand one UTC day on either side because the local window crosses midnight.
                    temporal_start = night - timedelta(days=1)
                    temporal_end = night + timedelta(days=1)
                    params = {
                        "products": entry["short_name"],
                        "archiveSets": ",".join(archives),
                        "temporalRanges": f"{temporal_start.isoformat()}..{temporal_end.isoformat()}",
                        "regions": bbox_region(bbox),
                    }
                    details = client.get_json("content/details", params)
                    for record in _records(details):
                        when = parse_time(record)
                        if when is None:
                            plan_rows.append({"night_id": "unknown", "satellite": satellite, "product": entry["short_name"], "granule_id": record_name(record), "status": "INCOMPLETE_MISSING_TIME"})
                            continue
                        assigned = night_id(
                            when,
                            config["night_window_local"]["start"],
                            config["night_window_local"]["end"],
                            longitude=(bbox[0] + bbox[2]) / 2,
                            utc_offset_hours=None if config.get("time_mode") == "local_solar" else float(config["utc_offset_hours"]),
                        )
                        if assigned != night.isoformat():
                            continue
                        name = record_name(record)
                        local_path = project_root / "data/raw" / satellite / when.strftime("%Y-%j") / name
                        plan_rows.append({
                            "night_id": assigned,
                            "satellite": satellite,
                            "product": entry["short_name"],
                            "variant": entry.get("variant"),
                            "version": entry.get("version"),
                            "granule_id": name,
                            "start_time_utc": when.isoformat(),
                            "size_bytes": record_size(record),
                            "local_path": str(local_path),
                            "already_present": local_path.exists(),
                            "status": "planned",
                        })
    return {
        "status": "PLAN_COMPLETE",
        "region_bbox": bbox,
        "dates": {"start": start.isoformat(), "end": end.isoformat()},
        "free_disk_bytes": free_bytes,
        "planned_files": len(plan_rows),
        "rows": plan_rows,
    }


def _records(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if isinstance(value, dict):
        for key in ("content", "items", "results", "data", "entries"):
            if key in value:
                found = _records(value[key])
                if found:
                    return found
        return [value]
    return []


def plan_download_cmr(config: dict[str, Any], products: dict[str, Any], client: CMRClient | None = None) -> dict[str, Any]:
    """Build a dry-run plan through the reachable CMR/LAADS provider path."""
    bbox = [float(value) for value in config["region_bbox"]]
    start = date.fromisoformat(config["dates"]["start"])
    end = date.fromisoformat(config["dates"]["end"])
    project_root = Path(config["project_root"])
    cmr = client or CMRClient()
    free_bytes = shutil.disk_usage(project_root).free
    plan_rows: list[dict[str, Any]] = []
    seen_files: set[str] = set()
    bbox_center = (bbox[0] + bbox[2]) / 2.0
    selected = {date.fromisoformat(str(value)) for value in config.get("selected_dates", [])} if config.get("selected_dates") else None
    planning_nights = selected_nights(config, start, end)

    for satellite in config["satellites"]:
        satellite_info = products["satellites"].get(satellite, {})
        for role, entries in satellite_info.get("products", {}).items():
            for product in entries:
                short_name = str(product["short_name"])
                for night in planning_nights:
                    temporal_start = datetime.combine(night - timedelta(days=1), time.min)
                    temporal_end = datetime.combine(night + timedelta(days=1), time.max)
                    records = cmr.granules(short_name, temporal_start, temporal_end, bbox)
                    for record in records:
                        when = granule_time(record)
                        if when is None:
                            continue
                        longitude, longitude_source = granule_center_longitude(record, bbox_center)
                        assigned = night_id(
                            when,
                            config["night_window_local"]["start"],
                            config["night_window_local"]["end"],
                            longitude=longitude,
                            utc_offset_hours=(
                                None
                                if config.get("time_mode") == "local_solar"
                                else float(config["utc_offset_hours"])
                            ),
                        )
                        if assigned != night.isoformat():
                            continue
                        for link in granule_data_links(record, short_name):
                            filename = link["filename"]
                            if filename in seen_files:
                                continue
                            seen_files.add(filename)
                            local_path = project_root / "data/raw" / satellite / when.strftime("%Y-%j") / filename
                            plan_rows.append(
                                {
                                    "night_id": assigned,
                                    "satellite": satellite,
                                    "role": role,
                                    "product": short_name,
                                    "variant": product.get("variant"),
                                    "version": product.get("version"),
                                    "granule_id": record.get("id") or record.get("title") or filename,
                                    "granule_title": record.get("title"),
                                    "start_time_utc": when.isoformat(),
                                    "end_time_utc": record.get("time_end"),
                                    "granule_size_mb": record.get("granule_size"),
                                    "download_url": link["url"],
                                    "local_path": str(local_path),
                                    "already_present": local_path.exists(),
                                    "longitude_used": longitude,
                                    "longitude_source": longitude_source,
                                    "status": "planned",
                                }
                            )

    # Supporting products use their own cadence/date semantics.  Daily Black
    # Marble and fire granules are associated with calendar dates, while the
    # monthly and annual Black Marble composites are selected by their period.
    # They are stored below the same configured destination, under a separate
    # `supporting/` tree, so existing NOAA21 files are not moved or replaced.
    supporting_product_count = 0
    for family_key, family_info in products.get("supporting", {}).items():
        for product in family_info.get("products", []):
            short_name = str(product["short_name"])
            cadence = str(product.get("cadence", "daily"))
            provider = str(product.get("provider", "LAADS"))
            temporal_start = datetime.combine(start - timedelta(days=2), time.min)
            temporal_end = datetime.combine(end + timedelta(days=2), time.max)
            # Daily Black Marble CMR records often have no spatial boxes even
            # though the filenames identify their global tile.  Query those
            # collections without a bbox so they are not silently omitted.
            query_bbox = None if family_info.get("family") == "black_marble" and cadence == "daily" else bbox
            records = cmr.granules(short_name, temporal_start, temporal_end, query_bbox, provider=provider)
            for record in records:
                when = granule_time(record)
                if when is None or not _support_period_matches(cadence, when, start, end, selected):
                    continue
                for link in granule_data_links(record, short_name):
                    filename = link["filename"]
                    if filename in seen_files:
                        continue
                    seen_files.add(filename)
                    relative_path = _support_relative_path(str(product.get("family", family_info.get("family", "supporting"))), short_name, filename)
                    local_path = project_root / "data/raw" / relative_path
                    plan_rows.append(
                        {
                            "night_id": when.date().isoformat(),
                            "satellite": str(product.get("satellite", family_info.get("satellite", "SUPPORTING"))),
                            "role": str(product.get("family", family_info.get("family", "supporting"))),
                            "family": str(product.get("family", family_info.get("family", "supporting"))),
                            "provider": provider,
                            "product": short_name,
                            "variant": "standard",
                            "version": product.get("version"),
                            "granule_id": record.get("id") or record.get("title") or filename,
                            "granule_title": record.get("title"),
                            "start_time_utc": when.isoformat(),
                            "end_time_utc": record.get("time_end"),
                            "granule_size_mb": record.get("granule_size"),
                            "download_url": link["url"],
                            "relative_path": relative_path,
                            "local_path": str(local_path),
                            "already_present": local_path.exists(),
                            "requires_token": True,
                            "cadence": cadence,
                            "status": "planned",
                        }
                    )
                    supporting_product_count += 1
    reference_rows = _supporting_reference_rows(config, project_root, start) if products.get("supporting") else []
    plan_rows.extend(reference_rows)
    external_sources = [dict(source) for source in products.get("external_sources", [])]
    for source in external_sources:
        if source.get("id") == "ground_reference_layers" and reference_rows:
            source["status"] = "PLANNED"
            source["note"] = f"{len(reference_rows)} public reference files added to the plan."
    return {
        "status": "PLAN_COMPLETE",
        "catalogue_source": "NASA CMR (LAADS + LP DAAC) with public reference sources" if products.get("supporting") else "NASA CMR provider LAADS",
        "region_bbox": bbox,
        "dates": {"start": start.isoformat(), "end": end.isoformat()},
        "selected_dates": [value.isoformat() for value in planning_nights] if config.get("selected_dates") else None,
        "free_disk_bytes": free_bytes,
        "planned_files": len(plan_rows),
        "supporting_planned_files": supporting_product_count + len(reference_rows),
        "reference_planned_files": len(reference_rows),
        "external_sources": external_sources,
        "rows": plan_rows,
    }
