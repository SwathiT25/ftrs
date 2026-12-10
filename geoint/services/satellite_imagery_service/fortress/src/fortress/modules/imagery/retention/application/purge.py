"""Delete what scans produced: run and item records, picture and change records, alerts (also the bell's copies), the copies a monitored place's result
has in the shared catalog and the main results tables, and the picture files. Used for the scans of one operation and for one daily scan run.

The operation itself and its targets are not touched. A picture shared with a scan that stays (a later scan that reused it as its before or after picture) is
kept, with its files, so nothing that remains ever points at a missing file.
"""
from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Any

from geoint.sdk.core import roots
from geoint.sdk.core.ops_schema import with_ops_read, with_ops_write

logger = logging.getLogger("geoint.fortress.purge")


class PurgeError(ValueError):
    pass


# A place added through the screen is visible in the timeline before its first picture because the catalog marks it "ui". The first live picture makes
# the catalog mark it "mixed"; when that picture is deleted the place would drop out of the timeline, so such a place gets "ui" back.
RESTORE_UI_PLACES_SQL = """UPDATE catalog_locations SET source = 'ui'
     WHERE source = 'mixed'
       AND location_id IN (SELECT location_id FROM monitoring_locations WHERE source = 'ui')
       AND NOT EXISTS (SELECT 1 FROM catalog_mosaics m WHERE m.location_id = catalog_locations.location_id)
       AND NOT EXISTS (SELECT 1 FROM catalog_changes c WHERE c.location_id = catalog_locations.location_id)"""


def restore_ui_places(conn: Any) -> None:
    for table in ("catalog_locations", "catalog_mosaics", "catalog_changes"):
        if int(conn.execute("SELECT COUNT(*) FROM information_schema.tables WHERE table_name = ?", [table]).fetchone()[0]) == 0:
            return
    conn.execute(RESTORE_UI_PLACES_SQL)


def _ids(rows: list[Any]) -> list[str]:
    return [str(r[0]) for r in rows if r and r[0] is not None]


def purge_operation_runs(operation_id: str) -> dict[str, Any]:
    prefix = f"operation:{operation_id}:"
    runs = _ids(with_ops_read(lambda conn: conn.execute("SELECT run_id FROM monitoring_scan_runs WHERE starts_with(config_id, ?)", [prefix]).fetchall()))
    return purge_runs(runs, operation_id)


def purge_run(run_id: str) -> dict[str, Any]:
    """Delete one scan run (for example a daily scan) and everything it produced."""
    return purge_runs([str(run_id)], None)


def purge_runs(runs: list[str], operation_id: str | None) -> dict[str, Any]:
    def plan(conn: Any) -> dict[str, Any]:
        runs_found = _ids(conn.execute("SELECT run_id FROM monitoring_scan_runs WHERE run_id IN (SELECT UNNEST(?::VARCHAR[]))", [runs or [""]]).fetchall())
        if not runs_found:
            return {"runs": []}
        runs_in = runs_found
        busy = conn.execute("SELECT COUNT(*) FROM monitoring_scan_runs WHERE run_id IN (SELECT UNNEST(?::VARCHAR[])) AND status IN ('queued', 'running', 'paused')", [runs_in]).fetchone()[0]
        if busy:
            raise PurgeError("A scan of this operation is still queued or running. Wait for it to finish, or cancel it.")
        items = _ids(conn.execute("SELECT item_id FROM monitoring_scan_items WHERE run_id IN (SELECT UNNEST(?::VARCHAR[]))", [runs_in]).fetchall())
        changes = set(_ids(conn.execute("SELECT change_run_id FROM monitoring_scan_items WHERE run_id IN (SELECT UNNEST(?::VARCHAR[])) AND change_run_id IS NOT NULL", [runs_in]).fetchall()))
        changes |= set(_ids(conn.execute("SELECT change_run_id FROM monitoring_change_runs WHERE scan_item_id IN (SELECT UNNEST(?::VARCHAR[]))", [items]).fetchall()))
        changes = sorted(changes)
        reviewed = 0
        for table in ("monitoring_review_samples", "monitoring_approved_results"):
            try:
                reviewed += int(conn.execute(f"SELECT COUNT(*) FROM {table} WHERE change_run_id IN (SELECT UNNEST(?::VARCHAR[]))", [changes]).fetchone()[0])
            except Exception:  # noqa: BLE001 - a table that does not exist has no rows to protect
                continue
        if reviewed:
            raise PurgeError("Some of these results have been reviewed or corrected by a person; they are not deleted.")
        imagery = conn.execute("SELECT imagery_run_id, artifact_root, acquisition_date, zoom_level, mosaic_id FROM monitoring_imagery_runs WHERE scan_item_id IN (SELECT UNNEST(?::VARCHAR[]))", [items or [""]]).fetchall()
        used_elsewhere: set[str] = set()
        for row in conn.execute(
                """SELECT before_imagery_run_id, after_imagery_run_id FROM monitoring_change_runs
                    WHERE change_run_id NOT IN (SELECT UNNEST(?::VARCHAR[]))""", [changes or [""]]).fetchall():
            used_elsewhere.update(str(v) for v in row if v)
        for row in conn.execute("SELECT imagery_run_id FROM monitoring_scan_items WHERE imagery_run_id IS NOT NULL AND run_id NOT IN (SELECT UNNEST(?::VARCHAR[]))", [runs_in]).fetchall():
            used_elsewhere.add(str(row[0]))
        outputs = [str(r[0]) for r in conn.execute("SELECT output_root FROM monitoring_change_runs WHERE change_run_id IN (SELECT UNNEST(?::VARCHAR[])) AND output_root IS NOT NULL", [changes or [""]]).fetchall() if r[0]]
        return {"runs": runs_found, "items": items, "changes": changes, "imagery": [r for r in imagery if str(r[0]) not in used_elsewhere],
                "kept_imagery": [str(r[0]) for r in imagery if str(r[0]) in used_elsewhere], "outputs": outputs}

    found = with_ops_read(plan)
    runs, items, changes = found["runs"], found.get("items", []), found.get("changes", [])
    if not runs:
        return {"runs": 0, "items": 0, "change_results": 0, "alerts": 0, "bell_alerts": 0, "imagery": 0, "files_removed": 0}
    imagery_ids = [str(r[0]) for r in found["imagery"]]

    def delete(conn: Any) -> int:
        def cut(sql: str, ids: list[str]) -> None:
            if ids:
                conn.execute(sql, [ids])

        def has(table: str) -> bool:
            return int(conn.execute("SELECT COUNT(*) FROM information_schema.tables WHERE table_name = ?", [table]).fetchone()[0]) > 0

        alerts = int(conn.execute("SELECT COUNT(*) FROM monitoring_alerts WHERE change_run_id IN (SELECT UNNEST(?::VARCHAR[]))", [changes or [""]]).fetchone()[0])
        # The copies a monitored place's result has in the main results tables and in the shared catalog (a border block has none of these).
        if has("change_features"):
            cut("DELETE FROM change_features WHERE change_id IN (SELECT UNNEST(?::VARCHAR[]))", changes)
        if has("change_runs"):
            cut("DELETE FROM change_runs WHERE change_id IN (SELECT UNNEST(?::VARCHAR[]))", changes)
        if has("catalog_changes"):
            cut("DELETE FROM catalog_changes WHERE change_id IN (SELECT UNNEST(?::VARCHAR[]))", changes)
        if has("catalog_mosaics"):
            mosaic_ids = [int(r[4]) for r in found["imagery"] if r[4] is not None]
            mine = [str(r[0]) for r in found["imagery"]]
            if mosaic_ids:      # a catalog picture another scan's record still points at stays
                keep = {int(r[0]) for r in conn.execute("SELECT mosaic_id FROM monitoring_imagery_runs WHERE mosaic_id IN (SELECT UNNEST(?::BIGINT[])) AND imagery_run_id NOT IN (SELECT UNNEST(?::VARCHAR[]))", [mosaic_ids, mine]).fetchall()}
                cut("DELETE FROM catalog_mosaics WHERE mosaic_id IN (SELECT UNNEST(?::BIGINT[]))", [m for m in mosaic_ids if m not in keep])
            cut("DELETE FROM catalog_mosaics WHERE imagery_run_id IN (SELECT UNNEST(?::VARCHAR[]))", mine)
        restore_ui_places(conn)
        cut("DELETE FROM monitoring_change_features WHERE change_run_id IN (SELECT UNNEST(?::VARCHAR[]))", changes)
        cut("DELETE FROM monitoring_alerts WHERE change_run_id IN (SELECT UNNEST(?::VARCHAR[]))", changes)
        cut("DELETE FROM monitoring_change_runs WHERE change_run_id IN (SELECT UNNEST(?::VARCHAR[]))", changes)
        cut("DELETE FROM monitoring_scan_stage_log WHERE run_id IN (SELECT UNNEST(?::VARCHAR[]))", runs)
        cut("DELETE FROM monitoring_scan_control WHERE run_id IN (SELECT UNNEST(?::VARCHAR[]))", runs)
        cut("DELETE FROM monitoring_imagery_tiles WHERE imagery_run_id IN (SELECT UNNEST(?::VARCHAR[]))", imagery_ids)
        cut("DELETE FROM monitoring_imagery_runs WHERE imagery_run_id IN (SELECT UNNEST(?::VARCHAR[]))", imagery_ids)
        cut("DELETE FROM monitoring_scan_items WHERE run_id IN (SELECT UNNEST(?::VARCHAR[]))", runs)
        cut("DELETE FROM monitoring_missing_reports WHERE run_id IN (SELECT UNNEST(?::VARCHAR[]))", runs)
        cut("DELETE FROM monitoring_scan_runs WHERE run_id IN (SELECT UNNEST(?::VARCHAR[]))", runs)
        if operation_id:
            conn.execute("UPDATE fortress_operations SET last_run_id = NULL, last_run_at = NULL WHERE operation_id = ?", [operation_id])
            conn.execute("UPDATE fortress_operation_targets SET last_queued_at = NULL WHERE operation_id = ?", [operation_id])
        return alerts

    alerts = with_ops_write(delete)
    bell = 0
    try:
        from geoint.sdk.core.alerts_service import delete_fortress_alert_records

        bell = delete_fortress_alert_records(changes)
    except Exception:  # noqa: BLE001 - the bell copy is a projection; the authoritative records are gone
        logger.exception("Could not remove the bell copies of the deleted alerts")

    removed = 0
    folders: list[Path] = []
    for _id, root, acquired, zoom, _mosaic in found["imagery"]:
        folder = Path(str(root or ""))
        if folder.name and roots.within_allowed(folder) and folder.is_dir():
            folders.append(folder)
            for suffix in (".png", ".pgw"):
                mosaic = folder.parent / "mosaics" / f"mosaic_{acquired}_zoom{int(zoom or 15)}{suffix}"
                if mosaic.is_file():
                    mosaic.unlink()
                    removed += 1
    for folder in folders:
        shutil.rmtree(folder, ignore_errors=True)
        removed += 1
    change_root = Path(__import__("os").environ.get("FORTRESS_CHANGE_OUTPUT_ROOT", "/app/fortress/change-outputs")).expanduser().resolve()
    for output in found["outputs"]:
        path = Path(output).resolve()
        try:
            path.relative_to(change_root)
        except ValueError:
            continue
        if path != change_root and path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
            removed += 1
    return {"runs": len(runs), "items": len(items), "change_results": len(changes), "alerts": alerts, "bell_alerts": bell, "imagery": len(imagery_ids),
            "kept_imagery": len(found["kept_imagery"]), "files_removed": removed}
