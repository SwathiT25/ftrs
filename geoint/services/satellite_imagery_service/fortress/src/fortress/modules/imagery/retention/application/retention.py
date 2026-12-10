"""Retention of Fortress scan products.

A scan run writes its review tree (``<root>/<location_id>/<date>/<change_run_id>/`` with change/cloud
GeoJSON, shapefiles, masks, heatmaps, aligned before/after pictures) under ``FORTRESS_CHANGE_OUTPUT_ROOT``.
Like every other change-detection product, these are request artifacts, not application data: the
master DuckDB owns the result (change polygons in ``monitoring_change_features``; the model GeoJSON and
the cloud outlines in ``change_runs``) and every reader falls back to it when the files are gone.

So the root is a temporary directory. This module removes a run's folder once it is older than
``FORTRESS_CHANGE_OUTPUT_TTL_HOURS`` (default 48; ``0`` keeps everything) - but ONLY after proving the run
is fully stored in the database, and never for a run that is still active. If a run cannot be proven
stored it is kept and reported, so a deletion can never lose data.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = frozenset({"completed", "succeeded", "completed_with_warnings", "completed_with_errors", "failed", "error", "cancelled"})
_RUN_ID = re.compile(r"^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")
_lock = threading.Lock()
_last_run = 0.0


@dataclass(frozen=True)
class RunState:
    """What the database knows about one scan run."""
    status: str
    expected_features: int      # polygons the model reported
    stored_features: int        # polygons stored in monitoring_change_features
    change_geojson: bool        # the model GeoJSON is stored in change_runs
    cloud_geojson: bool         # the cloud outlines are stored in change_runs
    snow_geojson: bool = True   # the snow outlines are stored (only asked for when the run folder has snow files)


@dataclass
class Report:
    removed: int = 0
    orphans_removed: int = 0
    kept_young: int = 0
    kept_active: int = 0
    kept_unsaved: list[str] = field(default_factory=list)
    synced: int = 0
    errors: int = 0


def ttl_seconds() -> float:
    try:
        return max(0.0, float(os.environ.get("FORTRESS_CHANGE_OUTPUT_TTL_HOURS", "48"))) * 3600.0
    except ValueError:
        return 48 * 3600.0


def _has_snow_files(run_dir: Path) -> bool:
    folder = run_dir / "snow"
    return folder.is_dir() and any(folder.glob("*_snow.geojson"))


def _has_files(run_dir: Path) -> tuple[bool, bool]:
    """(a change GeoJSON file exists, a cloud GeoJSON file exists) for a run folder."""
    folder = run_dir / "geojson"
    if not folder.is_dir():
        return False, False
    names = [p.name.lower() for p in folder.glob("*.geojson")]
    cloud = any(n.endswith("_cloud.geojson") for n in names)
    change = any(not n.endswith("_cloud.geojson") for n in names)
    return change, cloud


def is_stored(run_dir: Path, state: RunState) -> bool:
    """True when everything the run's files could give is already in the database."""
    has_change, has_cloud = _has_files(run_dir)
    if state.stored_features < state.expected_features:
        return False
    if has_change and not state.change_geojson:
        return False
    if has_cloud and not state.cloud_geojson:
        return False
    if _has_snow_files(run_dir) and not state.snow_geojson:
        return False
    return True


def _newest_mtime(run_dir: Path) -> float:
    newest = run_dir.stat().st_mtime
    try:
        for child in run_dir.iterdir():
            newest = max(newest, child.stat().st_mtime)
    except OSError:
        pass
    return newest


def _run_dirs(root: Path) -> list[Path]:
    """``<root>/<location>/<date>/<run id>`` folders."""
    found: list[Path] = []
    try:
        for location in root.iterdir():
            if not location.is_dir():
                continue
            for day in location.iterdir():
                if not day.is_dir():
                    continue
                found.extend(run for run in day.iterdir() if run.is_dir() and _RUN_ID.match(run.name))
    except OSError:
        pass
    return found


def _prune_empty(path: Path, root: Path) -> None:
    for parent in (path.parent, path.parent.parent):
        if parent != root and parent.is_dir():
            try:
                parent.rmdir()
            except OSError:
                return


def cleanup(
    root: Path,
    ttl: float,
    *,
    now: float,
    lookup: Callable[[str], Optional[RunState]],
    sync: Callable[[str], Any],
    remove: Callable[[Path], None] = shutil.rmtree,
) -> Report:
    """Remove expired, fully stored run folders under ``root``. ``lookup``/``sync`` are injected for testing."""
    report = Report()
    if ttl <= 0 or not root.is_dir():
        return report
    cutoff = now - ttl
    for run_dir in _run_dirs(root):
        try:
            if _newest_mtime(run_dir) >= cutoff:
                report.kept_young += 1
                continue
            run_id = run_dir.name
            state = lookup(run_id)
            if state is None:                                   # no database row: an abandoned folder
                remove(run_dir)
                report.removed += 1
                report.orphans_removed += 1
                _prune_empty(run_dir, root)
                continue
            if state.status not in TERMINAL_STATUSES:
                report.kept_active += 1
                continue
            if not is_stored(run_dir, state):
                sync(run_id)                                    # idempotent: reads the files, writes the database
                report.synced += 1
                state = lookup(run_id)
                if state is None or not is_stored(run_dir, state):
                    report.kept_unsaved.append(run_id)
                    logger.warning("Scan output %s is kept: it is not fully stored in the database yet", run_dir)
                    continue
            remove(run_dir)
            report.removed += 1
            _prune_empty(run_dir, root)
        except Exception:  # noqa: BLE001 - one bad folder must not stop the sweep
            report.errors += 1
            logger.exception("Could not process scan output %s", run_dir)
    return report


def _db_lookup(run_id: str) -> Optional[RunState]:
    from geoint.sdk.core.ops_schema import with_ops_read

    def read(conn: Any) -> Optional[RunState]:
        row = conn.execute(
            """SELECT cr.status, COALESCE(cr.changed_feature_count, 0),
                      (SELECT COUNT(*) FROM monitoring_change_features f WHERE f.change_run_id = cr.change_run_id),
                      r.change_geojson IS NOT NULL,
                      (r.cloud_before_geojson IS NOT NULL AND r.cloud_after_geojson IS NOT NULL),
                      (COALESCE(r.snow_before_geojson, cr.snow_before_geojson) IS NOT NULL)
                 FROM monitoring_change_runs cr
                 LEFT JOIN change_runs r ON r.change_id = cr.change_run_id
                WHERE cr.change_run_id = ?""",
            [run_id],
        ).fetchone()
        if row is None:
            return None
        return RunState(str(row[0] or ""), int(row[1] or 0), int(row[2] or 0), bool(row[3]), bool(row[4]), bool(row[5]))

    return with_ops_read(read)


def run_retention(force: bool = False) -> Optional[Report]:
    """Throttled sweep of the configured scan-output root; called from the scheduler loop."""
    global _last_run
    root_value = os.environ.get("FORTRESS_CHANGE_OUTPUT_ROOT", "").strip()
    ttl = ttl_seconds()
    if not root_value or ttl <= 0:
        return None
    interval = max(60, int(os.environ.get("FORTRESS_CHANGE_OUTPUT_CLEANUP_INTERVAL_SECONDS", "900")))
    with _lock:
        now = time.time()
        if not force and now - _last_run < interval:
            return None
        _last_run = now
    from geoint.sdk.host import sync_canonical_change_run

    report = cleanup(Path(root_value).expanduser(), ttl, now=time.time(), lookup=_db_lookup, sync=sync_canonical_change_run)
    if report.removed or report.kept_unsaved or report.errors:
        logger.info("Scan output retention: removed=%d (orphans=%d) kept_young=%d kept_active=%d kept_unsaved=%d synced=%d errors=%d",
                    report.removed, report.orphans_removed, report.kept_young, report.kept_active, len(report.kept_unsaved), report.synced, report.errors)
    return report
