"""Service logic for mosaic queries, UNC path resolution, and COG lifecycle."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import struct
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from geoint.infrastructure.nas.client import ensure_smb_session, fetch_via_smb_to_file, parse_unc, read_smb_header, unc_to_mount_path
from geoint.infrastructure.raster.cog import atomic_write, build_cog, raster_import_error
from geoint.platform.config import get_settings
from geoint.platform.database import connect_duckdb
from geoint.platform.errors import DependencyError, LocationNotFoundError, NotConfiguredError
from geoint.platform.mosaic_catalog import catalog_locations, catalog_mosaic, catalog_mosaics

logger = logging.getLogger(__name__)

_JUNK_LOCATION_FILTER = (
    "center_lat <> 0 AND center_lon <> 0"
    " AND location_name NOT ILIKE '%thumbs%' AND location_name NOT ILIKE '%.lnk%'"
)

_DIMENSIONS_CACHE_FILE = "dimensions.json"
_dimensions_cache: Optional[Dict[str, List[int]]] = None


def get_cache_root() -> Path:
    settings = get_settings()
    root = Path(settings.mosaic_cache)
    root.mkdir(parents=True, exist_ok=True)
    return root


def get_png_cache_dir() -> Path:
    p = get_cache_root() / "png"
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_cog_cache_dir() -> Path:
    p = get_cache_root() / "cog"
    p.mkdir(parents=True, exist_ok=True)
    return p


def require_db() -> None:
    settings = get_settings()
    path = Path(settings.mosaic_db_path)
    if not path.is_file():
        raise NotConfiguredError(f"Mosaic database not found at {path}")


def db_ready() -> bool:
    settings = get_settings()
    return Path(settings.mosaic_db_path).is_file()


def _load_dimensions_cache() -> Dict[str, List[int]]:
    global _dimensions_cache
    if _dimensions_cache is None:
        try:
            value = json.loads((get_cache_root() / _DIMENSIONS_CACHE_FILE).read_text())
            _dimensions_cache = value if isinstance(value, dict) else {}
        except (OSError, ValueError, TypeError):
            _dimensions_cache = {}
    return _dimensions_cache


def _save_dimensions_cache() -> None:
    cache = _dimensions_cache or {}
    atomic_write(
        get_cache_root() / _DIMENSIONS_CACHE_FILE,
        lambda tmp: tmp.write_text(json.dumps(cache)),
    )


def _parse_png_dimensions(header: bytes) -> Optional[Tuple[int, int]]:
    if len(header) < 24 or header[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    width, height = struct.unpack(">II", header[16:24])
    return width, height


def read_png_dimensions(unc: str) -> Optional[Tuple[int, int]]:
    """Read PNG dimensions without downloading the full NAS image."""
    local = Path(str(unc or ""))
    if local.is_file():
        try:
            with local.open("rb") as source:
                return _parse_png_dimensions(source.read(24))
        except OSError:
            logger.debug("Could not read local PNG %s", local, exc_info=True)
    try:
        mounted = unc_to_mount_path(unc)
    except ValueError:
        return None

    if mounted.is_file():
        try:
            with mounted.open("rb") as source:
                return _parse_png_dimensions(source.read(24))
        except OSError:
            logger.debug("Could not read mounted PNG %s", mounted, exc_info=True)

    cached = png_cache_path(unc)
    if cached.is_file():
        try:
            with cached.open("rb") as source:
                return _parse_png_dimensions(source.read(24))
        except OSError:
            logger.debug("Could not read cached PNG %s", cached, exc_info=True)

    return _parse_png_dimensions(read_smb_header(unc, max_bytes=24) or b"")


def get_mosaic_path(mosaic_id: int) -> str:
    if mosaic_id < 0:
        row = catalog_mosaic(mosaic_id)
        if row is None:
            raise ValueError(f"No live mosaic with id {mosaic_id}")
        return str(row.get("cog_path") or row.get("mosaic_path") or row.get("preview_path") or "")
    require_db()
    with connect_duckdb(read_only=True) as conn:
        row = conn.execute(
            "SELECT mosaic_path FROM mosaics WHERE mosaic_id = ?", (mosaic_id,)
        ).fetchone()
    if row is None:
        raise ValueError(f"No mosaic with id {mosaic_id}")
    return row[0]


def normalize_location_name(name: str) -> str:
    return "".join(ch for ch in name.lower() if ch.isalnum())


def find_mosaic_by_location_and_date(location_name: str, date: str) -> Optional[Dict[str, Any]]:
    norm = normalize_location_name(location_name)
    for source in ("live", "historical"):
        # Resolve the location table once per catalog.  The previous loop
        # called catalog_locations() once for every mosaic row, making an
        # emailed review ZIP and chatbot CD lookup appear to hang when a
        # location had hundreds of historical dates.
        locations = {
            int(item["location_id"]): item
            for item in catalog_locations(source)
            if item.get("location_id") is not None
        }
        for row in catalog_mosaics(source):
            catalog_location = locations.get(int(row["location_id"]))
            if catalog_location and normalize_location_name(str(catalog_location["location_name"])) == norm and str(row["acquisition_date"]) == str(date):
                return {"mosaic_id": row["mosaic_id"], "mosaic_path": row.get("preview_path") or row.get("mosaic_path"), "acquisition_date": str(row["acquisition_date"])}
    require_db()
    with connect_duckdb(read_only=True) as conn:
        row = conn.execute(
            """
            SELECT m.mosaic_id, m.mosaic_path, m.acquisition_date
            FROM mosaics m
            JOIN locations l ON l.location_id = m.location_id
            WHERE lower(regexp_replace(l.location_name, '[^A-Za-z0-9]', '', 'g')) = ?
              AND m.acquisition_date = ?
            """,
            (norm, date),
        ).fetchone()
    if row is None:
        return None
    return {"mosaic_id": row[0], "mosaic_path": row[1], "acquisition_date": str(row[2])}


def png_cache_path(unc: str) -> Path:
    digest = hashlib.sha1(unc.encode("utf-8")).hexdigest()[:16]
    try:
        name = Path(parse_unc(unc)[2]).name
    except ValueError:
        name = "mosaic.png"
    if not name.lower().endswith(".png"):
        name += ".png"
    return get_png_cache_dir() / f"{digest}_{name}"


def resolve_png(unc: str) -> Path:
    """Resolve a mosaic's UNC path to local PNG: mount -> cache -> SMB."""
    direct = Path(str(unc or ""))
    if direct.is_file():
        return direct

    try:
        mounted = unc_to_mount_path(unc)
    except ValueError:
        mounted = None
    if mounted is not None and mounted.is_file():
        return mounted

    cached = png_cache_path(unc)
    if cached.is_file() and cached.stat().st_size > 0:
        return cached

    # SMB fallback is streamed directly to the disk cache. This keeps large
    # remote mosaics out of the backend heap and atomically replaces the cache
    # only after the full transfer is valid.
    return fetch_via_smb_to_file(unc, cached)


def cog_cache_path(mosaic_id: int) -> Path:
    return get_cog_cache_dir() / f"{mosaic_id}.tif"


def ensure_cog(mosaic_id: int) -> Path:
    """Return cached COG path, generating it if absent."""
    cached = cog_cache_path(mosaic_id)
    if cached.is_file():
        return cached

    if mosaic_id < 0:
        row = catalog_mosaic(mosaic_id)
        if row is None:
            raise ValueError(f"No live mosaic with id {mosaic_id}")
        existing_cog = Path(str(row.get("cog_path") or ""))
        if existing_cog.is_file():
            return existing_cog
        png_path = Path(str(row.get("preview_path") or row.get("mosaic_path") or ""))
        if not png_path.is_file():
            raise ValueError(f"Live mosaic artifact is missing for id {mosaic_id}")
        world_path = Path(str(row.get("worldfile_path") or png_path.with_suffix(".pgw")))
        try:
            values = [float(line.strip()) for line in world_path.read_text(encoding="utf-8").splitlines() if line.strip()][:6]
            if len(values) < 6:
                raise ValueError("world file has fewer than six values")
            ps_x, rot_y, rot_x, ps_y_signed, tl_x, tl_y = values
        except (OSError, ValueError) as exc:
            raise ValueError(f"Live mosaic world file is unavailable for id {mosaic_id}: {exc}") from exc
        err = raster_import_error()
        if err:
            raise DependencyError(f"Raster runtime not installed: {err}")
        return build_cog(
            mosaic_id=mosaic_id,
            png_path=png_path,
            geotransform={"pixel_size_x": ps_x, "pixel_size_y": ps_y_signed, "rotation_x": rot_x, "rotation_y": rot_y, "top_left_x": tl_x, "top_left_y": tl_y},
            dest_cog_path=cached,
        )

    require_db()
    with connect_duckdb(read_only=True) as conn:
        row = conn.execute(
            """
            SELECT mosaic_path, pixel_size_x, pixel_size_y, rotation_x, rotation_y,
                   top_left_x, top_left_y
            FROM mosaics WHERE mosaic_id = ?
            """,
            (mosaic_id,),
        ).fetchone()
    if row is None:
        raise ValueError(f"No mosaic with id {mosaic_id}")

    err = raster_import_error()
    if err:
        raise DependencyError(f"Raster runtime not installed: {err}")

    mosaic_path, ps_x, ps_y, rot_x, rot_y, tl_x, tl_y = row
    png_p = resolve_png(mosaic_path)

    return build_cog(
        mosaic_id=mosaic_id,
        png_path=png_p,
        geotransform={
            "pixel_size_x": ps_x,
            "pixel_size_y": ps_y,
            "rotation_x": rot_x,
            "rotation_y": rot_y,
            "top_left_x": tl_x,
            "top_left_y": tl_y,
        },
        dest_cog_path=cached,
    )
