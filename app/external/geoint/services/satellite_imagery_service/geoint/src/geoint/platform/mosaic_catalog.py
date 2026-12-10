"""Engine-side access to the customer's mosaic catalog, strictly through the ``MosaicBackend`` port.

Engines (scan, alerts, trend, the mosaic route shell) call these functions; they never import a customer or its
catalog implementation. With no customer module loaded they raise ``NoCustomerModule`` and callers treat the
feature as unavailable.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from ..sdk import require_mosaic_backend


def catalog_locations(source: str) -> list[dict[str, Any]]:
    return require_mosaic_backend().locations(source)  # type: ignore[arg-type,return-value]


def catalog_mosaics(source: str, location_id: Optional[int] = None) -> list[dict[str, Any]]:
    return require_mosaic_backend().mosaics(source, location_id)  # type: ignore[arg-type,return-value]


def catalog_mosaic(mosaic_id: int) -> Optional[dict[str, Any]]:
    return require_mosaic_backend().mosaic(mosaic_id)  # type: ignore[return-value]


def catalog_mosaic_counts(source: str) -> dict[int, int]:
    return require_mosaic_backend().mosaic_counts(source)  # type: ignore[arg-type]


def catalog_changes(source: str, location_id: Optional[int] = None) -> list[dict[str, Any]]:
    return require_mosaic_backend().changes(source, location_id)  # type: ignore[arg-type,return-value]


def catalog_db_path() -> Path:
    return Path(require_mosaic_backend().database_path())


def ensure_all_catalog_schemas() -> Any:
    return require_mosaic_backend().ensure_schema()


def sync_live_filesystem(*args: Any, **kwargs: Any) -> Any:
    return require_mosaic_backend().sync_live(*args, **kwargs)


def register_live_mosaic(**kwargs: Any) -> int:
    return require_mosaic_backend().register_live_mosaic(**kwargs)


def register_live_change(change: dict[str, Any], *, location_id: int) -> None:
    return require_mosaic_backend().register_live_change(change, location_id=location_id)


def sync_historical_catalog(locations: list[dict[str, Any]], mosaics: list[dict[str, Any]], changes: list[dict[str, Any]]) -> dict[str, int]:
    return require_mosaic_backend().sync_historical(locations, mosaics, changes)


def register_location(**kwargs: Any) -> None:
    return require_mosaic_backend().register_location(**kwargs)


def unregister_location(location_id: int) -> None:
    return require_mosaic_backend().unregister_location(location_id)


def ingestion_module() -> Any:
    """The customer's source-layout ingestion module (raises ``NoCustomerModule`` / returns None-guarded error)."""
    mod = require_mosaic_backend().ingestion()
    if mod is None:
        raise RuntimeError("the active customer module provides no ingestion")
    return mod
