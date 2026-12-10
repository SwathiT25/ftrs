"""The API behind the "OSM Border Monitering" screen (frontend/geoint/public/osm-monitor), under /fortress/osm-monitor/api.

The screen is the standalone border monitor's own page, kept as it was; this is the same set of calls (health, summary, changes, changes.geojson, export/csv, alerts, run,
backfill, test-alert, clear-alerts, seed-sample) answered from GeoInt's OSM data instead of the standalone's database, behind GeoInt's sign-in and access rules.

* a "region" is a watched area (the configured regions, and the places when those are watched too); "All" is everything the person may see
* alerts are worked out from the stored edits with the same rules the bell uses (sensitive tag, displacement, bulk edit) plus problems reading an area
* Demo Data is shown for 30 minutes from a separate table: it never reaches the real tables, the alerts, the bell or an export
* Scan Now / Back-fill ask the ingestion container (the only part that talks to OpenStreetMap); nothing here touches the internet
"""
from __future__ import annotations

import csv
import io
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from geoint.sdk import scope as _scope
from fortress.modules.imagery.feeds.infrastructure import control_client as cc
from fortress.modules.osm.application import monitor_compare, monitor_facts, monitor_health as mh
from fortress.modules.osm.application import service
from fortress.modules.osm.domain import rules
from fortress.modules.osm.infrastructure import store

logger = logging.getLogger("geoint.fortress.osm.monitor")
router = APIRouter(prefix="/fortress/osm-monitor/api", tags=["fortress-osm-monitor"])

POLL_HOURS = 24.0
DEMO_MINUTES = 30
KINDS = {"All", "Sensitive", "ADDED", "CHANGED", "REMOVED"}
RULE_LABEL = {rules.RULE_SENSITIVE: "Sensitive tag change", rules.RULE_DISPLACEMENT: "Physical Boundary Displacement", rules.RULE_BULK: "Bulk edit", rules.RULE_PIPELINE: "Monitor problem"}


# ------------------------------------------------------------------------------------------------------------------------------ short cache
_ttl_cache: dict[tuple, tuple[float, Any]] = {}


def _cached(key: tuple, build: Any, ttl: float = 20.0) -> Any:
    """Alerts and the past-vs-now comparison are worked out from tens of thousands of stored edits; the page asks again every 30 seconds. Keep each answer a few seconds
    (per person scope), and drop it whenever the stored data changes (`_ttl_cache.clear()` is called after a run closes, a purge and a demo/clear action)."""
    key = (*key, store.VERSION[0])
    hit = _ttl_cache.get(key)
    if hit and time.monotonic() - hit[0] < ttl:
        return hit[1]
    value = build()
    if len(_ttl_cache) > 200:
        _ttl_cache.clear()
    _ttl_cache[key] = (time.monotonic(), value)
    return value


# ------------------------------------------------------------------------------------------------------------------------------ who sees what
def _actor() -> str:
    return _scope.current_actor("api") or "api"


def _limited() -> bool:
    return _scope.visible_locations() is not None


def _visible() -> list[dict[str, Any]]:
    """The areas this person may see: everything for an administrator, their own added areas plus their visible monitored places for a scoped user."""
    if not _limited():
        return store.list_areas()
    return store.list_areas(only_created_by=_actor(), visible_location_ids=_scope.visible_locations())


def _scope_of(region: str) -> tuple[Optional[list[str]], store.AreaFilter]:
    """(area_ids, area_filter) for store queries. 'All' = every visible area; 'border:<CODE>' = all visible areas tagged with that border; 'area:<ID>' = exact area_id; else by name."""
    areas = _visible()
    vis = [a["area_id"] for a in areas] if _limited() else None
    if region in ("", "All"):
        return vis, None
    if region == "border:ALL":
        hit = [a["area_id"] for a in areas if a.get("border_codes")]
        return vis, (hit if hit else "no-such-area")
    if region.startswith("border:"):
        code = region.split(":", 1)[1].strip().upper()
        hit = [a["area_id"] for a in areas if code in (a.get("border_codes") or ())]
        return vis, (hit if hit else "no-such-area")
    if region.startswith("area:"):
        aid = region.split(":", 1)[1]
        hit = [a["area_id"] for a in areas if a["area_id"] == aid]
        return vis, (hit[0] if hit else "no-such-area")
    hit = [a["area_id"] for a in areas if a["name"] == region]
    return vis, (hit[0] if len(hit) == 1 else (hit if hit else "no-such-area"))


# ------------------------------------------------------------------------------------------------------------------------------ rows in the standalone's shape
def _iso(d: Any) -> Optional[str]:
    return (d.isoformat() + ("Z" if getattr(d, "tzinfo", None) is None else "")) if d else None


def _row(c: dict[str, Any], region: Optional[str] = None) -> dict[str, Any]:
    return {"region": region or c.get("areas") or "", "type": c["type"], "osm_id": c["osm_id"], "version": c["version"], "ts": c["ts"], "editor": c.get("editor") or "",
            "uid": c.get("uid") or "", "changeset": c.get("changeset") or "", "comment": c.get("comment") or "", "name": c.get("name") or "", "lat": c.get("lat"), "lon": c.get("lon"),
            "tag_changes": (c.get("tag_changes") or "")[:4000], "is_sensitive": 1 if c.get("hits") else 0, "displacement": c.get("displacement_m") or 0.0, "sensitive": bool(c.get("hits"))}


def _demo_on() -> bool:
    until = store.state_get("demo_until")
    return bool(until) and datetime.fromisoformat(until) > store.now()


_DATE = r"^\d{4}-\d{2}-\d{2}$"


def _range(date_from: Optional[str], date_to: Optional[str]) -> tuple[Optional[datetime], Optional[datetime]]:
    """A chosen date range (whole days, UTC, both ends included) as [since, until). Empty = not chosen."""
    try:
        since = datetime.fromisoformat(date_from) if date_from else None
        until = datetime.fromisoformat(date_to) + timedelta(days=1) if date_to else None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="A date must look like 2026-11-24.") from exc
    if since and until and since >= until:
        raise HTTPException(status_code=422, detail="The start date is after the end date.")
    return since, until


_DEMO_BORDER_NAMES = {"CHN": {"Arunachal Pradesh", "Aksai Chin"}, "BTN": {"Arunachal Pradesh"}, "MMR": {"Arunachal Pradesh"}}


def _filter_demo(rows: list[dict[str, Any]], region: str, kind: str, q: str, days: int, since: Optional[datetime] = None, until: Optional[datetime] = None) -> list[dict[str, Any]]:
    out = []
    cutoff = since if since is not None else ((store.now() - timedelta(days=days)) if days > 0 else None)
    border_names: Optional[set[str]] = None
    if region.startswith("border:"):
        code = region.split(":", 1)[1].strip().upper()
        border_names = {a["name"] for a in _visible() if (code == "ALL" and a.get("border_codes")) or code in (a.get("border_codes") or ())}
        border_names |= ({"Arunachal Pradesh", "Aksai Chin"} if code == "ALL" else _DEMO_BORDER_NAMES.get(code, set()))
    elif region.startswith("area:"):
        aid = region.split(":", 1)[1]
        border_names = {a["name"] for a in _visible() if a["area_id"] == aid}
    for r in rows:
        if border_names is not None:
            if r["region"] not in border_names:
                continue
        elif region not in ("", "All") and r["region"] != region:
            continue
        if kind == "Sensitive" and not r["hits"]:
            continue
        if kind in ("ADDED", "CHANGED", "REMOVED") and f"{kind} " not in r["tag_changes"]:
            continue
        if cutoff and store.parse_ts(r["ts"]) < cutoff:
            continue
        if until and store.parse_ts(r["ts"]) >= until:
            continue
        if q and q.lower() not in f"{r['name']} {r['editor']} {r['tag_changes']} {r['comment']}".lower():
            continue
        out.append(_row(r, r["region"]))
    return out


def _changes(region: str, kind: str, q: str, limit: int, days: int, with_demo: bool = True, since: Optional[datetime] = None, until: Optional[datetime] = None, cap: int = 2000,
             sort: str = "newest", offset: int = 0) -> list[dict[str, Any]]:
    if kind not in KINDS:
        kind = "All"
    ids, one = _scope_of(region)
    rows = [_row(c) for c in store.query_changes(ids, one, kind, q.strip(), max(0, min(int(days), 3650)), max(1, min(int(limit), cap)), since, until, sort, offset)]
    if with_demo and offset == 0 and sort == "newest" and _demo_on() and not _limited():
        # demo rows are for the screen only; the real rows keep their order, the demo ones sit by time among them
        rows = sorted(rows + _filter_demo(store.demo_rows(), region, kind, q, days, since, until), key=lambda r: r["ts"], reverse=True)[: max(1, min(int(limit), cap))]
    return rows


# ------------------------------------------------------------------------------------------------------------------------------ reads
@router.get("/health")
def health() -> dict[str, Any]:
    """Per region cards (as before) plus the health of the whole pipeline: the checks, one overall verdict with its reasons, the collector and its recent runs."""
    ids = None if not _limited() else [a["area_id"] for a in _visible()]
    now = store.now()
    snap = monitor_facts.snapshot(ids)
    out: dict[str, Any] = {}
    for h in snap["rows"]:
        status, reason = mh.region_status(h, now.replace(tzinfo=timezone.utc))
        read, err = h["last_read"], h["last_error"]
        age = round((now - read).total_seconds() / 3600, 1) if read else None
        last = {"ts": _iso(read) or _iso(now), "found": h["last_found"] or 0, "new": h["new"], "err": err} if (read or err) else None
        out[h["name"]] = {"status": status, "reason": reason, "last_run": last, "last_ok_hours_ago": age, "edits": h["edits"], "no_coords": h["no_coords"], "no_name": h["no_name"],
                          "latest_edit": h["latest_edit"], "paused": not h["active"]}
    facts, c = snap["facts"], (snap["facts"]["collector"] or {})
    return {"poll_hours": POLL_HOURS, "regions": out, **snap["report"],
            "collector": {"connected": facts["error"] is None, "error": facts["error"], "configured": bool(c.get("configured")), "paused": bool(c.get("paused")), "next_run": c.get("next_run"),
                          "last_success": c.get("last_success"), "running": bool(c.get("active_request")), "schedule": c.get("schedule"),
                          "failure_streak": int(c.get("failure_streak") or 0), "retry_at": c.get("retry_at"),
                          "active": ({"request_id": c["active_request"].get("request_id"), "scheduled": bool(c["active_request"].get("scheduled")), "progress": c["active_request"].get("progress"), "pct": c["active_request"].get("progress_pct"), "stage": c["active_request"].get("stage"), "state": c["active_request"].get("status"), "since": c["active_request"].get("taken_at") or c["active_request"].get("requested_at"),
                                      "options": c["active_request"].get("options") or {}} if c.get("active_request") else None)}}


@router.get("/compare")
def compare(region: str = "All", days: int = Query(7, ge=1, le=90)) -> dict[str, Any]:
    """Past against now: the last `days` days and the same number of days before them, side by side (counts, daily shape, who, which tags, what moved)."""
    if days not in monitor_compare.PERIODS:
        raise HTTPException(status_code=422, detail=f"days must be one of {', '.join(str(p) for p in monitor_compare.PERIODS)}")
    ids, one = _scope_of(region)

    def build() -> dict[str, Any]:
        now = store.now()
        cur = store.period_rows(ids, one, now - timedelta(days=days), now + timedelta(seconds=1))
        prev = store.period_rows(ids, one, now - timedelta(days=2 * days), now - timedelta(days=days))
        return monitor_compare.compare(cur, prev, days, now)
    return _cached(("compare", tuple(ids) if ids is not None else None, tuple(one) if isinstance(one, list) else one, days), build, ttl=15.0)


@router.get("/object/{kind}/{osm_id}/history")
def object_history(kind: str, osm_id: int, limit: int = Query(60, ge=1, le=200)) -> dict[str, Any]:
    """The version history of one object, version by version, with what changed in each: asked of the collector (the only part that talks to OpenStreetMap)."""
    if kind not in ("node", "way", "relation") or not 0 < osm_id < 10**13:
        raise HTTPException(status_code=422, detail="kind must be node, way or relation, and the id a positive whole number")
    ids = None if not _limited() else [a["area_id"] for a in _visible()]
    if not store.object_visible_to(ids, kind, osm_id):
        raise HTTPException(status_code=404, detail="Not found")
    try:
        h = cc.call("GET", f"/osm/{kind}/{osm_id}/history", params={"limit": limit}, timeout=240.0, actor=_actor())
    except cc.IngestionRefused as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
    except cc.IngestionUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    seen = store.stored_versions(kind, osm_id)
    for v in h["versions"]:
        keys = rules.sensitive_keys(v["changes"])
        disp = v.get("displacement_m")
        v["hits"] = ([rules.RULE_SENSITIVE] if keys else []) + ([rules.RULE_DISPLACEMENT] if disp is not None and disp > rules.DISPLACEMENT_M else [])
        v["sensitive_keys"] = keys
        v["stored_in"] = seen.get(v["v"], [])
        v["url"] = f"https://www.openstreetmap.org/{kind}/{osm_id}/history"
    h["url"] = f"https://www.openstreetmap.org/{kind}/{osm_id}"
    return h


@router.get("/object/{kind}/{osm_id}/snapshot")
def object_snapshot(kind: str, osm_id: int, at: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"), v: Optional[int] = Query(None, ge=1, le=10_000_000)) -> dict[str, Any]:
    """One object as it was at `at` (UTC; omitted = now): its shape for the map. A shape that has been read before comes from the database at once (`v` = the version wanted); otherwise it is
    asked of the collector (the only part that talks to OpenStreetMap, and slow for a past date) and kept for next time."""
    if kind not in ("node", "way", "relation") or not 0 < osm_id < 10**13:
        raise HTTPException(status_code=422, detail="kind must be node, way or relation, and the id a positive whole number")
    ids = None if not _limited() else [a["area_id"] for a in _visible()]
    if not store.object_visible_to(ids, kind, osm_id):
        raise HTTPException(status_code=404, detail="Not found")
    if v is not None:
        kept = store.shape_get(kind, osm_id, v)
        if kept:
            return {**kept, "at": at, "xml": "", "xml_bytes": 0, "xml_cut": False, "cached": True}
    try:
        res = cc.call("GET", f"/osm/{kind}/{osm_id}/snapshot", params={k: x for k, x in (("at", at), ("v", v)) if x} or None, timeout=200.0, actor=_actor())
    except cc.IngestionRefused as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
    except cc.IngestionUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    try:
        if res.get("version"):
            store.shape_put(kind, osm_id, int(res["version"]), res, "overpass")
    except Exception:  # noqa: BLE001 - keeping it is an extra: the answer is still good
        logger.exception("could not keep the shape of %s/%s", kind, osm_id)
    return {**res, "cached": False}


@router.get("/changesets")
def changesets(region: str = "All", days: int = Query(30, ge=0, le=3650), q: str = Query("", max_length=200), sensitive_only: bool = False, limit: int = Query(300, ge=1, le=1000), date_from: Optional[str] = Query(None, pattern=_DATE), date_to: Optional[str] = Query(None, pattern=_DATE)) -> list[dict[str, Any]]:
    """What was edited, grouped by changeset (one mapping session): who, their comment, how many objects, how many sensitive."""
    ids, one = _scope_of(region)
    since, until = _range(date_from, date_to)
    return store.changesets(ids, one, days, q.strip(), sensitive_only, limit, since, until)


@router.get("/editors")
def editors(region: str = "All", days: int = Query(30, ge=0, le=3650), q: str = Query("", max_length=200), limit: int = Query(300, ge=1, le=1000), date_from: Optional[str] = Query(None, pattern=_DATE), date_to: Optional[str] = Query(None, pattern=_DATE)) -> list[dict[str, Any]]:
    """Who is editing: per editor the edits, objects, changesets, sensitive edits and areas; `new` = the monitor saw them for the first time inside the window."""
    ids, one = _scope_of(region)
    since, until = _range(date_from, date_to)
    return store.editors(ids, one, days, q.strip(), limit, since, until)


@router.get("/changeset/{changeset_id}")
def changeset(changeset_id: int) -> dict[str, Any]:
    """One changeset from OpenStreetMap (editor, comment, size, discussion, raw osmChange XML), plus which of its edits GeoInt stored. Asked of the collector."""
    if not 0 < changeset_id < 10**12:
        raise HTTPException(status_code=422, detail="a changeset id is a positive whole number")
    ids = None if not _limited() else [a["area_id"] for a in _visible()]
    mine = store.changeset_edits(str(changeset_id), ids)
    if ids is not None and not mine:
        raise HTTPException(status_code=404, detail="Not found")
    try:
        c = cc.call("GET", f"/osm/changeset/{changeset_id}", timeout=120.0, actor=_actor())
    except cc.IngestionRefused as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
    except cc.IngestionUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    c["stored"] = mine
    c["url"] = f"https://www.openstreetmap.org/changeset/{changeset_id}"
    return c


@router.get("/object/{kind}/{osm_id}/version/{version}")
def object_version(kind: str, osm_id: int, version: int) -> dict[str, Any]:
    """The raw XML of one exact version of an object (nodes / members and tags), from the OSM API through the collector."""
    if kind not in ("node", "way", "relation") or not 0 < osm_id < 10**13 or not 0 < version < 10**7:
        raise HTTPException(status_code=422, detail="kind must be node, way or relation; the id and the version positive whole numbers")
    ids = None if not _limited() else [a["area_id"] for a in _visible()]
    if not store.object_visible_to(ids, kind, osm_id):
        raise HTTPException(status_code=404, detail="Not found")
    try:
        return cc.call("GET", f"/osm/{kind}/{osm_id}/version/{version}", timeout=60.0, actor=_actor())
    except cc.IngestionRefused as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
    except cc.IngestionUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/summary")
def summary(region: str = "All", days: int = Query(0, ge=0, le=3650), date_from: Optional[str] = Query(None, pattern=_DATE), date_to: Optional[str] = Query(None, pattern=_DATE)) -> dict[str, Any]:
    ids, one = _scope_of(region)
    since, until = _range(date_from, date_to)
    return {**store.summary(ids, one, days, since, until), "daily": store.daily_counts(ids, one, 30)}


@router.get("/changes")
def changes(region: str = "All", kind: str = "All", q: str = Query("", max_length=200), limit: int = Query(300, ge=1, le=2000), days: int = Query(0, ge=0, le=3650), sort: str = Query("newest", pattern=r"^(newest|oldest|moved|editor|object)$"), offset: int = Query(0, ge=0, le=10_000_000), date_from: Optional[str] = Query(None, pattern=_DATE), date_to: Optional[str] = Query(None, pattern=_DATE)) -> list[dict[str, Any]]:
    since, until = _range(date_from, date_to)
    return _changes(region, kind, q, limit, days, since=since, until=until, sort=sort, offset=offset)


@router.get("/changes/count")
def changes_count(region: str = "All", kind: str = "All", q: str = Query("", max_length=200), days: int = Query(0, ge=0, le=3650), date_from: Optional[str] = Query(None, pattern=_DATE), date_to: Optional[str] = Query(None, pattern=_DATE)) -> dict[str, int]:
    """How many changes match these filters (the list loads 2,000 at a time and says "2,000 of this many")."""
    ids, one = _scope_of(region)
    since, until = _range(date_from, date_to)
    return {"total": store.count_changes(ids, one, kind if kind in KINDS else "All", q.strip(), max(0, min(int(days), 3650)), since, until)}


@router.get("/changes.geojson")
def changes_geojson(region: str = "All", kind: str = "All", q: str = Query("", max_length=200), limit: int = Query(50_000, ge=1, le=100_000), days: int = Query(0, ge=0, le=3650), date_from: Optional[str] = Query(None, pattern=_DATE), date_to: Optional[str] = Query(None, pattern=_DATE)) -> JSONResponse:
    feats = [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
              "properties": {"osm_id": r["osm_id"], "type": r["type"], "version": r["version"], "region": r["region"], "name": r["name"], "editor": r["editor"], "timestamp": r["ts"],
                             "sensitive": r["sensitive"], "displacement": r["displacement"], "tag_changes": r["tag_changes"], "comment": r["comment"],
                             "url": f"https://www.openstreetmap.org/{r['type']}/{r['osm_id']}"}}
             for r in _changes(region, kind, q, limit, days, with_demo=False, since=_range(date_from, date_to)[0], until=_range(date_from, date_to)[1], cap=100_000) if r["lat"] is not None and r["lon"] is not None]
    return JSONResponse({"type": "FeatureCollection", "features": feats})


def _cell(v: Any) -> Any:
    """OSM text is public and anyone can write it: a cell that starts like a spreadsheet formula is written as text."""
    return "'" + v if isinstance(v, str) and v[:1] in ("=", "+", "-", "@") else v


@router.get("/export/csv")
def export_csv(region: str = "All", kind: str = "All", q: str = Query("", max_length=200), limit: int = Query(50_000, ge=1, le=100_000), days: int = Query(0, ge=0, le=3650), date_from: Optional[str] = Query(None, pattern=_DATE), date_to: Optional[str] = Query(None, pattern=_DATE)) -> Response:
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["region", "type", "osm_id", "version", "timestamp", "editor", "uid", "name", "latitude", "longitude", "is_sensitive", "displacement_m", "tag_changes", "comment", "osm_url"])
    since, until = _range(date_from, date_to)
    for r in _changes(region, kind, q, limit, days, with_demo=False, since=since, until=until, cap=100_000):
        w.writerow([_cell(r["region"]), r["type"], r["osm_id"], r["version"], r["ts"], _cell(r["editor"]), r["uid"], _cell(r["name"]), r["lat"], r["lon"], r["is_sensitive"],
                    r["displacement"], _cell(r["tag_changes"]), _cell(r["comment"]), f"https://www.openstreetmap.org/{r['type']}/{r['osm_id']}"])
    name = "osm_border_changes_" + "".join(ch if ch.isalnum() else "_" for ch in region.lower()) + ".csv"
    return Response(out.getvalue(), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{name}"'})


def _alert_list(limit: int) -> list[dict[str, Any]]:
    """The incident list: one row per edit that tripped a rule (30 days), per bulk editor and run, per area that could not be read, and the test alerts."""
    cleared = store.state_get("alerts_cleared_at")
    cutoff = store.parse_ts(cleared) if cleared else None
    ids = None if not _limited() else [a["area_id"] for a in _visible()]
    rows: list[dict[str, Any]] = []

    def add(ts: str, rule: str, region: str, msg: str, url: str, key: str, sev: Optional[str] = None) -> None:
        when = store.parse_ts(ts)
        if cutoff and when <= cutoff:
            return
        rows.append({"ts": ts, "rule": RULE_LABEL.get(rule, rule), "region": region, "sev": sev or rules.SEVERITY.get(rule, "medium"), "msg": msg, "url": url, "k": key, "_t": when})

    for c in store.query_changes(ids, None, "Sensitive", "", 30, 500):
        who = c["editor"] or "an editor"
        label = c["name"] or f"{c['type']}/{c['osm_id']}"
        for h in c["hits"]:
            if h == rules.RULE_DISPLACEMENT:
                add(c["ts"], h, c["areas"], f"{label} (v{c['version']}) moved {int(c['displacement_m'] or 0)} m by {who}", c["url"], f"{h}:{c['type']}:{c['osm_id']}:v{c['version']}")
            else:
                add(c["ts"], h, c["areas"], f"{label} (v{c['version']}) edited by {who}: {c['tag_changes']}", c["url"], f"{h}:{c['type']}:{c['osm_id']}:v{c['version']}")
    for run in store.last_runs(20):
        if run["quiet"]:
            continue
        per_area: dict[str, list[dict[str, Any]]] = {}
        for p in store.run_edits(run["run_id"]):
            if ids is None or p["area_id"] in ids:
                per_area.setdefault(p["area_id"], []).append(p)
        for _aid, items in per_area.items():
            recent = [i for i in items if store.parse_ts(i["ts"]) >= store.now() - timedelta(hours=service.RECENT_ALERT_HOURS)]
            for editor, n in rules.bulk_editors(recent).items():
                add(run["received_at"], rules.RULE_BULK, items[0]["area_name"], f"{editor} made {n} edits in one run", f"https://www.openstreetmap.org/user/{editor}", f"bulk:{run['run_id']}:{items[0]['area_id']}:{editor}")
    for h in store.area_health(ids):
        if h["last_error"]:
            add(store.now().isoformat() + "Z", rules.RULE_PIPELINE, h["name"], f"{h['name']} could not be read: {h['last_error']}", "", f"pipeline:{h['area_id']}")
    for key, value in store.state_prefix("test:").items():
        try:
            t = json.loads(value)
        except ValueError:
            continue
        if not t.get("ts"):                                              # a test alert that was cleared
            continue
        add(t["ts"], rules.RULE_SENSITIVE, t.get("region", "Arunachal Pradesh"), t["msg"], t.get("url", ""), key, "high")
        rows[-1]["rule"] = "Sensitive tag change (Test)"
    rows.sort(key=lambda r: r["_t"], reverse=True)
    out = []
    for i, r in enumerate(rows[: max(1, min(limit, 500))]):
        t = r.pop("_t")
        out.append({"id": int(t.replace(tzinfo=timezone.utc).timestamp()) * 1000 + (999 - i % 1000), **r})
    return out


@router.get("/alerts")
def alerts(limit: int = Query(100, ge=1, le=500)) -> list[dict[str, Any]]:
    ids = tuple(a["area_id"] for a in _visible()) if _limited() else None
    return _cached(("alerts", ids, limit), lambda: _alert_list(limit), ttl=8.0)


# ------------------------------------------------------------------------------------------------------------------------------ actions (administrators)
def _collector(options: dict[str, Any]) -> dict[str, Any]:
    try:
        r = cc.call("POST", "/feeds/osm_sync/run", json={"options": options}, actor=_actor())
    except cc.IngestionRefused as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
    except cc.IngestionUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"started": True, "request_id": r.get("request_id"), "already_running": bool(r.get("already_active"))}


@router.post("/run")
async def run(hours: Optional[float] = Query(None, gt=0, le=24 * 366)) -> dict[str, Any]:
    await run_in_threadpool(service.sync_managed_areas, True)
    return await run_in_threadpool(_collector, {"hours": hours} if hours else {})


@router.post("/backfill")
async def backfill(days: int = Query(30, ge=1, le=366), area_id: Optional[list[str]] = Query(None, max_length=50), border_code: Optional[str] = Query(None, max_length=16)) -> dict[str, Any]:
    """Load the last `days` of history quietly. With `area_id` or `border_code` only those areas are read."""
    await run_in_threadpool(service.sync_managed_areas, True)
    opts: dict[str, Any] = {"hours": days * 24.0, "quiet": True}
    if area_id:
        mine = {a["area_id"] for a in _visible()}
        if any(i not in mine for i in area_id):
            raise HTTPException(status_code=404, detail="Not found")
        opts["area_ids"] = list(area_id)
    elif border_code:
        code = border_code.strip().upper()
        matched = [a["area_id"] for a in _visible() if a["active"] and code in (a.get("border_codes") or ())]
        if not matched:
            raise HTTPException(status_code=404, detail="Not found")
        opts["area_ids"] = matched
    return await run_in_threadpool(_collector, opts)


# ------------------------------------------------------------------------------------------------------------------------------ settings: schedule, storage, retention
class _Schedule(BaseModel):
    mode: str = Field(pattern=r"^(manual|daily|interval|default)$")
    times: list[str] = Field(default_factory=list, max_length=24)
    every_hours: Optional[float] = Field(None, ge=0.25, le=168)


class _Settings(BaseModel):
    schedule: Optional[_Schedule] = None
    retention_days: Optional[int] = Field(None, ge=0, le=36500)


def _schedule_view() -> dict[str, Any]:
    try:
        return cc.call("GET", "/feeds/osm_sync/schedule", timeout=6.0, actor=_actor())
    except (cc.IngestionRefused, cc.IngestionUnavailable) as exc:
        return {"error": str(getattr(exc, "detail", exc))}


def _settings_view() -> dict[str, Any]:
    last = store.state_get("last_purge")
    return {"schedule": _schedule_view(), "retention": {"days": service.retention_days(), "choices": list(service.RETENTION_CHOICES), "last_purge": json.loads(last) if last else None},
            "storage": None if _limited() else {**store.storage_stats(), **store.shape_stats()}}


@router.get("/settings")
def get_settings() -> dict[str, Any]:
    """When the monitor runs by itself, how long the history is kept, and how much it stores (administrators change it; everyone who may see changes may read it)."""
    return _settings_view()


@router.put("/settings")
def put_settings(body: _Settings) -> dict[str, Any]:
    if body.retention_days is not None:
        if body.retention_days not in service.RETENTION_CHOICES:
            raise HTTPException(status_code=422, detail="Choose one of the listed retention times.")
        store.state_set("retention_days", str(body.retention_days))
    if body.schedule is not None:
        try:
            cc.call("PUT", "/feeds/osm_sync/schedule", json=body.schedule.model_dump(), timeout=8.0, actor=_actor())
        except cc.IngestionRefused as exc:
            raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
        except cc.IngestionUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
    monitor_facts._cache.update(at=0.0, value=None)
    return _settings_view()


@router.post("/purge")
def purge(days: Optional[int] = Query(None, ge=1, le=36500)) -> dict[str, Any]:
    _ttl_cache.clear()
    """Delete stored edits older than `days` (default: the retention time). Used by the Settings tab after a confirmation."""
    d = days if days is not None else service.retention_days()
    if d <= 0:
        raise HTTPException(status_code=422, detail="Nothing to delete: the retention time is 'keep for ever'. Give a number of days.")
    out = store.purge_older_than(d)
    store.state_set("last_purge", json.dumps({"at": store.now().isoformat() + "Z", "days": d, **out}))
    return {**out, "days": d}


@router.post("/stop")
def stop() -> dict[str, Any]:
    """Ask the running (or queued) check to stop; a running one ends cleanly at its next step."""
    try:
        feeds = cc.call("GET", "/feeds", timeout=6.0, actor=_actor())["feeds"]
        act = next((f.get("active_request") for f in feeds if f["feed"] == "osm_sync"), None)
        if not act:
            return {"result": "nothing is running"}
        if act.get("request_id") is None:                        # a scheduled or self-retried run has no request: stop the run itself
            return cc.call("POST", f"/runs/{act['run_id']}/cancel", timeout=6.0, actor=_actor())
        return cc.call("POST", f"/requests/{act['request_id']}/cancel", timeout=6.0, actor=_actor())
    except cc.IngestionRefused as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
    except cc.IngestionUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/test-alert")
def test_alert() -> dict[str, Any]:
    _ttl_cache.clear()
    now = store.now()
    key = f"test:{int(time.time())}"
    store.state_set(key, json.dumps({"ts": now.isoformat() + "Z", "region": "Arunachal Pradesh", "url": "https://www.openstreetmap.org/relation/2027346",
                                     "msg": "Simulated test alert: border relation name:zh modified by test_mapper"}))
    for old in sorted(store.state_prefix("test:"))[:-5]:                 # keep the five newest test alerts only
        store.state_set(old, "{}")
    ok, err = False, "e-mail is not set up"
    try:
        ok, err = service.alerts.send_notice_email("OSM monitor: test alert", "This is a test alert from the OSM Border Monitoring screen. If you can read this, alert e-mails work.")
    except Exception as exc:  # noqa: BLE001 - the screen still shows the test alert; the e-mail result is reported
        err = f"{type(exc).__name__}: {exc}"[:200]
    return {"sent": True, "email_sent": bool(ok), "email_error": "" if ok else str(err or "")}


@router.post("/clear-alerts")
def clear_alerts() -> dict[str, Any]:
    _ttl_cache.clear()
    """Empties this screen's list from now on. The alerts in the bell and the stored edits are untouched (they are the record)."""
    store.state_set("alerts_cleared_at", store.now().isoformat() + "Z")
    for key in store.state_prefix("test:"):
        store.state_set(key, "{}")
    return {"cleared": True}


_SAMPLES = (
    ("Arunachal Pradesh", "relation", 2027346, 42, 2, "carto_mapper", "89123", "142859100", "Boundary alignment update near Tawang sector", "Arunachal Pradesh", 27.5861, 91.8661,
     "CHANGED name:zh: '阿鲁纳恰尔邦' -> '藏南地区' | CHANGED disputed: 'no' -> 'yes'", "sensitive_tag", 0.0),
    ("Arunachal Pradesh", "way", 84920184, 15, 6, "geo_watcher", "67192", "142823101", "Updated border highway classification", "NH 13 Trans-Arunachal Highway", 28.2917, 95.5167,
     "ADDED highway=primary | CHANGED ref: 'NH229' -> 'NH13'", "", 0.0),
    ("Arunachal Pradesh", "node", 91823741, 8, 14, "border_survey", "44102", "142790212", "Checkpoint and outpost verification", "Kibithu Patrol Point", 28.2917, 97.0167,
     "ADDED military=checkpoint | ADDED name=Kibithu Point", "sensitive_tag", 0.0),
    ("Arunachal Pradesh", "way", 62193812, 4, 20, "local_mapper", "31290", "142690111", "Added river bridge alignment", "Siang River Crossing", 28.1, 95.32,
     "ADDED bridge=yes | ADDED highway=secondary", "", 0.0),
    ("Aksai Chin", "relation", 2713465, 31, 4, "himalaya_edits", "55910", "142840919", "Disputed LAC tag adjustment in Aksai Chin", "Aksai Chin", 35.15, 79.55,
     "CHANGED admin_level: '4' -> '3' | CHANGED disputed: 'yes' -> 'disputed_lac'", "sensitive_tag", 0.0),
    ("Aksai Chin", "way", 73918204, 11, 18, "road_digitizer", "77301", "142710344", "Added feeder track towards Galwan valley", "Galwan Feeder Track", 34.75, 78.5,
     "ADDED highway=track | ADDED surface=unpaved", "", 0.0),
    ("Aksai Chin", "node", 55198203, 5, 26, "osm_analyst", "38194", "142650119", "Pangong Tso north bank monitoring landmark", "Finger 4 Observation Point", 33.729, 78.85,
     "ADDED place=locality | CHANGED name: 'Finger 4' -> 'Finger 4 Point'", "sensitive_tag", 0.0),
)


@router.post("/seed-sample")
def seed_sample() -> dict[str, Any]:
    _ttl_cache.clear()
    """Demo Data: sample border edits shown on this screen for 30 minutes. They live in their own table and never reach the real data, alerts, bell or exports."""
    now = store.now()
    rows = [{"demo_key": f"demo:{i}", "region": reg, "osm_type": kind, "osm_id": oid, "version": ver, "ts": now - timedelta(hours=hrs), "editor": editor, "uid": uid, "changeset": cs,
             "comment": comment, "name": "[DEMO] " + name, "lat": lat, "lon": lon, "tag_changes": tags, "hits": hits, "displacement_m": disp}
            for i, (reg, kind, oid, ver, hrs, editor, uid, cs, comment, name, lat, lon, tags, hits, disp) in enumerate(_SAMPLES)]
    store.replace_demo(rows)
    store.state_set("demo_until", (now + timedelta(minutes=DEMO_MINUTES)).isoformat())
    return {"seeded": len(rows), "minutes": DEMO_MINUTES}
