"""Fortress_SICD mosaic backend: the SDK ``MosaicBackend`` port, implemented over the Fortress catalog.

The catalog (``catalog.py``) and the NAS source-layout scanner (``../ingestion/scanner.py``) are owned by this
customer; GeoInt's engines reach them only through this port.
"""
from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any, Mapping, Optional

from geoint.sdk import ChangeRow, HealthCheckResult, LocationRow, MosaicRow, Source, host

from fortress.modules.imagery.mosaics import catalog


class FortressMosaicBackend:
    def ensure_schema(self) -> None:
        catalog.ensure_all_catalog_schemas()

    def locations(self, source: Source) -> list[LocationRow]:
        return catalog.catalog_locations(source)  # type: ignore[return-value]

    def mosaics(self, source: Source, location_id: Optional[int] = None) -> list[MosaicRow]:
        return catalog.catalog_mosaics(source, location_id)  # type: ignore[return-value]

    def mosaic(self, mosaic_id: int) -> Optional[MosaicRow]:
        return catalog.catalog_mosaic(mosaic_id)  # type: ignore[return-value]

    def mosaic_counts(self, source: Source) -> dict[int, int]:
        return catalog.catalog_mosaic_counts(source)

    def changes(self, source: Source, location_id: Optional[int] = None) -> list[ChangeRow]:
        return catalog.catalog_changes(source, location_id)  # type: ignore[return-value]

    def resolve_path(self, mosaic_id: int) -> str:
        if mosaic_id < 0:
            row = catalog.catalog_mosaic(mosaic_id)
            if row is None:
                raise ValueError(f"No live mosaic with id {mosaic_id}")
            return str(row.get("cog_path") or row.get("mosaic_path") or row.get("preview_path") or "")
        path = Path(host.settings().mosaic_db_path)
        if not path.is_file():
            raise FileNotFoundError(f"Mosaic database not found at {path}")
        with host.connect_duckdb(read_only=True) as conn:
            row = conn.execute("SELECT mosaic_path FROM mosaics WHERE mosaic_id = ?", (mosaic_id,)).fetchone()
        if row is None:
            raise ValueError(f"No mosaic with id {mosaic_id}")
        return row[0]

    def sync_live(self, *args: Any, **kwargs: Any) -> Any:
        return catalog.sync_live_filesystem(*args, **kwargs)

    def database_path(self) -> str:
        return str(catalog.catalog_db_path())

    def register_live_mosaic(self, *, location: Mapping[str, Any], result: Mapping[str, Any], imagery_run_id: str, provider: str = "planet") -> int:
        return catalog.register_live_mosaic(location=dict(location), result=dict(result), imagery_run_id=imagery_run_id, provider=provider)

    def register_live_change(self, change: Mapping[str, Any], *, location_id: int) -> None:
        catalog.register_live_change(dict(change), location_id=location_id)

    def sync_historical(self, locations: list[dict[str, Any]], mosaics: list[dict[str, Any]], changes: list[dict[str, Any]]) -> dict[str, int]:
        return catalog.sync_historical_catalog(locations, mosaics, changes)

    def register_location(self, *, location_id: int, name: str, lat: float, lon: float, radius_m: float) -> None:
        catalog.register_location(location_id=location_id, name=name, lat=lat, lon=lon, radius_m=radius_m)

    def unregister_location(self, location_id: int) -> None:
        catalog.unregister_location(location_id)

    def ingestion(self) -> Any:
        from fortress.modules.imagery.ingestion.application import scanner

        return scanner

    def health(self) -> list[HealthCheckResult]:
        """Reachability of the Data Store paths. A hung network mount must not hang the caller."""
        checks = []
        for label, env, default in (
            ("Mosaic Data Store", "GEOINT_MOSAIC_MOUNT", "/mnt/geoint-mosaics"),
            ("Annotation Data Store", "GEOINT_ANNOTATIONS_MOUNT", "/mnt/geoint-annotations"),
            ("Live Images Data Store", "FORTRESS_LIVE_IMAGE_ROOT", "/mnt/fortress-live-images"),
        ):
            checks.append(_probe_mount(label, os.environ.get(env, default)))
        return checks


def _probe_mount(label: str, path: str, timeout_s: float = 6.0) -> HealthCheckResult:
    result: dict[str, object] = {}

    def probe() -> None:
        try:
            p = Path(path)
            if not p.exists():
                result["state"] = "missing"
            elif not p.is_dir():
                result["state"] = "not_a_directory"
            else:
                has_entries = False
                with os.scandir(p) as it:
                    for _ in it:
                        has_entries = True
                        break
                if not has_entries:
                    result["state"] = "empty"
                else:
                    result["state"] = "ok"
        except OSError as exc:  # e.g. [Errno 112] Host is down
            result["state"] = f"error:{exc.errno}:{exc.strerror}"

    t = threading.Thread(target=probe, daemon=True)
    t.start()
    t.join(timeout_s)
    state = result.get("state")
    if state == "ok":
        return HealthCheckResult(label, True, path)
    if state == "empty":
        return HealthCheckResult(label, False, f"{path}: mount is not connected (storage path has no files)", "warning")
    if state == "missing":
        return HealthCheckResult(label, False, f"{path}: mount point does not exist", "warning")
    if state == "not_a_directory":
        return HealthCheckResult(label, False, f"{path}: path is not a directory", "warning")
    if state is None:
        return HealthCheckResult(label, False, f"{path}: no response within {timeout_s:.0f}s (hung mount?)", "error")
    return HealthCheckResult(label, False, f"{path}: {state}", "error")
