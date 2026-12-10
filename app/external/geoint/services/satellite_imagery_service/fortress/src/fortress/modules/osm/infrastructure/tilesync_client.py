"""HTTP + read-only snapshot client for the standalone `osm_liveserver_nas` dashboard (:8094).

Reads `FORTRESS_OSM_TILESYNC_URL` when a live dashboard server is reachable; falls back to
read-only inspection of `osm_liveserver_nas/dashboard/static/changes/*.json` when offline.
Never writes to or modifies anything inside `osm_liveserver_nas`.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Optional

import httpx


class TileSyncUnavailable(RuntimeError):
    """Raised when neither the live tilesync server nor a local snapshot is available."""


class TileSyncBadRequest(RuntimeError):
    """Raised when the upstream tilesync service rejects parameters."""


REGIONS_META: tuple[dict[str, Any], ...] = (
    {"id": "central-america", "name": "Central America", "lat": 14.5, "lon": -86.5, "zoom": 6, "max_zoom": 16},
    {"id": "antarctica", "name": "Antarctica", "lat": -75.0, "lon": 0.0, "zoom": 3, "max_zoom": 16},
    {"id": "australia-oceania", "name": "Australia & Oceania", "lat": -25.0, "lon": 135.0, "zoom": 4, "max_zoom": 16},
    {"id": "south-america", "name": "South America", "lat": -15.0, "lon": -60.0, "zoom": 3, "max_zoom": 16},
    {"id": "africa", "name": "Africa", "lat": 2.0, "lon": 20.0, "zoom": 3, "max_zoom": 16},
    {"id": "asia", "name": "Asia", "lat": 34.0, "lon": 100.0, "zoom": 3, "max_zoom": 16},
    {"id": "north-america", "name": "North America", "lat": 39.8, "lon": -98.5, "zoom": 4, "max_zoom": 16},
    {"id": "europe", "name": "Europe", "lat": 48.5, "lon": 15.2, "zoom": 4, "max_zoom": 16},
)

VALID_REGION_IDS = frozenset(r["id"] for r in REGIONS_META)


def base_url() -> str:
    return os.environ.get("FORTRESS_OSM_TILESYNC_URL", "").strip().rstrip("/")


def _timeout() -> float:
    try:
        return max(1.0, min(float(os.environ.get("FORTRESS_OSM_TILESYNC_TIMEOUT", "6.0")), 30.0))
    except ValueError:
        return 6.0


def static_changes_dir() -> Optional[Path]:
    """Locate the read-only `dashboard/static/changes` snapshot directory if present."""
    explicit = os.environ.get("FORTRESS_OSM_TILESYNC_STATIC_DIR", "").strip()
    if explicit:
        p = Path(explicit).expanduser()
        return p if p.is_dir() else None
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "osm_liveserver_nas" / "dashboard" / "static" / "changes"
        if candidate.is_dir():
            return candidate
    return None


def _get(path: str, params: Optional[dict[str, str]] = None, expect_text: bool = False) -> Any:
    url = base_url()
    if not url:
        raise TileSyncUnavailable("FORTRESS_OSM_TILESYNC_URL is not configured.")
    try:
        resp = httpx.get(f"{url}{path}", params=params, timeout=_timeout())
    except httpx.HTTPError as exc:
        raise TileSyncUnavailable(f"Tilesync dashboard unreachable: {exc}") from exc
    if resp.status_code >= 500:
        raise TileSyncUnavailable(f"Tilesync server returned HTTP {resp.status_code}.")
    if resp.status_code >= 400:
        raise TileSyncBadRequest(resp.text[:300] or f"HTTP {resp.status_code}")
    return resp.text if expect_text else resp.json()


def _post(path: str, params: Optional[dict[str, str]] = None) -> dict[str, Any]:
    url = base_url()
    if not url:
        raise TileSyncUnavailable("FORTRESS_OSM_TILESYNC_URL is not configured.")
    try:
        resp = httpx.post(f"{url}{path}", params=params, timeout=_timeout())
    except httpx.HTTPError as exc:
        raise TileSyncUnavailable(f"Tilesync dashboard unreachable: {exc}") from exc
    if resp.status_code >= 500:
        raise TileSyncUnavailable(f"Tilesync server returned HTTP {resp.status_code}.")
    if resp.status_code >= 400:
        raise TileSyncBadRequest(resp.text[:300] or f"HTTP {resp.status_code}")
    return resp.json()


def _read_json(path: Path) -> Optional[dict[str, Any]]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def _snapshot_sequences(sdir: Path, region_id: str) -> list[dict[str, Any]]:
    prefix = f"{region_id}_"
    out: list[dict[str, Any]] = []
    for fpath in sorted(sdir.iterdir(), key=lambda p: p.name, reverse=True):
        fname = fpath.name
        if not fpath.is_file() or not fname.startswith(prefix) or not fname.endswith(".json"):
            continue
        seq = None
        date_str = None
        m = re.search(r"_diff_(\d+)_(\d{8})\.json$", fname)
        m_ts = re.search(r"_diff_(\d{8})_(\d{6})\.json$", fname)
        if m:
            seq = m.group(1)
            d = m.group(2)
            date_str = f"{d[:4]}-{d[4:6]}-{d[6:8]}"
        elif m_ts:
            d, t = m_ts.group(1), m_ts.group(2)
            date_str = f"{d[:4]}-{d[4:6]}-{d[6:8]} {t[:2]}:{t[2:4]}"
        elif fname.endswith("_latest.json"):
            meta = _read_json(fpath) or {}
            seq = meta.get("sequence")
            raw_date = meta.get("data_date") or meta.get("analyzed_at") or "Latest"
            date_str = str(raw_date).split(" ")[0]
        if fname.endswith("_latest.json"):
            label = f"{date_str} (Latest)" + (f" • #{seq}" if seq else "")
        elif seq:
            label = f"{date_str} • #{seq}"
        elif date_str:
            label = date_str
        else:
            label = fname
        out.append({"filename": fname, "is_latest": fname.endswith("_latest.json"), "sequence": seq, "label": label})
    return out


def _snapshot_regions(sdir: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for meta in REGIONS_META:
        rid = meta["id"]
        latest_path = sdir / f"{rid}_latest.json"
        data = _read_json(latest_path) if latest_path.is_file() else None
        out.append({
            "id": rid,
            "name": meta["name"],
            "status": "SNAPSHOT" if data else "OFFLINE",
            "local_seq": int(data["sequence"]) if data and str(data.get("sequence") or "").isdigit() else None,
            "local_date": str(data.get("analyzed_at") or "")[:10] if data else None,
            "remote_seq": None,
            "remote_date": None,
            "gap_days": 0,
            "catchup_range": f"#{data['sequence']}" if data and data.get("sequence") else "--",
            "catchup_desc": "Snapshot data" if data else "No local snapshot",
            "max_zoom": meta["max_zoom"],
            "prev_size": "--",
            "prev_date": "--",
            "increment_size": "--",
            "increment_bytes": 0,
            "current_size": "--",
            "current_date": str(data.get("analyzed_at") or "--") if data else "--",
            "diff_size": (data.get("diff_file") or {}).get("size_human", "--") if data else "--",
            "start_time": None,
            "end_time": None,
            "duration": "--",
            "run_status": "SNAPSHOT" if data else "NOT_CONNECTED",
            "mbtiles_size": "--",
            "last_modified": "--",
            "progress": 100 if data else 0,
            "map_url": f"/osm-tiles/styles/basic-preview/#{meta['zoom']}/{meta['lat']}/{meta['lon']}",
            "xray_url": None,
            "changes": data.get("summary") if data else None,
        })
    return out


def _snapshot_changes(sdir: Path, region: str = "all", filename: Optional[str] = None) -> dict[str, Any]:
    if filename:
        safe_name = Path(filename).name
        target = sdir / safe_name
        if target.is_file() and target.suffix == ".json":
            return _read_json(target) or {"region": region, "changed_features": []}
        raise TileSyncBadRequest(f"Snapshot file not found: {safe_name}")
    if region and region != "all":
        target = sdir / f"{region}_latest.json"
        if target.is_file():
            return _read_json(target) or {"region": region, "changed_features": []}
        return {
            "region": region,
            "error": f"No change log snapshot found for {region}.",
            "summary": {"total_changes": 0, "total_formatted": "0", "created": 0, "modified": 0, "deleted": 0},
            "changed_features": [],
        }
    candidates = sorted(sdir.glob("*_latest.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if candidates:
        return _read_json(candidates[0]) or {"region": region, "changed_features": []}
    return {"region": region, "changed_features": []}


def get_status() -> dict[str, Any]:
    try:
        data = _get("/api/status")
        return {**data, "connected": True, "snapshot_mode": False}
    except TileSyncUnavailable as exc:
        sdir = static_changes_dir()
        return {
            "connected": False,
            "snapshot_mode": bool(sdir),
            "error": str(exc),
            "pipeline_running": False,
            "cron_enabled": False,
            "cron_status": "Live tilesync server offline",
            "docker_tileserver": "UNKNOWN",
            "growth_summary": {"prev_total": "--", "curr_total": "--", "increment_total": "--", "increment_bytes": 0},
            "nas_storage": {"total": "--", "used": "--", "free": "--", "use_pct": "0%"},
            "progress": {"is_running": False, "completed_count": 0, "total_count": len(REGIONS_META), "pipeline_percent": 0, "pipeline_steps": []},
        }


def get_regions() -> dict[str, Any]:
    try:
        rows = _get("/api/regions")
        return {"connected": True, "snapshot_mode": False, "regions": rows if isinstance(rows, list) else []}
    except TileSyncUnavailable as exc:
        sdir = static_changes_dir()
        if sdir:
            return {"connected": False, "snapshot_mode": True, "error": str(exc), "regions": _snapshot_regions(sdir)}
        return {"connected": False, "snapshot_mode": False, "error": str(exc), "regions": []}


def get_sequences(region: str) -> dict[str, Any]:
    try:
        data = _get("/api/changes/sequences", {"region": region})
        return {**data, "connected": True, "snapshot_mode": False}
    except TileSyncUnavailable:
        sdir = static_changes_dir()
        if sdir:
            return {"region": region, "sequences": _snapshot_sequences(sdir, region), "connected": False, "snapshot_mode": True}
        return {"region": region, "sequences": [], "connected": False, "snapshot_mode": False}


def get_changes(region: str = "all", filename: Optional[str] = None) -> dict[str, Any]:
    params: dict[str, str] = {"region": region}
    if filename:
        params["file"] = Path(filename).name
    try:
        data = _get("/api/changes", params)
        return {**data, "connected": True, "snapshot_mode": False}
    except TileSyncUnavailable as exc:
        sdir = static_changes_dir()
        if sdir:
            return {**_snapshot_changes(sdir, region, filename), "connected": False, "snapshot_mode": True}
        return {"region": region, "error": str(exc), "changed_features": [], "connected": False, "snapshot_mode": False}


def get_logs() -> dict[str, Any]:
    try:
        data = _get("/api/logs")
        return {**data, "connected": True}
    except TileSyncUnavailable as exc:
        return {"connected": False, "log_file": None, "content": "", "error": str(exc)}


def get_report_csv() -> str:
    return _get("/api/report/csv", expect_text=True)


def start_pipeline(region: str = "all") -> dict[str, Any]:
    if region != "all" and region not in VALID_REGION_IDS:
        raise TileSyncBadRequest(f"Unknown continent region {region!r}.")
    return _post("/api/pipeline/start", {"region": region})


def stop_pipeline() -> dict[str, Any]:
    return _post("/api/pipeline/stop")
