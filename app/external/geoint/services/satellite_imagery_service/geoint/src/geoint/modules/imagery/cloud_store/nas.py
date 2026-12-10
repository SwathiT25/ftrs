"""Cloud outlines and cloud percentages of border-corridor results.

A border-corridor block lives only in the Fortress operations tables (the shared master tables have a foreign key to the core places), so the
cloud outlines the review draws had no stored copy: the review showed the percentage but not the cloud. They are kept here, in
``monitoring_change_runs``, read from the run's output folder (the model writes them to ``geojson/*_cloud.geojson``).

The percentages are measured on the imaged area. Early versions divided by the whole mosaic canvas, which for a corridor block includes empty
cells where no tile exists, so they came out too low; the saved cloud masks hold the right numbers (``recompute_percentages``).
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from geoint.modules.imagery.infrastructure import roots
from geoint.modules.medium_resolution.store.schema import with_ops_read, with_ops_write

logger = logging.getLogger("geoint.fortress.cloud")


def outlines_from_output(output_root: str | Path) -> dict[str, Any] | None:
    """``{before, after}`` FeatureCollection JSON strings read from the run's output folder, or ``None`` when there are none to read."""
    from geoint.platform.master_db import _cloud_collections, _read_cloud_payload

    root = Path(str(output_root or ""))
    if not root.is_dir():
        return None
    payload, _path = _read_cloud_payload(root)
    if payload is None:
        return None
    before, after, _union = _cloud_collections(payload)
    return {"before": json.dumps(before, separators=(",", ":")), "after": json.dumps(after, separators=(",", ":"))}


def snow_from_output(output_root: str | Path) -> dict[str, Any] | None:
    """Snow of one result, read from its output folder: ``{before, after}`` FeatureCollection JSON strings and ``{before_percent, after_percent}``;
    ``None`` when snow detection did not run for it."""
    from geoint.platform.master_db import _read_snow_payload, _snow_collections

    payload = _read_snow_payload(Path(str(output_root or "")))
    if payload is None:
        return None
    before, after, pcts = _snow_collections(payload)
    return {"before": json.dumps(before, separators=(",", ":")), "after": json.dumps(after, separators=(",", ":")),
            "before_percent": pcts["before"], "after_percent": pcts["after"]}


def percentages_from_masks(output_root: str | Path) -> dict[str, float] | None:
    """Cloud percentages of the picture area, from the saved cloud masks: cloud pixels / pixels that have a picture (the mask's non-transparent cells)."""
    import numpy as np
    from PIL import Image

    cloud_dir = Path(str(output_root or "")) / "cloud"
    out: dict[str, float] = {}
    for side in ("before", "after", "union"):
        files = sorted(cloud_dir.glob(f"*_cloud_{side}.png"))
        if not files:
            return None
        with Image.open(files[-1]) as image:
            rgba = np.asarray(image.convert("RGBA"))
        footprint = rgba[..., 3] > 0
        total = int(footprint.sum())
        cloud = int((footprint & (rgba[..., :3].sum(axis=2) > 0)).sum())
        out[side] = round(100.0 * cloud / total, 2) if total else 0.0
    return out


def store_for_run(change_run_id: str, output_root: str | None, *, scenario: str | None = None, quality: str | None = None, with_percentages: bool = False) -> bool:
    """Save the outlines (and, for results made before the percentage fix, the corrected percentages) of one result. Returns whether outlines were stored."""
    outlines = outlines_from_output(output_root or "")
    snow = snow_from_output(output_root or "")
    if outlines is None and snow is None:
        return False
    percents = percentages_from_masks(output_root or "") if (with_percentages and outlines is not None) else None

    def write(conn: Any) -> None:
        if outlines is not None:
            conn.execute("UPDATE monitoring_change_runs SET cloud_before_geojson = ?, cloud_after_geojson = ?, cloud_scenario = COALESCE(?, cloud_scenario), cloud_quality = COALESCE(?, cloud_quality) WHERE change_run_id = ?",
                         [outlines["before"], outlines["after"], scenario, quality, change_run_id])
        if percents:
            conn.execute("UPDATE monitoring_change_runs SET cloud_before_percent = ?, cloud_after_percent = ?, cloud_union_percent = ? WHERE change_run_id = ?",
                         [percents["before"], percents["after"], percents["union"], change_run_id])
        if snow is not None:
            conn.execute("UPDATE monitoring_change_runs SET snow_before_geojson = ?, snow_after_geojson = ?, snow_before_percent = ?, snow_after_percent = ? WHERE change_run_id = ?",
                         [snow["before"], snow["after"], snow["before_percent"], snow["after_percent"], change_run_id])

    with_ops_write(write)
    return True


def backfill_border_clouds() -> dict[str, int]:
    """Results of border blocks made before this existed: store their outlines and correct their percentages while the output folder still exists
    (it is removed 48 hours after the scan). Idempotent: a result that already has outlines is skipped."""
    try:
        rows = with_ops_read(lambda conn: conn.execute(
            "SELECT change_run_id, output_root FROM monitoring_change_runs WHERE location_id >= ? AND cloud_before_geojson IS NULL AND output_root IS NOT NULL", [roots.BORDER_ID_BASE]).fetchall())
    except Exception:  # noqa: BLE001 - the columns do not exist yet on a database that was never opened by this version
        return {"stored": 0, "missing_files": 0}
    stored = missing = 0
    for change_run_id, output_root in rows:
        try:
            if store_for_run(str(change_run_id), str(output_root), with_percentages=True):
                stored += 1
            else:
                missing += 1
        except Exception:  # noqa: BLE001 - one unreadable result must not stop the others
            logger.exception("Could not store the cloud outlines of %s", change_run_id)
            missing += 1
    if stored or missing:
        logger.info("Border cloud outlines stored: %d, not available (output folder gone): %d", stored, missing)
    return {"stored": stored, "missing_files": missing}
