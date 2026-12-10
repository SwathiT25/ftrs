"""Country-wide persistent STAC catalog cache + Shapely STRtree spatial index.

Copied from GeoLibre satellite_tiles `crawler/stac_client.py` (the STAC discovery half of the
satellite basemap). Only the STAC endpoint became a constructor argument, so the collector can
point it at a mirror or a test double; the cache format is unchanged, so the app-side processor
reads the same SQLite file it always has.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Optional

import pystac
from pystac_client import Client
from shapely.geometry import shape
from shapely.strtree import STRtree

STAC_URL = "https://planetarycomputer.microsoft.com/api/stac/v1"
REQUIRED_ASSETS = ("SCL", "B04", "B03", "B02")


def _strip_sas(href: str) -> str:
    return href.split("?", 1)[0]


def _serialize_feature_slim(feat: dict[str, Any]) -> dict[str, Any]:
    assets = {}
    raw_assets = feat.get("assets") or {}
    for band in REQUIRED_ASSETS:
        if band in raw_assets:
            a = raw_assets[band]
            assets[band] = {
                "href": _strip_sas(a.get("href", "")),
                "type": a.get("type"),
                "roles": a.get("roles") or [],
                "extra_fields": {k: v for k, v in a.items() if k not in ("href", "type", "roles")},
            }
    raw_props = feat.get("properties") or {}
    return {
        "type": "Feature",
        "stac_version": pystac.get_stac_version(),
        "id": feat["id"],
        "geometry": feat.get("geometry"),
        "bbox": list(feat["bbox"]) if feat.get("bbox") else None,
        "properties": {
            "datetime": raw_props.get("datetime"),
            "eo:cloud_cover": raw_props.get("eo:cloud_cover", 100.0),
            "s2:nodata_pixel_percentage": raw_props.get("s2:nodata_pixel_percentage", 0.0),
            "s2:mgrs_tile": raw_props.get("s2:mgrs_tile", "UNKNOWN"),
            "sat:relative_orbit": raw_props.get("sat:relative_orbit", "UNKNOWN"),
            "proj:epsg": raw_props.get("proj:epsg"),
        },
        "assets": assets,
        "collection": feat.get("collection", "sentinel-2-l2a"),
    }


def _serialize_item_slim(item: pystac.Item) -> dict[str, Any]:
    assets = {}
    for band in REQUIRED_ASSETS:
        if band in item.assets:
            a = item.assets[band]
            assets[band] = {
                "href": _strip_sas(a.href),
                "type": a.media_type,
                "roles": a.roles or [],
                "extra_fields": a.extra_fields or {},
            }
    return {
        "type": "Feature",
        "stac_version": pystac.get_stac_version(),
        "id": item.id,
        "geometry": item.geometry,
        "bbox": list(item.bbox) if item.bbox else None,
        "properties": {
            "datetime": item.properties.get("datetime"),
            "eo:cloud_cover": item.properties.get("eo:cloud_cover", 100.0),
            "s2:nodata_pixel_percentage": item.properties.get("s2:nodata_pixel_percentage", 0.0),
            "s2:mgrs_tile": item.properties.get("s2:mgrs_tile", "UNKNOWN"),
            "sat:relative_orbit": item.properties.get("sat:relative_orbit", "UNKNOWN"),
            "proj:epsg": item.properties.get("proj:epsg"),
        },
        "assets": assets,
        "collection": item.collection_id,
    }


def select_scenes_by_orbit(items: list[pystac.Item], max_per_orbit: int = 2) -> list[pystac.Item]:
    by_mgrs_orbit: dict[tuple[Any, Any], list[pystac.Item]] = {}
    for it in items:
        mgrs = it.properties.get("s2:mgrs_tile", "UNKNOWN")
        orbit = it.properties.get("sat:relative_orbit", "UNKNOWN")
        by_mgrs_orbit.setdefault((mgrs, orbit), []).append(it)

    selected: list[pystac.Item] = []
    for (_mgrs, _orbit), scene_list in sorted(by_mgrs_orbit.items()):
        scene_list.sort(
            key=lambda it: float(it.properties.get("eo:cloud_cover", 100.0))
            + float(it.properties.get("s2:nodata_pixel_percentage", 0.0))
        )
        selected.extend(scene_list[:max_per_orbit])
    return selected


class CountrySTACIndex:
    """Persistent SQLite STAC cache per country with Shapely STRtree spatial queries."""

    def __init__(self, country_slug: str, cache_dir: Path, ttl_hours: float = 24.0, stac_url: str = STAC_URL):
        self.country_slug = country_slug
        self.stac_url = stac_url
        self.db_path = Path(cache_dir) / "stac" / f"{country_slug}_stac.sqlite"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.ttl_seconds = ttl_hours * 3600.0
        self._trees: dict[str, tuple[STRtree, list[pystac.Item], list[Any]]] = {}
        self.stac_api_calls = 0
        self.stac_cache_hits = 0
        self._init_db()

    def _init_db(self) -> None:
        con = sqlite3.connect(self.db_path, timeout=60)
        con.execute("PRAGMA journal_mode = WAL;")
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS stac_meta (
                year_label TEXT PRIMARY KEY,
                fetched_at REAL NOT NULL,
                item_count INTEGER NOT NULL
            );
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS stac_items (
                year_label TEXT NOT NULL,
                item_id TEXT NOT NULL,
                cloud_cover REAL NOT NULL,
                nodata_pct REAL NOT NULL,
                mgrs_tile TEXT,
                rel_orbit TEXT,
                item_json TEXT NOT NULL,
                PRIMARY KEY (year_label, item_id)
            );
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS stac_block_meta (
                block_id TEXT NOT NULL,
                year_label TEXT NOT NULL,
                fetched_at REAL NOT NULL,
                item_count INTEGER NOT NULL,
                PRIMARY KEY (block_id, year_label)
            );
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS stac_block_items (
                block_id TEXT NOT NULL,
                year_label TEXT NOT NULL,
                item_id TEXT NOT NULL,
                item_json TEXT NOT NULL,
                PRIMARY KEY (block_id, year_label, item_id)
            );
            """
        )
        con.commit()
        con.close()

    def ensure_year_loaded(
        self,
        year_label: str,
        date_range: str,
        country_bounds: tuple[float, float, float, float],
        max_cloud_cover: float = 10.0,
    ) -> None:
        if year_label in self._trees:
            self.stac_cache_hits += 1
            return

        con = sqlite3.connect(self.db_path, timeout=60)
        row = con.execute("SELECT fetched_at FROM stac_meta WHERE year_label = ?;", (year_label,)).fetchone()
        now = time.time()

        if row and (now - float(row[0])) < self.ttl_seconds:
            rows = con.execute("SELECT item_json FROM stac_items WHERE year_label = ?;", (year_label,)).fetchall()
            con.close()
            items = [pystac.Item.from_dict(json.loads(r[0])) for r in rows]
            self.stac_cache_hits += 1
            print(f"[STAC] {self.country_slug} {year_label}: loaded {len(items)} cached scenes", flush=True)
            self._build_tree(year_label, items)
            return

        # Fetch country-wide STAC catalog once for this year with pagination & retries
        t_stac = time.time()
        print(f"[STAC] {self.country_slug} {year_label}: querying Planetary Computer (cloud < {max_cloud_cover:g}%)...", flush=True)
        catalog = Client.open(self.stac_url)
        raw_features: list[dict[str, Any]] = []
        fields_spec = {
            "include": [
                "id", "geometry", "bbox", "collection",
                "properties.datetime", "properties.eo:cloud_cover",
                "properties.s2:nodata_pixel_percentage", "properties.s2:mgrs_tile",
                "properties.sat:relative_orbit", "properties.proj:epsg",
                "assets.SCL", "assets.B04", "assets.B03", "assets.B02",
            ]
        }
        for attempt in range(4):
            try:
                raw_features = []
                search = catalog.search(
                    collections=["sentinel-2-l2a"],
                    bbox=list(country_bounds),
                    datetime=date_range,
                    query={"eo:cloud_cover": {"lt": max_cloud_cover}},
                    limit=1000,
                    fields=fields_spec,
                )
                self.stac_api_calls += 1
                for page_idx, page in enumerate(search.pages_as_dicts(), start=1):
                    feats = page.get("features") or []
                    raw_features.extend(feats)
                    if page_idx == 1 or page_idx % 5 == 0:
                        print(
                            f"[STAC] {self.country_slug} {year_label}: page {page_idx} ({len(raw_features)} scenes)...",
                            flush=True,
                        )
                break
            except Exception as exc:
                print(
                    f"[STAC] {self.country_slug} {year_label}: attempt {attempt + 1}/4 failed ({exc!r})",
                    flush=True,
                )
                if attempt == 3:
                    con.close()
                    raise
                time.sleep(2.0 * (attempt + 1))

        con.execute("DELETE FROM stac_items WHERE year_label = ?;", (year_label,))
        records = []
        slim_items = []
        for feat in raw_features:
            slim = _serialize_feature_slim(feat)
            slim_items.append(pystac.Item.from_dict(slim))
            props = slim["properties"]
            records.append((
                year_label,
                slim["id"],
                float(props["eo:cloud_cover"]),
                float(props["s2:nodata_pixel_percentage"]),
                str(props["s2:mgrs_tile"]),
                str(props["sat:relative_orbit"]),
                json.dumps(slim),
            ))
        if records:
            con.executemany("INSERT OR REPLACE INTO stac_items VALUES (?, ?, ?, ?, ?, ?, ?);", records)
        con.execute(
            "INSERT OR REPLACE INTO stac_meta VALUES (?, ?, ?);",
            (year_label, now, len(records)),
        )
        con.commit()
        con.close()
        print(
            f"[STAC] {self.country_slug} {year_label}: cached {len(records)} scenes in {time.time() - t_stac:.1f}s",
            flush=True,
        )
        self._build_tree(year_label, slim_items)

    def ensure_block_loaded(
        self,
        block_id: str,
        year_label: str,
        date_range: str,
        block_bounds: tuple[float, float, float, float],
        max_cloud_cover: float = 5.0,
    ) -> None:
        """Fetch and cache STAC scenes for a single Level-8 block and year on demand."""
        key = f"{block_id}:{year_label}"
        if key in self._trees:
            self.stac_cache_hits += 1
            return

        con = sqlite3.connect(self.db_path, timeout=60)
        row = con.execute(
            "SELECT fetched_at FROM stac_block_meta WHERE block_id = ? AND year_label = ?;",
            (block_id, year_label),
        ).fetchone()
        now = time.time()

        if row and (now - float(row[0])) < self.ttl_seconds:
            rows = con.execute(
                "SELECT item_json FROM stac_block_items WHERE block_id = ? AND year_label = ?;",
                (block_id, year_label),
            ).fetchall()
            con.close()
            items = [pystac.Item.from_dict(json.loads(r[0])) for r in rows]
            self.stac_cache_hits += 1
            self._build_tree(key, items)
            return

        catalog = Client.open(self.stac_url)
        raw_features: list[dict[str, Any]] = []
        fields_spec = {
            "include": [
                "id", "geometry", "bbox", "collection",
                "properties.datetime", "properties.eo:cloud_cover",
                "properties.s2:nodata_pixel_percentage", "properties.s2:mgrs_tile",
                "properties.sat:relative_orbit", "properties.proj:epsg",
                "assets.SCL", "assets.B04", "assets.B03", "assets.B02",
            ]
        }
        for attempt in range(4):
            try:
                raw_features = []
                search = catalog.search(
                    collections=["sentinel-2-l2a"],
                    bbox=list(block_bounds),
                    datetime=date_range,
                    query={"eo:cloud_cover": {"lt": max_cloud_cover}},
                    limit=500,
                    fields=fields_spec,
                )
                self.stac_api_calls += 1
                for page in search.pages_as_dicts():
                    raw_features.extend(page.get("features") or [])
                break
            except Exception:
                if attempt == 3:
                    con.close()
                    raise
                time.sleep(2.0 * (attempt + 1))

        con.execute("DELETE FROM stac_block_items WHERE block_id = ? AND year_label = ?;", (block_id, year_label))
        records = []
        slim_items = []
        for feat in raw_features:
            slim = _serialize_feature_slim(feat)
            slim_items.append(pystac.Item.from_dict(slim))
            records.append((block_id, year_label, slim["id"], json.dumps(slim)))
        if records:
            con.executemany("INSERT OR REPLACE INTO stac_block_items VALUES (?, ?, ?, ?);", records)
        con.execute(
            "INSERT OR REPLACE INTO stac_block_meta VALUES (?, ?, ?, ?);",
            (block_id, year_label, now, len(records)),
        )
        con.commit()
        con.close()
        self._build_tree(key, slim_items)

    def _build_tree(self, year_label: str, items: list[pystac.Item]) -> None:
        geoms = []
        valid_items = []
        for it in items:
            if it.geometry:
                geoms.append(shape(it.geometry))
                valid_items.append(it)
        tree = STRtree(geoms) if geoms else None
        self._trees[year_label] = (tree, valid_items, geoms)

    def query_window(
        self,
        year_label: str,
        window_geom_4326: Any,
        cloud_thresholds: list[dict[str, int]],
        block_id: Optional[str] = None,
    ) -> list[pystac.Item]:
        """Query only scenes intersecting window_geom_4326, ranked per orbit."""
        entry = self._trees.get(f"{block_id}:{year_label}") if block_id else None
        if entry is None:
            entry = self._trees.get(year_label)
        if not entry or entry[0] is None:
            return []
        tree, items, _geoms = entry
        idxs = tree.query(window_geom_4326, predicate="intersects")
        intersecting = [items[int(i)] for i in idxs]
        if not intersecting:
            return []

        for tier in cloud_thresholds:
            cloud_lt = float(tier["cloud_lt"])
            max_per_orbit = int(tier["max_per_orbit"])
            filtered = [it for it in intersecting if float(it.properties.get("eo:cloud_cover", 100.0)) < cloud_lt]
            thinned = select_scenes_by_orbit(filtered, max_per_orbit=max_per_orbit)
            if len(thinned) >= 4 or tier == cloud_thresholds[-1]:
                return thinned
        return []
