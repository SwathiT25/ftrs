"""Regrid: bring the pictures of one day's scans of the monitored places from the older centred square to the tight grid, and redo what depends on them.

Why: a monitored place used to be downloaded as a centred ``n x n`` square (9 x 9 tiles for Dingxin). The tight grid keeps only the tile rows and
columns the circle touches (8 x 7). Every tight tile is already inside the square, and both sit on the same global XYZ grid, so no Planet request is needed.

For each picture the day's scans produced (monitored places only, never border blocks) this job:

1. moves the surplus tiles and a copy of the old mosaic to ``<backup dir>/manual/regrid-<stamp>/<picture id>/`` (nothing is deleted),
2. builds the mosaic again from the tight tiles (new PNG + PGW, swapped in with ``os.replace``),
3. fixes the database rows of that picture (tile rows, tile counts, coverage),
4. for every change result that used one of those pictures: queues a compare-two-dates scan for that place and those two dates, with e-mails off,
   and only when the new result exists removes the old result with its alerts (the in-app alert is created again by the new result). If the new
   result does not complete, the old one is put back unchanged.

It is idempotent: a picture that is already tight is left alone, and a run that stopped half way continues from where the database and the NAS say it is.
It runs inside the backend (the change-detection process and the database lock live there), once, when ``FORTRESS_REGRID_DATE`` (a UTC date such as
``2026-11-12``) is set; ``FORTRESS_REGRID_DRY_RUN=on`` only writes the plan. A report is written next to the database: ``regrid_<date>.json``.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from geoint.sdk.core import roots
from geoint.sdk.core.planet_adapter import _build_mosaic, aoi_tiles_around_circle
from geoint.sdk.core.ops_schema import with_ops_read, with_ops_write

logger = logging.getLogger("geoint.fortress.regrid")

DONE_STATUS = {"downloaded", "existing"}
TERMINAL_RUN_STATUS = {"completed", "completed_with_errors", "failed", "cancelled"}


@dataclass
class PicturePlan:
    imagery_run_id: str
    location_id: int
    location_name: str
    acquisition_date: str
    zoom: int
    folder: str
    tight: list[tuple[int, int]]
    keep: dict[tuple[int, int], str] = field(default_factory=dict)        # tight tile -> file on the NAS
    excess: list[tuple[int, int, str]] = field(default_factory=list)       # (x, y, file) the tight grid does not need
    action: str = "trim"                                                   # trim | already_tight | skip
    reason: str = ""
    old_grid: str = ""
    new_grid: str = ""

    def brief(self) -> dict[str, Any]:
        return {"imagery_run_id": self.imagery_run_id, "location_id": self.location_id, "place": self.location_name, "date": self.acquisition_date,
                "action": self.action, "reason": self.reason, "old_grid": self.old_grid, "new_grid": self.new_grid,
                "tiles_moved": len(self.excess) if self.action == "trim" else 0}


def _dims(tiles: list[tuple[int, int]] | set[tuple[int, int]]) -> str:
    xs = {x for x, _ in tiles}
    ys = {y for _, y in tiles}
    return f"{len(xs)}x{len(ys)}" if tiles else "0x0"


def _picture_folder(artifact_root: str, tile_files: list[str]) -> Path:
    """The date folder of a picture: the recorded folder, or - when the record points at the mosaic file instead (the catalog sync does that) - the folder
    its tile files sit in."""
    root = Path(artifact_root) if artifact_root else Path("")
    if artifact_root and root.is_dir():
        return root
    parents = {Path(f).parent for f in tile_files if f}
    return parents.pop() if len(parents) == 1 else root


def plan(created_on: date, path: Path | None = None) -> list[PicturePlan]:
    """What would change for the monitored-place pictures created on ``created_on`` (UTC date). Reads only."""

    def read(conn: Any) -> list[PicturePlan]:
        rows = conn.execute(
            """SELECT r.imagery_run_id, r.location_id, COALESCE(fl.location_name, ''), CAST(r.acquisition_date AS VARCHAR),
                      COALESCE(r.zoom_level, 15), COALESCE(r.artifact_root, ''), a.center_lat, a.center_lon, a.radius_m
                 FROM monitoring_imagery_runs r
                 JOIN monitoring_location_aois a ON a.aoi_id = r.aoi_id
                 LEFT JOIN monitoring_locations fl ON fl.location_id = r.location_id
                WHERE r.status = 'completed' AND r.location_id < ? AND CAST(r.created_at AS DATE) = ?
                ORDER BY r.location_id, r.acquisition_date""",
            [roots.BORDER_ID_BASE, created_on],
        ).fetchall()
        plans: list[PicturePlan] = []
        for run_id, location_id, name, acquired, zoom, folder, lat, lon, radius in rows:
            tiles = conn.execute(
                "SELECT x, y, file_path, status FROM monitoring_imagery_tiles WHERE imagery_run_id = ? AND z = ?", [run_id, int(zoom)]).fetchall()
            tight = aoi_tiles_around_circle(float(lat), float(lon), float(radius), int(zoom), mode="tight")[2]
            folder = str(_picture_folder(str(folder), [str(t[2] or "") for t in tiles]))
            item = PicturePlan(str(run_id), int(location_id), str(name), str(acquired), int(zoom), folder, tight)
            item.new_grid = _dims(tight)
            have = {(int(x), int(y)): (str(f or ""), str(s or "")) for x, y, f, s in tiles}
            item.old_grid = _dims(set(have))
            if not have:
                item.action, item.reason = "skip", "no tile records for this picture"
            elif not Path(folder).is_dir() or not roots.within_allowed(Path(folder)):
                item.action, item.reason = "skip", "picture folder is missing or outside the picture roots"
            else:
                # A cell with no record is one Planet had no scene for: it stays transparent, as in the original mosaic. A recorded tile that is not
                # a finished file on disk is a real problem, and the picture is left alone.
                broken = [t for t in tight if t in have and (have[t][1] not in DONE_STATUS or not Path(have[t][0]).is_file())]
                present = {t: have[t][0] for t in tight if t in have and t not in broken}
                if broken or not present:
                    item.action, item.reason = "skip", f"{len(broken)} recorded tile(s) the tight grid needs are not on disk; left untouched" if broken else "no tile of the tight grid is on disk"
                else:
                    item.keep = present
                    item.excess = sorted((x, y, have[(x, y)][0]) for (x, y) in have if (x, y) not in set(tight))
                    if not item.excess:
                        item.action, item.reason = "already_tight", "the picture already has only the tight tiles"
                    else:
                        item.reason = f"{len(item.excess)} surplus tile(s) move to the backup folder"
            plans.append(item)
        return plans

    return with_ops_read(read, path)


def _mosaic_files(p: PicturePlan) -> tuple[Path, Path]:
    mosaic_dir = Path(p.folder).parent / "mosaics"
    stem = f"mosaic_{p.acquisition_date}_zoom{p.zoom}"
    return mosaic_dir / f"{stem}.png", mosaic_dir / f"{stem}.pgw"


def apply_trim(p: PicturePlan, backup_dir: Path, path: Path | None = None) -> dict[str, Any]:
    """Trim one picture (see the module docstring). Safe to repeat: a tile that already moved is skipped and the mosaic and rows are redone."""
    if p.action != "trim":
        return {"imagery_run_id": p.imagery_run_id, "skipped": p.reason}
    target = backup_dir / p.imagery_run_id
    (target / "tiles").mkdir(parents=True, exist_ok=True)
    png, pgw = _mosaic_files(p)
    for source in (png, pgw):
        if source.is_file() and not (target / source.name).exists():
            shutil.copy2(source, target / source.name)             # the old mosaic, for a roll-back
    moved = 0
    for _x, _y, file in p.excess:
        source = Path(file)
        if source.is_file():
            shutil.move(str(source), str(target / "tiles" / source.name))
            moved += 1
    # the new mosaic from the tight tiles only, built beside the old one and swapped in
    scratch = png.parent / f".regrid-{p.imagery_run_id[:8]}"
    scratch.mkdir(parents=True, exist_ok=True)
    try:
        built_png, built_pgw, _cog, _bounds = _build_mosaic({t: Path(f) for t, f in p.keep.items()}, p.tight, scratch, p.zoom, p.acquisition_date)
        os.replace(built_png, png)
        os.replace(built_pgw, pgw)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    excess_keys = [[p.imagery_run_id, p.zoom, x, y] for x, y, _f in p.excess]
    count, present = len(p.tight), len(p.keep)                       # a cell Planet had no scene for is in the first number only, as in a normal scan

    def write(conn: Any) -> None:
        for key in excess_keys:
            conn.execute("DELETE FROM monitoring_imagery_tiles WHERE imagery_run_id = ? AND z = ? AND x = ? AND y = ?", key)
        conn.execute(
            """UPDATE monitoring_imagery_runs SET tile_count = ?, completed_tile_count = ?, failed_tile_count = 0, coverage_percent = ?
                WHERE imagery_run_id = ?""", [count, present, present * 100.0 / count, p.imagery_run_id])

    with_ops_write(write, path)
    return {"imagery_run_id": p.imagery_run_id, "moved": moved, "grid": p.new_grid, "mosaic": str(png)}


def _changes_using(imagery_ids: list[str], path: Path | None = None) -> list[dict[str, Any]]:
    if not imagery_ids:
        return []

    def read(conn: Any) -> list[dict[str, Any]]:
        rows = conn.execute(
            """SELECT change_run_id, location_id, CAST(before_date AS VARCHAR), CAST(after_date AS VARCHAR), model, output_root
                 FROM monitoring_change_runs
                WHERE status = 'completed' AND (before_imagery_run_id IN (SELECT UNNEST(?::VARCHAR[])) OR after_imagery_run_id IN (SELECT UNNEST(?::VARCHAR[])))
                ORDER BY location_id, after_date, before_date""", [imagery_ids, imagery_ids]).fetchall()
        return [{"change_run_id": str(r[0]), "location_id": int(r[1]), "before": str(r[2]), "after": str(r[3]), "model": str(r[4] or ""), "output_root": str(r[5] or "")}
                for r in rows]

    return with_ops_read(read, path)


def _has(conn: Any, table: str) -> bool:
    return int(conn.execute("SELECT COUNT(*) FROM information_schema.tables WHERE table_name = ?", [table]).fetchone()[0]) > 0


def _supersede(change_run_id: str, stamp: str, path: Path | None = None) -> str:
    """Make the old result invisible to the 'this pair is already done' check without deleting it: its model gets a marker. Returns the real model."""
    def write(conn: Any) -> str:
        model = str(conn.execute("SELECT model FROM monitoring_change_runs WHERE change_run_id = ?", [change_run_id]).fetchone()[0] or "")
        if "#regrid-" not in model:
            conn.execute("UPDATE monitoring_change_runs SET model = ? WHERE change_run_id = ?", [f"{model}#regrid-{stamp}", change_run_id])
        return model.split("#regrid-")[0]

    return with_ops_write(write, path)


def _restore(change_run_id: str, model: str, path: Path | None = None) -> None:
    with_ops_write(lambda conn: conn.execute("UPDATE monitoring_change_runs SET model = ? WHERE change_run_id = ?", [model, change_run_id]), path)


def _delete_change_results(change_ids: list[str], path: Path | None = None) -> None:
    """Remove old results with everything hanging off them (features, the main-table and catalog copies, alerts and the bell's copies)."""
    if not change_ids:
        return

    def delete(conn: Any) -> None:
        def cut(table: str, column: str) -> None:
            if _has(conn, table):
                conn.execute(f"DELETE FROM {table} WHERE {column} IN (SELECT UNNEST(?::VARCHAR[]))", [change_ids])

        cut("change_features", "change_id")
        cut("change_runs", "change_id")
        cut("catalog_changes", "change_id")
        cut("monitoring_change_features", "change_run_id")
        cut("monitoring_alerts", "change_run_id")
        if _has(conn, "monitoring_scan_items"):
            conn.execute("UPDATE monitoring_scan_items SET change_run_id = NULL WHERE change_run_id IN (SELECT UNNEST(?::VARCHAR[]))", [change_ids])
        cut("monitoring_change_runs", "change_run_id")

    with_ops_write(delete, path)
    try:
        from geoint.sdk.core.alerts_service import delete_fortress_alert_records

        delete_fortress_alert_records(change_ids)
    except Exception:  # noqa: BLE001 - the bell copy is a projection of monitoring_alerts
        logger.exception("Could not remove the bell copies of the replaced alerts")
    # the old output folders are left to the 48 h retention of the change-output folder


def _wait_for_run(run_id: str, timeout_s: float, path: Path | None = None) -> str:
    deadline = time.time() + timeout_s
    status = "queued"
    while time.time() < deadline:
        row = with_ops_read(lambda conn: conn.execute("SELECT status FROM monitoring_scan_runs WHERE run_id = ?", [run_id]).fetchone(), path)
        status = str(row[0]) if row else "missing"
        if status in TERMINAL_RUN_STATUS or status == "missing":
            return status
        time.sleep(5)
    return "timeout"


def _wait_for_change_service(timeout_s: float = 900) -> bool:
    """The change-detection process of this container is up when it answers at all (any HTTP status)."""
    import requests

    base = os.environ.get("GEOINT_CHANGE_DETECTION_URL", "http://127.0.0.1:8000").rstrip("/")
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            requests.get(base + "/", timeout=5)
            return True
        except requests.RequestException:
            time.sleep(5)
    return False


def rerun_changes(imagery_ids: list[str], stamp: str, report: dict[str, Any], path: Path | None = None, run_timeout_s: float = 3 * 3600) -> None:
    """Redo the change results that used a trimmed picture (see the module docstring)."""
    from fortress.modules.medium_resolution.daily_scan.application.pipeline import create_scan_run

    changes = _changes_using(imagery_ids, path)
    report["changes_found"] = len(changes)
    if not changes:
        return
    if not _wait_for_change_service():
        report["changes_error"] = "the change-detection process did not answer; the old results are untouched"
        return
    results: list[dict[str, Any]] = []
    pairs: dict[tuple[int, str, str], list[dict[str, Any]]] = {}
    for change in changes:
        pairs.setdefault((change["location_id"], change["before"], change["after"]), []).append(change)
    for number, ((location_id, before, after), olds) in enumerate(pairs.items(), start=1):
        entry: dict[str, Any] = {"location_id": location_id, "before": before, "after": after, "old": [o["change_run_id"] for o in olds]}
        models = {o["change_run_id"]: _supersede(o["change_run_id"], stamp, path) for o in olds}
        try:
            run_id = create_scan_run(
                date.fromisoformat(after), datetime.now(timezone.utc).replace(tzinfo=None), force=False, location_ids=[location_id],
                compare_two_dates=True, requested_before_date=date.fromisoformat(before), requested_after_date=date.fromisoformat(after),
                config_id=f"regrid:{stamp}:{number}", email_alerts=False)
            entry["scan_run"] = run_id
            status = _wait_for_run(run_id, run_timeout_s, path)
            entry["scan_status"] = status
            new = with_ops_read(lambda conn: conn.execute(
                """SELECT change_run_id FROM monitoring_scan_items WHERE run_id = ? AND status = 'completed' AND change_run_id IS NOT NULL""", [run_id]).fetchone(), path)
            new_id = str(new[0]) if new else ""
            fresh = bool(new_id) and new_id not in models
            if fresh:
                _delete_change_results(list(models), path)
                entry["new"] = new_id
                entry["outcome"] = "replaced"
            else:
                for old_id, model in models.items():
                    _restore(old_id, model, path)
                entry["outcome"] = "old result kept (the new run did not complete)"
        except Exception as exc:  # noqa: BLE001 - whatever went wrong, the old result goes back
            logger.exception("Regrid of the change %s -> %s for place %s failed", before, after, location_id)
            for old_id, model in models.items():
                _restore(old_id, model, path)
            entry["outcome"] = f"old result kept ({type(exc).__name__}: {exc})"
        results.append(entry)
        report["changes"] = results
        _write_report(report)


def _report_path(day: date, path: Path | None = None) -> Path:
    from geoint.sdk.core.master_db import master_db_path

    base = Path(path).parent if path else master_db_path().parent
    return base / f"regrid_{day.isoformat()}.json"


def _write_report(report: dict[str, Any]) -> None:
    try:
        target = Path(report["_report"])
        target.write_text(json.dumps({k: v for k, v in report.items() if k != "_report"}, indent=2, default=str), encoding="utf-8")
    except OSError:
        logger.exception("Could not write the regrid report")


def run(created_on: date, *, dry_run: bool = False, path: Path | None = None, backup_root: Path | None = None, with_changes: bool = True) -> dict[str, Any]:
    """Plan, then (unless ``dry_run``) trim every picture and redo the change results that used them. Returns the report (also saved as JSON)."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    report: dict[str, Any] = {"date": created_on.isoformat(), "stamp": stamp, "dry_run": dry_run, "_report": str(_report_path(created_on, path)), "started": stamp}
    plans = plan(created_on, path)
    report["pictures"] = [p.brief() for p in plans]
    _write_report(report)
    if dry_run:
        return report
    backup_dir = (backup_root or Path(os.environ.get("GEOINT_BACKUP_DIR", "/data/backups")) / "manual") / f"regrid-{stamp}"
    report["backup_dir"] = str(backup_dir)
    trimmed: list[str] = []
    results: list[dict[str, Any]] = []
    for p in plans:
        if p.action != "trim":
            continue
        try:
            results.append(apply_trim(p, backup_dir, path))
            trimmed.append(p.imagery_run_id)
        except Exception as exc:  # noqa: BLE001 - one picture failing must not stop the others; it stays as it was or is repeated next time
            logger.exception("Regrid of picture %s failed", p.imagery_run_id)
            results.append({"imagery_run_id": p.imagery_run_id, "error": f"{type(exc).__name__}: {exc}"})
        report["trimmed"] = results
        _write_report(report)
    if with_changes and trimmed:
        rerun_changes(trimmed, stamp, report, path)
    report["finished"] = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    _write_report(report)
    return report


def run_if_requested() -> None:
    """Start-up hook: runs once for ``FORTRESS_REGRID_DATE`` (a done-marker next to the database stops a second run)."""
    raw = os.environ.get("FORTRESS_REGRID_DATE", "").strip()
    if not raw:
        return
    try:
        day = date.fromisoformat(raw)
    except ValueError:
        logger.error("FORTRESS_REGRID_DATE=%r is not a date (YYYY-MM-DD); regrid skipped", raw)
        return
    dry = os.environ.get("FORTRESS_REGRID_DRY_RUN", "").strip().lower() in {"1", "true", "yes", "on"}
    marker = _report_path(day).with_name(f".regrid_{day.isoformat()}.done")
    if marker.exists() and not dry:
        logger.info("Regrid for %s already done (%s); nothing to do", day, marker.name)
        return
    time.sleep(float(os.environ.get("FORTRESS_REGRID_START_DELAY_SECONDS", "60")))       # let the schema, the scheduler and the NAS check settle
    logger.info("Regrid for %s starting (dry run: %s)", day, dry)
    try:
        report = run(day, dry_run=dry)
        failed = [r for r in report.get("trimmed", []) if r.get("error")]
        if not dry and not failed and "changes_error" not in report:
            marker.write_text(json.dumps({"done": report.get("finished")}), encoding="utf-8")
        logger.info("Regrid for %s finished: %s picture(s) trimmed, %s failed", day, len(report.get("trimmed", [])), len(failed))
    except Exception:  # noqa: BLE001 - never let a maintenance job take the backend down
        logger.exception("Regrid for %s failed", day)


def start_in_background() -> threading.Thread | None:
    if not os.environ.get("FORTRESS_REGRID_DATE", "").strip():
        return None
    thread = threading.Thread(target=run_if_requested, name="fortress-regrid", daemon=True)
    thread.start()
    return thread
