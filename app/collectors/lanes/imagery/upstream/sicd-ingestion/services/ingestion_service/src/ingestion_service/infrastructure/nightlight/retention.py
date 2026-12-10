"""90-day (3-month) storage retention for downloaded night-light granules.

Nothing is ever deleted automatically: dates older than ``retention_days`` (default 90) with raw
or screened granules on disk are marked ``pending`` for operator review in Data Hub. An operator
chooses per date (or in bulk) whether to **keep** (exempted from pending review) or **delete**
raw/preprocessed granules while leaving processed nightly GeoTIFF products and DB history intact.
"""
from __future__ import annotations

import json
import re
import shutil
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Optional

from . import paths as nl_paths

RETENTION_DAYS = 90
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_STAMP_RE = re.compile(r"_(\d{8})(?:_radiance\.tif|\.json)$", re.I)
_STATE_FILE = "retention_decisions.json"
_RAW_BASES = ("raw", "preprocessed")


def _parse_date(day: str) -> date:
    if not _DATE_RE.fullmatch(day):
        raise ValueError(f"date must be YYYY-MM-DD (got {day!r})")
    return date.fromisoformat(day)


def _dir_size(path: Path) -> tuple[int, int]:
    total = files = 0
    if not path.is_dir():
        return 0, 0
    for f in path.rglob("*"):
        if f.is_file():
            files += 1
            try:
                total += f.stat().st_size
            except OSError:
                pass
    return total, files


def _load_state(data_dir: Path) -> dict[str, Any]:
    path = data_dir / _STATE_FILE
    if not path.is_file():
        return {"decisions": {}, "freed_bytes": 0, "deleted_files": 0}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"decisions": {}, "freed_bytes": 0, "deleted_files": 0}
    return {
        "decisions": dict(raw.get("decisions") or {}),
        "freed_bytes": int(raw.get("freed_bytes") or 0),
        "deleted_files": int(raw.get("deleted_files") or 0),
    }


def _save_state(data_dir: Path, state: dict[str, Any]) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    tmp = data_dir / f"{_STATE_FILE}.tmp"
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(data_dir / _STATE_FILE)


def _scan_raw(data_dir: Path) -> dict[str, dict[str, Any]]:
    by_day: dict[str, dict[str, Any]] = {}
    nights_root = data_dir / "nights"
    if nights_root.is_dir():
        for ydir in nights_root.iterdir():
            if not ydir.is_dir():
                continue
            for ndir in ydir.iterdir():
                if not ndir.is_dir() or not _DATE_RE.fullmatch(ndir.name):
                    continue
                pdir = ndir / "passes"
                if not pdir.is_dir():
                    continue
                for pass_dir in pdir.iterdir():
                    if not pass_dir.is_dir():
                        continue
                    b, n = _dir_size(pass_dir)
                    if n == 0 and b == 0:
                        continue
                    rec = by_day.setdefault(ndir.name, {"raw_bytes": 0, "raw_files": 0, "processed_bytes": 0, "processed_files": 0, "satellites": set()})
                    rec["raw_bytes"] += b
                    rec["raw_files"] += n
                    pm = nl_paths.PASS_DIR_RE.match(pass_dir.name)
                    if pm:
                        rec["satellites"].add(pm.group(3).lower())
                    else:
                        for f in pass_dir.glob("*.nc"):
                            gm = nl_paths.UNIFIED_GRANULE_RE.match(f.name)
                            if gm:
                                rec["satellites"].add(gm.group(1).lower())
    for base_name in _RAW_BASES:
        base = data_dir / base_name
        if not base.is_dir():
            continue
        for kind_dir in base.iterdir():
            if not kind_dir.is_dir():
                continue
            for sat_dir in kind_dir.iterdir():
                if not sat_dir.is_dir():
                    continue
                sat = sat_dir.name.lower()
                for day_dir in sat_dir.iterdir():
                    if not day_dir.is_dir() or not _DATE_RE.fullmatch(day_dir.name):
                        continue
                    b, n = _dir_size(day_dir)
                    if n == 0 and b == 0:
                        continue
                    rec = by_day.setdefault(day_dir.name, {"raw_bytes": 0, "raw_files": 0, "processed_bytes": 0, "processed_files": 0, "satellites": set()})
                    rec["raw_bytes"] += b
                    rec["raw_files"] += n
                    rec["satellites"].add(sat)
    return by_day


def _scan_processed(root_dir: Optional[Path], by_day: dict[str, dict[str, Any]]) -> None:
    if not root_dir or not root_dir.is_dir():
        return
    nights_root = root_dir / "nights"
    if nights_root.is_dir():
        for tif in nights_root.rglob("*_radiance.tif"):
            if not tif.is_file():
                continue
            parsed = nl_paths.parse_tif_name(tif.name)
            if not parsed:
                continue
            sat, day = parsed
            rec = by_day.setdefault(day, {"raw_bytes": 0, "raw_files": 0, "processed_bytes": 0, "processed_files": 0, "satellites": set()})
            rec["processed_files"] += 1
            try:
                rec["processed_bytes"] += tif.stat().st_size
            except OSError:
                pass
            rec["satellites"].add(sat)
    nightly = root_dir / "nightly"
    if nightly.is_dir():
        for f in nightly.rglob("vnl_*_radiance.tif"):
            if not f.is_file():
                continue
            m = _STAMP_RE.search(f.name)
            if not m:
                continue
            st = m.group(1)
            day = f"{st[:4]}-{st[4:6]}-{st[6:8]}"
            sat = f.name.split("_")[1].lower() if "_" in f.name else ""
            rec = by_day.setdefault(day, {"raw_bytes": 0, "raw_files": 0, "processed_bytes": 0, "processed_files": 0, "satellites": set()})
            rec["processed_files"] += 1
            try:
                rec["processed_bytes"] += f.stat().st_size
            except OSError:
                pass
            if sat:
                rec["satellites"].add(sat)
    for rel_dir in (root_dir / "pngs_bright", root_dir / "pngs_masks" / "cloud", root_dir / "pngs_masks" / "quality"):
        if not rel_dir.is_dir():
            continue
        for f in rel_dir.glob("*.png"):
            if f.is_file() and _DATE_RE.fullmatch(f.stem):
                rec = by_day.setdefault(f.stem, {"raw_bytes": 0, "raw_files": 0, "processed_bytes": 0, "processed_files": 0, "satellites": set()})
                rec["processed_files"] += 1
                try:
                    rec["processed_bytes"] += f.stat().st_size
                except OSError:
                    pass


def scan(data_dir: Optional[str], root_dir: Optional[str] = None, retention_days: int = RETENTION_DAYS, today: Optional[date] = None) -> dict[str, Any]:
    """Scan nightly raw granules and processed outputs by date and classify 90-day retention status."""
    days = max(1, int(retention_days))
    ref_day = today or datetime.now(timezone.utc).date()
    if not data_dir:
        return {
            "configured": False,
            "retention_days": days,
            "metrics": {"pending": 0, "total_bytes": 0, "raw_bytes": 0, "processed_bytes": 0, "kept": 0, "freed_bytes": 0, "dates_total": 0},
            "dates": [],
        }
    dpath = Path(data_dir)
    state = _load_state(dpath)
    decisions: dict[str, dict[str, Any]] = state["decisions"]
    by_day = _scan_raw(dpath)
    _scan_processed(Path(root_dir) if root_dir else None, by_day)

    rows: list[dict[str, Any]] = []
    pending = kept = 0
    total_raw = total_proc = 0
    for day, rec in sorted(by_day.items()):
        age = max(0, (ref_day - _parse_date(day)).days)
        dec = decisions.get(day)
        raw_b, proc_b = int(rec["raw_bytes"]), int(rec["processed_bytes"])
        total_raw += raw_b
        total_proc += proc_b
        if dec and dec.get("status") == "kept":
            status = "kept"
            kept += 1
        elif age >= days and rec["raw_files"] > 0:
            status = "pending"
            pending += 1
        elif rec["raw_files"] > 0:
            status = "active"
        else:
            status = "processed_only"
        rows.append({
            "date": day,
            "age_days": age,
            "satellites": sorted(rec["satellites"]),
            "raw_bytes": raw_b,
            "raw_files": int(rec["raw_files"]),
            "processed_bytes": proc_b,
            "processed_files": int(rec["processed_files"]),
            "total_bytes": raw_b + proc_b,
            "status": status,
            "decision_at": dec.get("at") if dec else None,
            "decision_by": dec.get("by") if dec else None,
        })
    return {
        "configured": True,
        "retention_days": days,
        "metrics": {
            "pending": pending,
            "total_bytes": total_raw + total_proc,
            "raw_bytes": total_raw,
            "processed_bytes": total_proc,
            "kept": kept,
            "freed_bytes": int(state["freed_bytes"]),
            "dates_total": len(rows),
        },
        "dates": rows,
    }


def _delete_day_raw(data_dir: Path, day: str) -> tuple[int, int]:
    """Delete raw pass folders (``nights/<YYYY>/<day>/passes/`` and any legacy day dirs) for one validated YYYY-MM-DD night."""
    _parse_date(day)
    freed = deleted = 0
    ndir = nl_paths.night_dir(data_dir, day)
    pdir = nl_paths.passes_dir(data_dir, day)
    if pdir.is_dir() and pdir.resolve().parent == ndir.resolve():
        b, n = _dir_size(pdir)
        shutil.rmtree(pdir)
        freed += b
        deleted += n
    for base_name in _RAW_BASES:
        base = data_dir / base_name
        if not base.is_dir():
            continue
        for kind_dir in base.iterdir():
            if not kind_dir.is_dir():
                continue
            for sat_dir in kind_dir.iterdir():
                target = sat_dir / day
                if target.is_dir() and target.resolve().parent == sat_dir.resolve():
                    b, n = _dir_size(target)
                    shutil.rmtree(target)
                    freed += b
                    deleted += n
    return freed, deleted


def decide(data_dir: Optional[str], day: str, action: str, *, actor: str = "operator", retention_days: int = RETENTION_DAYS, root_dir: Optional[str] = None,
           today: Optional[date] = None) -> dict[str, Any]:
    """Record a 'keep' override or 'delete' raw granules for a single date, then return updated scan state."""
    if not data_dir:
        raise ValueError("INGEST_NIGHTLIGHT_DATA is not configured")
    _parse_date(day)
    if action not in ("keep", "delete"):
        raise ValueError("action must be 'keep' or 'delete'")
    dpath = Path(data_dir)
    state = _load_state(dpath)
    now_iso = datetime.now(timezone.utc).isoformat()
    freed = deleted = 0
    if action == "keep":
        state["decisions"][day] = {"status": "kept", "at": now_iso, "by": actor}
    else:
        freed, deleted = _delete_day_raw(dpath, day)
        state["decisions"].pop(day, None)
        state["freed_bytes"] = int(state["freed_bytes"]) + freed
        state["deleted_files"] = int(state["deleted_files"]) + deleted
    _save_state(dpath, state)
    res = scan(data_dir, root_dir=root_dir, retention_days=retention_days, today=today)
    return {**res, "action": action, "affected_dates": [day], "freed_now_bytes": freed, "deleted_now_files": deleted}


def decide_all(data_dir: Optional[str], action: str, *, actor: str = "operator", retention_days: int = RETENTION_DAYS, root_dir: Optional[str] = None,
               today: Optional[date] = None) -> dict[str, Any]:
    """Apply 'keep' or 'delete' across all dates currently marked 'pending' (> retention_days old)."""
    if not data_dir:
        raise ValueError("INGEST_NIGHTLIGHT_DATA is not configured")
    if action not in ("keep", "delete"):
        raise ValueError("action must be 'keep' or 'delete'")
    current = scan(data_dir, root_dir=root_dir, retention_days=retention_days, today=today)
    targets = [r["date"] for r in current["dates"] if r["status"] == "pending"]
    dpath = Path(data_dir)
    state = _load_state(dpath)
    now_iso = datetime.now(timezone.utc).isoformat()
    freed = deleted = 0
    for day in targets:
        if action == "keep":
            state["decisions"][day] = {"status": "kept", "at": now_iso, "by": actor}
        else:
            f, n = _delete_day_raw(dpath, day)
            freed += f
            deleted += n
            state["decisions"].pop(day, None)
    if action == "delete":
        state["freed_bytes"] = int(state["freed_bytes"]) + freed
        state["deleted_files"] = int(state["deleted_files"]) + deleted
    _save_state(dpath, state)
    res = scan(data_dir, root_dir=root_dir, retention_days=retention_days, today=today)
    return {**res, "action": action, "affected_dates": targets, "freed_now_bytes": freed, "deleted_now_files": deleted}
