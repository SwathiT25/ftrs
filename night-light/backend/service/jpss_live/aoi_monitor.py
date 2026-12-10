"""User-drawn AOIs for Change Detection: on-demand heat-map builds (drafts, NO alerts) and daily monitors (alerts).

registry   data/aoi_monitors.json   {"aois": [{id, name, monitor, polygon [[lat, lon]..], bounds [s, w, n, e], center [lat, lon], area_km2, created}]}
build      tools/change_pixel/aoi_build.py (a separate process; progress in data/aoi_build/<id>.json)
A draft is built once on request and shows its heat map without any alert. When the user adds it as a daily monitor it gets a name, its heat map is rebuilt
WITH alerts and the daily chain (which calls the change_pixel scripts for `config.monitored_regions()`) keeps it up to date from then on."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

ROOT = Path(os.environ.get("JPSS_PROJECT_ROOT", Path(__file__).resolve().parents[2]))
FILE = ROOT / "data" / "aoi_monitors.json"
PROG = ROOT / "data" / "aoi_build"
CP = ROOT / "tools" / "change_pixel"
WEB = ROOT / "outputs" / "change_pixel"
WORK = ROOT / "data" / "change_pixel"
ID_RE = re.compile(r"^aoi-[0-9a-f]{8}$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.\-]{0,38}[A-Za-z0-9]$|^[A-Za-z0-9]$")
MAX_HALF_KM = 48.0          # the cached grid is 100 km wide (change_pixel/config.py CONTEXT_HALF_KM)
MIN_AREA_KM2 = 1.5          # at least a few 742 m cells
COVERAGE = (-15.0, 25.0, 75.0, 180.0)   # south, west, north, east of the downloaded area
_lock = threading.Lock()
_procs: "dict[str, subprocess.Popen]" = {}


class AoiError(ValueError):
    """A problem the user can fix (shown in the page)."""


# ---------------------------------------------------------------- registry
def _read() -> "dict[str, Any]":
    try:
        d = json.loads(FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) and isinstance(d.get("aois"), list) else {"aois": []}
    except (OSError, ValueError):
        return {"aois": []}


def _write(d: "dict[str, Any]") -> None:
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
    tmp.replace(FILE)


def get(aoi_id: str) -> "Optional[dict[str, Any]]":
    return next((e for e in _read()["aois"] if e.get("id") == aoi_id), None)


def _preset_names() -> "list[str]":
    try:
        sys.path.insert(0, str(ROOT / "tools"))
        import region_night_quality as rq
        return [r[0] for r in rq.REGIONS]
    except Exception:  # noqa: BLE001
        return []


# ---------------------------------------------------------------- geometry
def geometry(latlngs: "list[list[float]]") -> "dict[str, Any]":
    pts = []
    for p in latlngs or []:
        try:
            lat, lon = float(p[0]), float(p[1])
        except (TypeError, ValueError, IndexError):
            raise AoiError("The drawn area has a bad point.")
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise AoiError("The drawn area has a point outside the world.")
        pts.append([round(lat, 5), round(lon, 5)])
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts.pop()
    if len(pts) < 3 or len(pts) > 400:
        raise AoiError("Draw an area with at least 3 corners.")
    s, n = min(p[0] for p in pts), max(p[0] for p in pts)
    w, e = min(p[1] for p in pts), max(p[1] for p in pts)
    lat0, lon0 = (s + n) / 2, (w + e) / 2
    h_km = (n - s) * 111.32
    w_km = (e - w) * 111.32 * math.cos(math.radians(lat0))
    if s < COVERAGE[0] or n > COVERAGE[2] or w < COVERAGE[1] or e > COVERAGE[3]:
        raise AoiError("The area is outside the downloaded satellite coverage (15°S–75°N, 25°E–180°E).")
    if max(h_km, w_km) / 2 > MAX_HALF_KM:
        raise AoiError(f"The area is too large ({w_km:.0f} × {h_km:.0f} km): the longest side must be at most {2 * MAX_HALF_KM:.0f} km.")
    # polygon area (shoelace on a local flat projection)
    xs = [(p[1] - lon0) * 111.32 * math.cos(math.radians(lat0)) for p in pts]
    ys = [(p[0] - lat0) * 111.32 for p in pts]
    area = abs(sum(xs[i] * ys[(i + 1) % len(pts)] - xs[(i + 1) % len(pts)] * ys[i] for i in range(len(pts)))) / 2
    if area < MIN_AREA_KM2:
        raise AoiError(f"The area is too small ({area:.1f} km²): draw at least {MIN_AREA_KM2:g} km².")
    return {"polygon": pts, "bounds": [round(s, 5), round(w, 5), round(n, 5), round(e, 5)], "center": [round(lat0, 5), round(lon0, 5)], "area_km2": round(area, 1)}


# ---------------------------------------------------------------- drafts, builds
def create_draft(latlngs: "list[list[float]]") -> "dict[str, Any]":
    g = geometry(latlngs)
    aid = "aoi-" + hashlib.sha1(json.dumps(g["polygon"]).encode()).hexdigest()[:8]
    with _lock:
        d = _read()
        cur = next((e for e in d["aois"] if e["id"] == aid), None)
        if cur:
            return cur
        entry = {"id": aid, "name": "", "monitor": False, **g, "created": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        d["aois"].append(entry)
        _write(d)
        return entry


def _alive(aid: str) -> bool:
    """A build of this AOI is running: started by this server, or by another process (its progress file is being updated)."""
    p = _procs.get(aid)
    if p and p.poll() is None:
        return True
    try:
        st = json.loads((PROG / f"{aid}.json").read_text())
        return st.get("state") in ("running", "queued") and time.time() - float(st.get("updated", 0)) < 90
    except (OSError, ValueError):
        return False


def start_build(aoi_id: str, stage: str = "all") -> "dict[str, Any]":
    if not ID_RE.match(aoi_id) or not get(aoi_id):
        raise AoiError("Unknown AOI.")
    with _lock:
        if _alive(aoi_id):
            return status(aoi_id)
        PROG.mkdir(parents=True, exist_ok=True)
        (PROG / f"{aoi_id}.json").write_text(json.dumps({"state": "queued", "step": "queued", "pct": 0, "updated": time.time(), "monitor": bool(get(aoi_id).get("monitor"))}))
        py = sys.executable
        cmd = ["nice", "-n", "10", py, str(CP / "aoi_build.py"), "--id", aoi_id, "--stage", stage, "--workers", "6"]
        env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONPATH": str(ROOT / "service"), "OMP_NUM_THREADS": "2", "OPENBLAS_NUM_THREADS": "2"}
        log = open(PROG / f"{aoi_id}.log", "ab")
        _procs[aoi_id] = subprocess.Popen(cmd, cwd=str(CP), env=env, stdout=log, stderr=subprocess.STDOUT)
    return status(aoi_id)


def status(aoi_id: str) -> "dict[str, Any]":
    if not ID_RE.match(aoi_id):
        raise AoiError("Unknown AOI.")
    try:
        st = json.loads((PROG / f"{aoi_id}.json").read_text())
    except (OSError, ValueError):
        st = {"state": "none", "step": "", "pct": 0}
    if st.get("state") in ("running", "queued") and not _alive(aoi_id):
        st.update(state="error", error="The build was interrupted (the server restarted). Submit again to continue; finished nights are kept.")
    e = get(aoi_id)
    st["aoi"] = e
    st["ready"] = (WEB / "heat" / f"{aoi_id}_aoi.json").exists() and st.get("state") != "running"
    return st


def promote(aoi_id: str, name: str) -> "dict[str, Any]":
    name = " ".join((name or "").split())
    if not NAME_RE.match(name):
        raise AoiError("Give the monitor a name of 1–40 letters, digits, spaces, '-', '_' or '.'.")
    with _lock:
        d = _read()
        e = next((x for x in d["aois"] if x["id"] == aoi_id), None)
        if not e:
            raise AoiError("Unknown AOI.")
        taken = {n.lower() for n in _preset_names()} | {x["name"].lower() for x in d["aois"] if x.get("monitor") and x["id"] != aoi_id and x.get("name")}
        if name.lower() in taken:
            raise AoiError(f"The name '{name}' is already used by another monitored site.")
        e["name"], e["monitor"] = name, True
        e["monitor_since"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        _write(d)
    try:
        from . import change_detection_store
        geom, _ = change_detection_store.latlngs_to_geojson(e["polygon"])
        change_detection_store.upsert_item(
            item_id=aoi_id,
            user_id="default",
            name=name,
            item_type="aoi",
            geometry=geom,
            use_custom_aoi=True,
            is_daily_monitor=True,
            status="active",
        )
    except Exception:
        pass
    start_build(aoi_id, stage="heat" if (WEB / "heat" / f"{aoi_id}_aoi.json").exists() else "all")      # rebuild the heat step WITH alerts (a draft has none)
    return {"id": aoi_id, "name": name, "monitor": True}


def monitors() -> "list[dict[str, Any]]":
    try:
        from . import change_detection_store
        rows = change_detection_store.list_items(item_type="aoi", is_daily_monitor=True)
        if rows:
            out = []
            for r in rows:
                ring = (r.get("geometry", {}).get("coordinates") or [[]])[0]
                poly = [[p[1], p[0]] for p in (ring[:-1] if len(ring) > 1 and ring[0] == ring[-1] else ring)]
                s, n = min(p[0] for p in poly), max(p[0] for p in poly)
                w, e = min(p[1] for p in poly), max(p[1] for p in poly)
                out.append({
                    "id": r["id"],
                    "name": r["name"],
                    "polygon": poly,
                    "bounds": [s, w, n, e],
                    "center": [round((s + n) / 2, 5), round((w + e) / 2, 5)],
                    "area_km2": None,
                    "created": r.get("created_at"),
                    "monitor_since": r.get("updated_at"),
                    "use_custom_aoi": True,
                })
            return out
    except Exception:
        pass
    out = []
    for e in _read()["aois"]:
        if e.get("monitor"):
            out.append({k: e.get(k) for k in ("id", "name", "polygon", "bounds", "center", "area_km2", "created", "monitor_since")})
    return out


def delete(aoi_id: str) -> "dict[str, Any]":
    if not ID_RE.match(aoi_id):
        raise AoiError("Unknown AOI.")
    with _lock:
        d = _read()
        e = next((x for x in d["aois"] if x["id"] == aoi_id), None)
        if not e:
            raise AoiError("Unknown AOI.")
        if _alive(aoi_id):
            raise AoiError("This AOI is being built right now; try again in a minute.")
        d["aois"] = [x for x in d["aois"] if x["id"] != aoi_id]
        _write(d)
    try:
        from . import change_detection_store
        change_detection_store.delete_item(aoi_id)
    except Exception:
        pass
    for p in (WEB / "heat" / aoi_id, WORK / "grid" / aoi_id, WORK / "quality" / aoi_id, WORK / "masks" / aoi_id):
        shutil.rmtree(p, ignore_errors=True)
    (WEB / "heat" / f"{aoi_id}_aoi.json").unlink(missing_ok=True)
    for f, key in ((WEB / "heat" / "regions.json", None), (WEB / "region_alerts.json", e.get("name"))):
        try:
            j = json.loads(f.read_text())
            if key is None:
                j = [x for x in j if x != aoi_id]
            elif key:
                for k in ("alerts", "region_events", "peak_table"):
                    j[k] = [x for x in j.get(k, []) if x.get("region") != key]
                j["observed_nights"] = {k: v for k, v in j.get("observed_nights", {}).items() if k != key}
            f.write_text(json.dumps(j))
        except (OSError, ValueError):
            pass
    return {"id": aoi_id, "deleted": True}
