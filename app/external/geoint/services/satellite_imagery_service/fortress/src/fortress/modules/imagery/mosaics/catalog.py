"""Unified imagery/change catalog for the regular-scan pipeline.

Historical mosaics are discovered from the pre-ingested NAS tree and live
Planet mosaics are produced by the scheduler, but they are one timeline.  The
catalog therefore uses one DuckDB file for both sources.  ``source`` remains
on each mosaic/change row so callers can filter without duplicating locations
or counting a row twice.

The catalog contains metadata and paths only; image bytes remain on the NAS.
It can be rebuilt from the core warehouse plus the live NAS tree without
changing the source imagery.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

import duckdb

from geoint.sdk import host
from geoint.sdk.host import get_shared_duckdb, locked_shared_duckdb, master_db_path

logger = logging.getLogger("geoint.fortress.catalog")

# Catalog reads are on the hot path for both the location pins and every
# timeline image. Schema creation is a process-level concern; protect it
# once, then use short normal connections for all reads and writes. DuckDB
# rejects opening the same file read-only beside a normal connection in the
# same Gunicorn worker, so reads and writes share one configuration and the
# same filesystem lock.
_SCHEMA_READY: set[Path] = set()
_SCHEMA_GUARD = threading.Lock()
_CATALOG_READ_RETRIES = (0.02, 0.08, 0.2, 0.5)


def _historical_folder_name(value: str, fallback: str = "site") -> str:
    """Apply the same NAS-safe location naming as the Planet downloader."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(value or "").strip()).strip(" .")
    return name or fallback


def catalog_db_path() -> Path:
    """Return the single canonical catalog file.

    Older deployments configured two files.  Keep the old environment names
    as compatibility aliases, but never create a new split catalog again.
    ``FORTRESS_CATALOG_DB_PATH`` now points at the master database.  Catalog
    rows use the ``catalog_*`` tables because the protected historical
    warehouse owns the legacy ``locations`` and ``mosaics`` table names.
    """
    return Path(
        os.environ.get("FORTRESS_CATALOG_DB_PATH", "/app/db/geoint_master.duckdb")
    ).expanduser()


def historical_db_path() -> Path:
    """Compatibility alias: historical and live now share one file."""
    return catalog_db_path()


def live_db_path() -> Path:
    """Compatibility alias: historical and live now share one file."""
    return catalog_db_path()


CATALOG_DDL = """
CREATE TABLE IF NOT EXISTS catalog_locations (
    location_id INTEGER PRIMARY KEY,
    location_name VARCHAR NOT NULL,
    center_lat DOUBLE,
    center_lon DOUBLE,
    radius_m DOUBLE,
    source VARCHAR NOT NULL,
    updated_at TIMESTAMP NOT NULL
);
CREATE TABLE IF NOT EXISTS catalog_mosaics (
    mosaic_id BIGINT PRIMARY KEY,
    location_id INTEGER NOT NULL,
    mosaic_no INTEGER,
    acquisition_date DATE NOT NULL,
    zoom_level INTEGER NOT NULL,
    mosaic_filename VARCHAR,
    mosaic_path VARCHAR NOT NULL,
    preview_path VARCHAR,
    cog_path VARCHAR,
    worldfile_path VARCHAR,
    pixel_size_x DOUBLE,
    pixel_size_y DOUBLE,
    rotation_x DOUBLE,
    rotation_y DOUBLE,
    top_left_x DOUBLE,
    top_left_y DOUBLE,
    provider VARCHAR NOT NULL,
    imagery_run_id VARCHAR,
    source VARCHAR NOT NULL,
    created_at TIMESTAMP NOT NULL
);
CREATE TABLE IF NOT EXISTS catalog_changes (
    change_id VARCHAR PRIMARY KEY,
    location_id INTEGER NOT NULL,
    before_date DATE,
    after_date DATE,
    status VARCHAR,
    changed_area_sq_m DOUBLE,
    changed_area_percent DOUBLE,
    geojson_path VARCHAR,
    shapefile_manifest_path VARCHAR,
    output_root VARCHAR,
    source VARCHAR NOT NULL,
    created_at TIMESTAMP NOT NULL
);
"""


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _catalog_lock_path(path: Path) -> Path:
    """Keep runtime lock files out of the persistent DB directory.

    The catalog is written only by this backend container.  A temporary lock
    directory prevents stale ``.lock`` files from being mistaken for database
    artifacts during maintenance while still serializing all catalog writers
    in the process/container.
    """
    configured_root = Path(
        os.environ.get("GEOINT_CATALOG_LOCK_DIR", "/tmp/geoint-catalog-locks")
    ).expanduser()
    fallback_root = Path(tempfile.gettempdir()) / f"geoint-catalog-locks-{os.getuid()}"
    try:
        configured_root.mkdir(parents=True, exist_ok=True)
        lock_path = configured_root / f"{path.name}.lock"
        # Verify that an old lock file provisioned by another UID is writable.
        with lock_path.open("a+"):
            pass
        return lock_path
    except OSError:
        # Startup migrations can create the configured directory before the
        # runtime UID is applied. Keep a per-UID fallback in /tmp so one bad
        # persistent lock directory cannot turn every catalog request into a
        # 500 response.
        fallback_root.mkdir(parents=True, exist_ok=True)
        return fallback_root / f"{path.name}.lock"


@contextlib.contextmanager
def _file_lock(path: Path) -> Iterator[None]:
    lock_path = _catalog_lock_path(path)
    try:
        handle = lock_path.open("a+")
    except OSError:
        fallback_root = Path(tempfile.gettempdir()) / f"geoint-catalog-locks-{os.getuid()}"
        fallback_root.mkdir(parents=True, exist_ok=True)
        handle = (fallback_root / f"{path.name}.lock").open("a+")
    try:
        try:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        except ImportError:  # pragma: no cover
            pass
        yield
    finally:
        try:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except ImportError:  # pragma: no cover
            pass
        handle.close()


def ensure_catalog_schema(path: Path | None = None) -> Path:
    target = (path or historical_db_path()).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    # Existing catalogs are initialized during application bootstrap. Do not
    # reopen an already-populated DuckDB file as writable on every read
    # request: a live chatbot reader may already hold a read lock, and schema
    # verification itself does not require a write connection.
    try:
        if target.is_file() and target.stat().st_size > 0:
            _SCHEMA_READY.add(target)
            return target
    except OSError:
        pass
    # A lock around the in-process cache avoids two simultaneous first
    # requests both opening schema-changing connections.  Other processes are
    # still coordinated by the existing filesystem lock below.
    with _SCHEMA_GUARD:
        if target in _SCHEMA_READY:
            return target
        with _file_lock(target):
            # Recheck after acquiring the lock because another process may
            # have created the catalog while this process was waiting.
            if target.is_file() and target.stat().st_size > 0:
                _SCHEMA_READY.add(target)
                return target
            conn = duckdb.connect(str(target))
            try:
                for statement in CATALOG_DDL.split(";"):
                    if statement.strip():
                        conn.execute(statement)
                conn.commit()
            finally:
                conn.close()
        _SCHEMA_READY.add(target)
    return target


def ensure_all_catalog_schemas() -> dict[str, str]:
    path = ensure_catalog_schema(catalog_db_path())
    return {"historical": str(path), "live": str(path), "catalog": str(path)}


def _with_catalog_write(path: Path, callback: Callable[[Any], Any]) -> Any:
    target = ensure_catalog_schema(path)
    with _file_lock(target), locked_shared_duckdb(target):
        shared = target.resolve() == master_db_path().resolve()
        conn = get_shared_duckdb(str(target), load_spatial=True, read_only=False).cursor() if shared else duckdb.connect(str(target))
        try:
            result = callback(conn)
            conn.commit()
            return result
        finally:
            conn.close()


def _read_catalog(path: Path, query: str, params: list[Any] | tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    target = ensure_catalog_schema(path)
    last_error: Exception | None = None
    for delay in (0.0, *_CATALOG_READ_RETRIES):
        if delay:
            time.sleep(delay)
        conn = None
        try:
            with _file_lock(target), locked_shared_duckdb(target):
                # Catalog reads must never claim a write lock. This allows
                # location pins, timelines, chatbot lookups, and the
                # scheduler to share the same catalog safely.
                if target.resolve() == master_db_path().resolve():
                    conn = get_shared_duckdb(str(target), load_spatial=True, read_only=False).cursor()
                else:
                    conn = duckdb.connect(str(target), read_only=True)
                return conn.execute(query, params).fetchall()
        except (duckdb.IOException, duckdb.ConnectionException) as exc:
            # A scheduler/catalog writer may hold the file briefly.  Retry
            # only lock/connection failures; SQL errors should still fail
            # loudly instead of being hidden by a generic retry loop.
            last_error = exc
        finally:
            if conn is not None:
                conn.close()
    assert last_error is not None
    raise last_error


def read_catalog_dicts(path: Path, query: str, params: list[Any] | tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    """Read catalog rows with column names without taking a write lock."""
    target = ensure_catalog_schema(path)
    last_error: Exception | None = None
    for delay in (0.0, *_CATALOG_READ_RETRIES):
        if delay:
            time.sleep(delay)
        conn = None
        try:
            with _file_lock(target), locked_shared_duckdb(target):
                if target.resolve() == master_db_path().resolve():
                    conn = get_shared_duckdb(str(target), load_spatial=True, read_only=False).cursor()
                else:
                    conn = duckdb.connect(str(target), read_only=True)
                result = conn.execute(query, params)
                columns = [column[0] for column in result.description]
                return [dict(zip(columns, row)) for row in result.fetchall()]
        except (duckdb.IOException, duckdb.ConnectionException) as exc:
            last_error = exc
        finally:
            if conn is not None:
                conn.close()
    assert last_error is not None
    raise last_error


def stable_live_mosaic_id(location_id: int, acquisition_date: str, zoom_level: int, provider: str = "planet") -> int:
    digest = hashlib.sha1(f"{location_id}|{acquisition_date}|{zoom_level}|{provider}".encode("utf-8")).hexdigest()
    # Negative IDs cannot collide with the positive compatibility warehouse IDs
    # used by the existing frontend timeline.
    return -int(digest[:15], 16)


def _upsert_location(conn: Any, row: dict[str, Any], source: str) -> None:
    conn.execute(
        """INSERT INTO catalog_locations (location_id, location_name, center_lat, center_lon, radius_m, source, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(location_id) DO UPDATE SET
             location_name = excluded.location_name, center_lat = excluded.center_lat,
             center_lon = excluded.center_lon, radius_m = excluded.radius_m,
             source = CASE
                 WHEN catalog_locations.source = excluded.source THEN catalog_locations.source
                 WHEN catalog_locations.source IS NULL OR catalog_locations.source = '' THEN excluded.source
                 ELSE 'mixed'
             END,
             updated_at = excluded.updated_at""",
        [row["location_id"], row["location_name"], row.get("center_lat"), row.get("center_lon"), row.get("radius_m"), source, _now()],
    )


def sync_historical_catalog(
    locations: list[dict[str, Any]],
    mosaics: list[dict[str, Any]],
    changes: list[dict[str, Any]],
) -> dict[str, int]:
    """Mirror the protected warehouse into the historical catalog idempotently."""

    def write(conn: Any) -> dict[str, int]:
        counts = {"locations": 0, "mosaics": 0, "changes": 0}
        for location in locations:
            _upsert_location(conn, location, "historical")
            counts["locations"] += 1
        for mosaic in mosaics:
            if not mosaic.get("acquisition_date") or mosaic.get("location_id") is None:
                continue
            mosaic_id = int(mosaic["mosaic_id"])
            mosaic_path = str(mosaic.get("mosaic_path") or "")
            worldfile_path = str(Path(mosaic_path).with_suffix(".pgw")) if mosaic_path else ""
            conn.execute(
                """INSERT INTO catalog_mosaics (
                    mosaic_id, location_id, mosaic_no, acquisition_date, zoom_level,
                    mosaic_filename, mosaic_path, preview_path, cog_path, worldfile_path,
                    provider, imagery_run_id, source, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'preingested', ?, 'historical', ?)
                ON CONFLICT(mosaic_id) DO UPDATE SET
                    location_id = excluded.location_id, mosaic_no = excluded.mosaic_no,
                    acquisition_date = excluded.acquisition_date, zoom_level = excluded.zoom_level,
                    mosaic_path = excluded.mosaic_path, preview_path = excluded.preview_path,
                    worldfile_path = COALESCE(NULLIF(catalog_mosaics.worldfile_path, ''), excluded.worldfile_path),
                    source = excluded.source""",
                [
                    mosaic_id, mosaic["location_id"], mosaic.get("mosaic_no"), mosaic["acquisition_date"],
                    mosaic.get("zoom_level") or 15, Path(str(mosaic.get("mosaic_path") or "")).name,
                    mosaic_path, mosaic_path, None, worldfile_path,
                    f"pre-{mosaic_id}", _now(),
                ],
            )
            counts["mosaics"] += 1
        for change in changes:
            change_id = f"historical-{change['change_id']}"
            conn.execute(
                """INSERT INTO catalog_changes (
                    change_id, location_id, before_date, after_date, status,
                    geojson_path, output_root, source, created_at
                ) VALUES (?, ?, NULL, NULL, 'completed', ?, ?, 'historical', ?)
                ON CONFLICT(change_id) DO UPDATE SET geojson_path = excluded.geojson_path,
                    output_root = excluded.output_root, status = excluded.status""",
                [change_id, change["location_id"], change.get("predict_file") or "", change.get("predict_file") or "", _now()],
            )
            counts["changes"] += 1
        return counts

    return _with_catalog_write(historical_db_path(), write)


def register_live_mosaic(
    *,
    location: dict[str, Any],
    result: dict[str, Any],
    imagery_run_id: str,
    provider: str = "planet",
) -> int:
    acquisition_date = str(result["acquisition_date"])
    saved_as = host.mosaic_file_date(result.get("mosaic_path") or result.get("preview_path"))
    if saved_as is not None and str(saved_as) != acquisition_date:
        acquisition_date = str(saved_as)          # the date on the NAS wins over the scene's own date: one picture, one date
    zoom_level = int(result.get("zoom") or result.get("zoom_level") or 15)
    mosaic_id = stable_live_mosaic_id(int(location["location_id"]), acquisition_date, zoom_level, provider)
    preview = str(result.get("preview_path") or result.get("mosaic_path") or "")
    mosaic_path = str(result.get("mosaic_path") or preview)
    worldfile = str(result.get("pgw_path") or Path(preview).with_suffix(".pgw"))
    cog_path = mosaic_path if mosaic_path.lower().endswith((".tif", ".tiff")) else ""

    def write(conn: Any) -> int:
        _upsert_location(conn, location, "live")
        conn.execute(
            """INSERT INTO catalog_mosaics (
                mosaic_id, location_id, mosaic_no, acquisition_date, zoom_level,
                mosaic_filename, mosaic_path, preview_path, cog_path, worldfile_path,
                provider, imagery_run_id, source, created_at
            ) VALUES (?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'live', ?)
            ON CONFLICT(mosaic_id) DO UPDATE SET
                mosaic_path = excluded.mosaic_path, preview_path = excluded.preview_path,
                cog_path = excluded.cog_path, worldfile_path = excluded.worldfile_path,
                imagery_run_id = excluded.imagery_run_id, created_at = excluded.created_at""",
            [mosaic_id, location["location_id"], acquisition_date, zoom_level, Path(mosaic_path).name, mosaic_path, preview, cog_path, worldfile, provider, imagery_run_id, _now()],
        )
        return mosaic_id

    return int(_with_catalog_write(live_db_path(), write))


BORDER_ID_BASE = 1_000_000_000            # border-corridor blocks: scan targets, never places (see modules/border_blocks/infrastructure/store.py)


def purge_border_blocks() -> dict[str, int]:
    """Remove border-corridor blocks from the shared catalog (the map pins and the Mosaic Timeline read it). They were registered there by
    older versions; a border scan now keeps its pictures and results in its own tables only. Idempotent; the pictures themselves are not touched."""
    counts = {"locations": 0, "mosaics": 0, "changes": 0}

    def write(conn: Any) -> None:
        for key, table in (("changes", "catalog_changes"), ("mosaics", "catalog_mosaics"), ("locations", "catalog_locations")):
            counts[key] = int(conn.execute(f"SELECT COUNT(*) FROM {table} WHERE location_id >= ?", [BORDER_ID_BASE]).fetchone()[0])
            if counts[key]:
                conn.execute(f"DELETE FROM {table} WHERE location_id >= ?", [BORDER_ID_BASE])

    _with_catalog_write(live_db_path(), write)
    return counts


def register_location(*, location_id: int, name: str, lat: float, lon: float, radius_m: float) -> None:
    """Add a monitored location to the catalog so the timeline, trend and the sector assignments can see it at once."""

    def write(conn: Any) -> None:
        _upsert_location(conn, {"location_id": int(location_id), "location_name": name, "center_lat": float(lat),
                                "center_lon": float(lon), "radius_m": float(radius_m)}, "ui")

    _with_catalog_write(live_db_path(), write)


def unregister_location(location_id: int) -> None:
    """Remove a UI-added location from the catalog. Refuses if it already has imagery or change results."""

    def write(conn: Any) -> None:
        for table in ("catalog_mosaics", "catalog_changes"):
            if conn.execute(f"SELECT COUNT(*) FROM {table} WHERE location_id = ?", [int(location_id)]).fetchone()[0]:
                raise ValueError("this location already has imagery or results and cannot be removed; disable it instead")
        conn.execute("DELETE FROM catalog_locations WHERE location_id = ?", [int(location_id)])

    _with_catalog_write(live_db_path(), write)


def register_live_change(change: dict[str, Any], *, location_id: int) -> None:
    def write(conn: Any) -> None:
        conn.execute(
            """INSERT INTO catalog_changes (
                change_id, location_id, before_date, after_date, status,
                changed_area_sq_m, changed_area_percent, geojson_path,
                shapefile_manifest_path, output_root, source, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'live', ?)
            ON CONFLICT(change_id) DO UPDATE SET status = excluded.status,
                changed_area_sq_m = excluded.changed_area_sq_m,
                changed_area_percent = excluded.changed_area_percent,
                geojson_path = excluded.geojson_path,
                shapefile_manifest_path = excluded.shapefile_manifest_path,
                output_root = excluded.output_root""",
            [
                str(change["change_run_id"]), location_id, change.get("before_date"), change.get("after_date"),
                change.get("status"), change.get("changed_area_sq_m"), change.get("changed_area_percent"),
                change.get("geojson_path") or "", change.get("shapefile_manifest_path") or "", change.get("output_root") or "", _now(),
            ],
        )

    _with_catalog_write(live_db_path(), write)
    # Keep the canonical master tables in sync with the compatibility catalog
    # immediately after a scan/reprocess. This also persists the split cloud
    # layers and cloud polygons used by the database-first review UI.
    try:
        from geoint.sdk.host import sync_canonical_change_run
        sync_canonical_change_run(str(change["change_run_id"]))
    except Exception:
        logger.exception("Could not mirror live change %s into canonical master tables", change.get("change_run_id"))


def _ops_location_lookup() -> dict[str, dict[str, Any]]:
    """Read location identity/AOI details for sidecar-free NAS recovery."""
    ops_path = Path(os.environ.get("FORTRESS_OPS_DB_PATH", str(master_db_path()))).expanduser()
    if not ops_path.is_file():
        return {}
    try:
        # Use the operations database's guarded normal handle. A read-only
        # handle beside a worker's normal operations connection causes the
        # same DuckDB configuration error as the catalog reader did.
        from geoint.sdk.host import ops_read as with_ops_read

        rows = with_ops_read(
            lambda conn: conn.execute(
                """SELECT l.location_id, l.location_name, a.center_lat, a.center_lon, a.radius_m, a.geometry_type, a.aoi_geojson
                   FROM monitoring_locations l
                   LEFT JOIN monitoring_location_aois a
                     ON a.location_id = l.location_id AND a.active = TRUE
                   WHERE l.active = TRUE"""
            ).fetchall(),
            path=ops_path,
        )
    except Exception as exc:
        logger.warning("Could not read operations locations for live recovery: %s", type(exc).__name__)
        return {}
    return {
        _historical_folder_name(str(row[1])): {
            "location_id": int(row[0]),
            "location_name": str(row[1]),
            "center_lat": row[2],
            "center_lon": row[3],
            "radius_m": row[4],
            "geometry_type": row[5],            # a polygon place: its mosaics are normalised to the polygon's tile rectangle, not to a circle's
            "aoi_geojson": row[6],
        }
        for row in rows
    }


def sync_live_filesystem(
    root: Path | None = None,
    location_ids: set[int] | None = None,
    progress_callback: Callable[[int], None] | None = None,
) -> dict[str, int]:
    """Rebuild missing live catalog rows from the NAS without sidecars.

    Older runs may still have ``manifest.json`` and are read for backwards
    compatibility. New runs deliberately contain tiles only in each date
    folder, so the normal recovery path discovers sibling mosaics and resolves
    their location identity from the operations DB.
    """
    live_root = (root or Path(os.environ.get("FORTRESS_LIVE_IMAGE_ROOT", "/mnt/fortress-live-images"))).expanduser()
    if not live_root.is_dir():
        return {"locations": 0, "mosaics": 0, "changes": 0}
    count = {"locations": 0, "mosaics": 0, "changes": 0}
    selected_ids = {int(value) for value in location_ids} if location_ids else None
    manifests = sorted(live_root.glob("zoom_*/**/**/manifest.json"))
    registered: set[tuple[int, str, int]] = set()
    for manifest_path in manifests:
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            location_id = manifest.get("location_id")
            if location_id is None:
                continue
            if selected_ids is not None and int(location_id) not in selected_ids:
                continue
            root_dir = manifest_path.parent
            location = {
                "location_id": int(location_id),
                "location_name": str(manifest.get("location_name") or root_dir.parent.name),
                "center_lat": manifest.get("center", {}).get("lat"),
                "center_lon": manifest.get("center", {}).get("lon"),
                "radius_m": manifest.get("radius_m"),
            }
            # New runs keep tiles in <location>/<date> and stitched products
            # in the stable sibling <location>/mosaics directory. Keep the
            # old nested lookup as a one-way compatibility fallback so a
            # pre-reset deployment can still recover an older manifest.
            mosaic_dir = root_dir.parent / "mosaics"
            if not mosaic_dir.is_dir():
                mosaic_dir = root_dir / "mosaics"
            preview = next(iter(sorted(mosaic_dir.glob("*.png"))), None)
            if preview is None:
                continue
            result = {
                "acquisition_date": manifest.get("acquisition_date") or manifest.get("requested_date"),
                "zoom": manifest.get("zoom", 15),
                "preview_path": str(preview),
                "mosaic_path": str(preview),
                "pgw_path": str(next(iter(sorted(mosaic_dir.glob("*.pgw"))), preview.with_suffix(".pgw"))),
            }
            try:
                from geoint.sdk.host import normalize_mosaic_to_aoi
                normalize_mosaic_to_aoi(
                    preview,
                    Path(result["pgw_path"]),
                    latitude=float(location["center_lat"]),
                    longitude=float(location["center_lon"]),
                    radius_m=float(location["radius_m"]),
                    zoom=int(result["zoom"] or 15),
                )
            except (TypeError, ValueError):
                logger.warning("Could not normalize live mosaic %s: incomplete AOI metadata", preview)
            register_live_mosaic(location=location, result=result, imagery_run_id=str(manifest.get("imagery_run_id") or "filesystem"), provider=str(manifest.get("provider") or "planet"))
            registered.add((int(location["location_id"]), str(result["acquisition_date"]), int(result["zoom"])))
            count["locations"] += 1
            count["mosaics"] += 1
            if progress_callback:
                progress_callback(int(location["location_id"]))
        except Exception as exc:
            logger.warning("Could not resync live manifest %s: %s", manifest_path, type(exc).__name__)

    # Sidecar-free recovery for the production layout:
    #   zoom_<z>/<location>/<date>/tiles
    #   zoom_<z>/<location>/mosaics/mosaic_<date>_zoom<z>.png
    location_lookup = _ops_location_lookup()
    mosaic_pattern = re.compile(r"^mosaic_(\d{4}-\d{2}-\d{2})_zoom(\d+)\.png$")
    # Support both canonical mount forms while deployments transition:
    #   <mount>/zoom_15/<location>/...
    #   <mount>/zoom_15/zoom_15/<location>/...
    # The latter is the required NAS layout when the container mount is
    # rooted at the existing host ``.../Live Ingestion/zoom_15`` directory.
    zoom_dirs: list[Path] = []
    for candidate in sorted(live_root.glob("zoom_*")):
        if not candidate.is_dir():
            continue
        nested = candidate / candidate.name
        if nested.is_dir():
            zoom_dirs.append(nested)
        else:
            zoom_dirs.append(candidate)
    # The production mount may already be rooted at ``.../zoom_15``. In that
    # layout the location folders are direct children of ``live_root`` rather
    # than children of another ``zoom_15`` directory.
    if not zoom_dirs:
        try:
            direct_locations = [
                path for path in live_root.iterdir()
                if path.is_dir() and (path / "mosaics").is_dir()
            ]
        except OSError:
            direct_locations = []
        if direct_locations:
            zoom_dirs.append(live_root)
    seen_zoom_dirs: set[Path] = set()
    for zoom_dir in zoom_dirs:
        if zoom_dir in seen_zoom_dirs:
            continue
        seen_zoom_dirs.add(zoom_dir)
        if not zoom_dir.is_dir():
            continue
        try:
            zoom = int(zoom_dir.name.removeprefix("zoom_"))
        except ValueError:
            # ``live_root`` itself is the zoom directory when the host mount
            # is rooted at ``.../Live Ingestion/zoom_15``.
            zoom = 15
        for location_dir in sorted(path for path in zoom_dir.iterdir() if path.is_dir()):
            location = location_lookup.get(_historical_folder_name(location_dir.name))
            if not location or (selected_ids is not None and int(location["location_id"]) not in selected_ids):
                continue
            mosaic_dir = location_dir / "mosaics"
            for preview in sorted(mosaic_dir.glob("mosaic_*.png")):
                match = mosaic_pattern.match(preview.name)
                if not match:
                    continue
                acquisition_date, filename_zoom = match.groups()
                mosaic_key = (int(location["location_id"]), acquisition_date, int(filename_zoom))
                if mosaic_key in registered:
                    continue
                world = preview.with_suffix(".pgw")
                result = {
                    "acquisition_date": acquisition_date,
                    "zoom": int(filename_zoom or zoom),
                    "preview_path": str(preview),
                    "mosaic_path": str(preview),
                    "pgw_path": str(world if world.is_file() else preview.with_suffix(".pgw")),
                }
                try:
                    from geoint.sdk.host import normalize_mosaic_to_aoi
                    from fortress.services import polygon_of_location
                    normalize_mosaic_to_aoi(
                        preview,
                        Path(result["pgw_path"]),
                        latitude=float(location["center_lat"]),
                        longitude=float(location["center_lon"]),
                        radius_m=float(location["radius_m"]),
                        zoom=int(result["zoom"] or 15),
                        aoi_polygon=polygon_of_location(location),
                    )
                    register_live_mosaic(location=location, result=result, imagery_run_id="filesystem", provider="planet")
                    registered.add(mosaic_key)
                    count["locations"] += 1
                    count["mosaics"] += 1
                    if progress_callback:
                        progress_callback(int(location["location_id"]))
                except Exception as exc:
                    logger.warning("Could not resync sidecar-free live mosaic %s: %s", preview, type(exc).__name__)
    return count


def catalog_locations(source: str) -> list[dict[str, Any]]:
    path = catalog_db_path()
    # A location is shared by both sources.  Filter by the rows that actually
    # belong to the requested source instead of using locations.source, which
    # can only hold one value for a location represented in both timelines.
    rows = _read_catalog(
        path,
        """SELECT l.location_id, l.location_name, l.center_lat, l.center_lon, l.radius_m
             FROM catalog_locations l
            WHERE EXISTS (
                SELECT 1 FROM catalog_mosaics m
                 WHERE m.location_id = l.location_id AND m.source = ?
            ) OR EXISTS (
                SELECT 1 FROM catalog_changes c
                 WHERE c.location_id = l.location_id AND c.source = ?
            ) OR (? = 'live' AND l.source = 'ui')          -- a location added in the UI is visible before its first image
            ORDER BY l.location_name""",
        [source, source, source],
    )
    return [{"location_id": r[0], "location_name": r[1], "center_lat": r[2], "center_lon": r[3], "radius_m": r[4], "source": source} for r in rows]


def catalog_mosaics(source: str, location_id: int | None = None) -> list[dict[str, Any]]:
    path = catalog_db_path()
    where = " WHERE source = ?"
    params: list[Any] = [source]
    if location_id is not None:
        where += " AND location_id = ?"
        params.append(location_id)
    rows = _read_catalog(path, f"SELECT mosaic_id, location_id, mosaic_no, acquisition_date, zoom_level, mosaic_path, preview_path, cog_path, worldfile_path, provider, imagery_run_id FROM catalog_mosaics{where} ORDER BY acquisition_date ASC", params)
    out = [{"mosaic_id": r[0], "location_id": r[1], "mosaic_no": r[2], "acquisition_date": str(r[3]), "zoom_level": r[4], "mosaic_path": r[5], "preview_path": r[6], "cog_path": r[7], "worldfile_path": r[8], "provider": r[9], "imagery_run_id": r[10], "source": source} for r in rows]
    return host.drop_phantom_mosaic_rows(out)


def catalog_mosaic_counts(source: str) -> dict[int, int]:
    """Return per-location counts without materializing the full timeline."""
    rows = _read_catalog(
        catalog_db_path(),
        "SELECT location_id, COUNT(*) FROM catalog_mosaics WHERE source = ? GROUP BY location_id",
        [source],
    )
    return {int(location_id): int(count) for location_id, count in rows}


def catalog_changes(source: str, location_id: int | None = None) -> list[dict[str, Any]]:
    """Return change rows from the unified catalog for one source."""
    path = catalog_db_path()
    where = " WHERE source = ?"
    params: list[Any] = [source]
    if location_id is not None:
        where += " AND location_id = ?"
        params.append(location_id)
    rows = _read_catalog(
        path,
        f"""SELECT change_id, location_id, before_date, after_date, status,
                    changed_area_sq_m, changed_area_percent, geojson_path,
                    shapefile_manifest_path, output_root
               FROM catalog_changes{where}
              ORDER BY after_date, change_id""",
        params,
    )
    keys = ["change_id", "location_id", "before_date", "after_date", "status", "changed_area_sq_m", "changed_area_percent", "geojson_path", "shapefile_manifest_path", "output_root"]
    return [dict(zip(keys, row)) for row in rows]


def catalog_mosaic(mosaic_id: int) -> dict[str, Any] | None:
    # Do not infer source from the sign.  The sign is only an implementation
    # detail of legacy live IDs; a future migration may use another ID range.
    # Query one row directly: loading the full 48k-date historical timeline
    # for every image/bbox request was a major source of slow reviews.
    row = _read_catalog(
        catalog_db_path(),
        """SELECT mosaic_id, location_id, mosaic_no, acquisition_date, zoom_level,
                    mosaic_path, preview_path, cog_path, worldfile_path,
                    provider, imagery_run_id, source
               FROM catalog_mosaics WHERE mosaic_id = ?""",
        [mosaic_id],
    )
    if row:
        values = row[0]
        return {
            "mosaic_id": values[0], "location_id": values[1], "mosaic_no": values[2],
            "acquisition_date": str(values[3]), "zoom_level": values[4],
            "mosaic_path": values[5], "preview_path": values[6], "cog_path": values[7],
            "worldfile_path": values[8], "provider": values[9],
            "imagery_run_id": values[10], "source": values[11],
        }
    if mosaic_id >= 0:
        return None
    rows = catalog_mosaics("live")
    # Older browser bundles received live BIGINT IDs as JSON numbers. The
    # browser rounded those values, so accept the tiny IEEE-754 rounding
    # distance as a compatibility fallback while new bundles use exact
    # strings. Never choose an ambiguous match.
    nearby = [row for row in rows if int(row["mosaic_id"]) < 0 and abs(int(row["mosaic_id"]) - int(mosaic_id)) <= 1024]
    return nearby[0] if len(nearby) == 1 else None
