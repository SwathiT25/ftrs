"""The review viewer's server side: one manifest for a change result, and the corrected samples people submit.

* ``GET /fortress/review/runs/{change_run_id}`` (alert links, scan results) and ``GET /fortress/review/outputs/{file_id}`` (assistant results)
  answer the same question - "what is there to look at for this result?" - in one shape: where it is, which two pictures, the change polygons,
  the cloud, and for each part whether it was **found**, there is **none** (nothing happened), or it is **not stored**. The polygons come from the
  database first; files are only used for the pictures (and as a fallback for results that never reached the database).
* ``POST /fortress/review/samples`` stores a correction: who made it, what the model had drawn, what they kept, edited, deleted or added, and the
  final result. These rows are the golden samples for later training.
"""
from __future__ import annotations

import json
import logging
import math
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal, Optional
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from shapely.geometry import mapping, shape
from shapely.ops import unary_union
from shapely.validation import make_valid

from geoint.sdk import scope as _scope
from geoint.sdk.core import ops_schema as schema
from geoint.sdk.core.ops_schema import new_id, with_ops_read, with_ops_write

logger = logging.getLogger("geoint.fortress.review")

MAX_FEATURES = 5000
MAX_VERTICES = 250_000
REVIEW_EDIT_LOCK_TTL_SECONDS = 300
_REVIEW_LOCK_TOKEN = re.compile(r"^[A-Za-z0-9_-]{24,128}$")
_FILE_ID = re.compile(r"^(?P<name>.+)_(?P<pre>\d{4}-\d{2}-\d{2})_(?P<post>\d{4}-\d{2}-\d{2})_(?P<model>[A-Za-z0-9]+)(?:_cloud)?$")
_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

# These are copied from the active GIAS Annotator label classes. Feedback is
# deliberately constrained to this closed vocabulary so approved samples can
# be consumed by the same annotation/training pipeline without remapping.
GIAS_FEEDBACK_LABELS: dict[str, dict[str, str]] = {
    "Road": {"id": "road", "color": "#ca8a04"},
    "Infrastructure": {"id": "infrastructure", "color": "#b91c1c"},
    "Military Deployment": {"id": "Military Deployment", "color": "#15803d"},
    "Others": {"id": "others", "color": "#1d4ed8"},
}
_GIAS_LABEL_BY_ID = {item["id"].strip().lower(): name for name, item in GIAS_FEEDBACK_LABELS.items()}
_GIAS_LABEL_BY_COLOR = {item["color"].lower(): name for name, item in GIAS_FEEDBACK_LABELS.items()}
_GIAS_LABEL_ALIASES = {"troop": "Military Deployment", "military-deployment": "Military Deployment"}


def _public_mosaic_id(value: Any) -> int | str | None:
    """Serialize live BIGINT IDs without losing precision in JavaScript."""
    if value is None:
        return None
    mosaic_id = int(value)
    return str(mosaic_id) if (mosaic_id < 0 or abs(mosaic_id) > 9007199254740991) else mosaic_id


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _review_edit_lock_key(*, change_run_id: str | None = None, file_id: str | None = None, sample_id: str | None = None,
                          location_id: int | None = None, before_date: Any = None, after_date: Any = None) -> str:
    if change_run_id and change_run_id.strip():
        return f"run:{change_run_id.strip()}"
    if file_id and file_id.strip():
        return f"output:{file_id.strip()}"
    if sample_id and sample_id.strip():
        return f"sample:{sample_id.strip()}"
    if location_id is not None:
        return f"location:{int(location_id)}:{before_date or ''}:{after_date or ''}"
    raise HTTPException(status_code=400, detail="Say which review task this edit belongs to")


def _review_lock_owner() -> tuple[str, str]:
    scope = _scope.current_scope()
    actor = _scope.current_actor("api") or "api"
    owner_key = getattr(scope, "user_id", None) or actor
    owner_name = actor.split(":", 1)[1] if ":" in actor else actor
    return str(owner_key), owner_name[:200]


def _lock_public(row: tuple[Any, ...] | None) -> dict[str, Any] | None:
    if not row:
        return None
    heartbeat = row[2]
    return {"username": row[1], "heartbeat_at": heartbeat.isoformat(timespec="seconds") + "Z" if heartbeat else None}


def _require_review_edit_lock(conn: Any, *, lock_key: str, token: str | None) -> None:
    if not token or not _REVIEW_LOCK_TOKEN.fullmatch(token):
        raise HTTPException(status_code=423, detail="Open this review in edit mode to acquire its editing lock")
    owner_key, _owner_name = _review_lock_owner()
    row = conn.execute(
        "SELECT lock_token, owner_key, heartbeat_at FROM monitoring_review_edit_locks WHERE lock_key = ?", [lock_key]
    ).fetchone()
    stale_before = _now() - timedelta(seconds=REVIEW_EDIT_LOCK_TTL_SECONDS)
    if row and row[2] < stale_before:
        conn.execute("DELETE FROM monitoring_review_edit_locks WHERE lock_key = ?", [lock_key])
        row = None
    if not row or row[0] != token or row[1] != owner_key:
        public_lock = None
        if row:
            owner = conn.execute(
                "SELECT owner_key, owner_name, heartbeat_at FROM monitoring_review_edit_locks WHERE lock_key = ?", [lock_key]
            ).fetchone()
            public_lock = _lock_public(owner)
        message = "Another session for your account took over this correction" if row and row[1] == owner_key else "Another reviewer owns this task's editing lock"
        raise HTTPException(status_code=423, detail={"message": message, "lock": public_lock})
    conn.execute("UPDATE monitoring_review_edit_locks SET heartbeat_at = ? WHERE lock_key = ? AND lock_token = ?", [_now(), lock_key, token])


def _acquire_review_edit_lock(body: "ReviewEditLockIn") -> JSONResponse:
    if body.location_id is not None and not _scope.location_visible(body.location_id):
        raise HTTPException(status_code=404, detail="Change result not found")
    if not _REVIEW_LOCK_TOKEN.fullmatch(body.lock_token):
        raise HTTPException(status_code=400, detail="A valid edit session token is required")
    lock_key = _review_edit_lock_key(change_run_id=body.change_run_id, file_id=body.file_id, sample_id=body.sample_id, location_id=body.location_id, before_date=body.before_date, after_date=body.after_date)
    owner_key, owner_name = _review_lock_owner()
    now = _now()
    stale_before = now - timedelta(seconds=REVIEW_EDIT_LOCK_TTL_SECONDS)

    def write(conn: Any) -> dict[str, Any]:
        row = conn.execute(
            "SELECT lock_token, owner_key, owner_name, heartbeat_at FROM monitoring_review_edit_locks WHERE lock_key = ?", [lock_key]
        ).fetchone()
        if row and row[3] < stale_before:
            conn.execute("DELETE FROM monitoring_review_edit_locks WHERE lock_key = ?", [lock_key])
            row = None
        if row and row[0] == body.lock_token and row[1] == owner_key:
            conn.execute("UPDATE monitoring_review_edit_locks SET heartbeat_at = ? WHERE lock_key = ?", [now, lock_key])
            return {"acquired": True, "lock": {"username": owner_name, "heartbeat_at": now.isoformat(timespec="seconds") + "Z"}}
        if row and row[1] == owner_key:
            # The same account may reopen its own correction after a reload or
            # interrupted tab. Transfer the lease to the new session token;
            # writes from the old tab then fail the token check, so only one
            # active editor token exists for this correction.
            conn.execute(
                "UPDATE monitoring_review_edit_locks SET lock_token = ?, owner_name = ?, acquired_at = ?, heartbeat_at = ? WHERE lock_key = ?",
                [body.lock_token, owner_name, now, now, lock_key],
            )
            return {"acquired": True, "lock": {"username": owner_name, "heartbeat_at": now.isoformat(timespec="seconds") + "Z"}}
        if row:
            public_lock = {"username": row[2], "heartbeat_at": row[3].isoformat(timespec="seconds") + "Z"}
            return {"acquired": False, "lock": public_lock}
        conn.execute(
            "INSERT INTO monitoring_review_edit_locks (lock_key, lock_token, owner_key, owner_name, acquired_at, heartbeat_at) VALUES (?, ?, ?, ?, ?, ?)",
            [lock_key, body.lock_token, owner_key, owner_name, now, now],
        )
        return {"acquired": True, "lock": {"username": owner_name, "heartbeat_at": now.isoformat(timespec="seconds") + "Z"}}

    result = with_ops_write(write)
    # Lock contention is a normal read-only state, not a failed request. Return
    # the result in the body so browsers do not report every view-only open as
    # an HTTP error in the console.
    return JSONResponse(result, status_code=200)


def _heartbeat_review_edit_lock(body: "ReviewEditLockIn") -> JSONResponse:
    if body.location_id is not None and not _scope.location_visible(body.location_id):
        raise HTTPException(status_code=404, detail="Change result not found")
    lock_key = _review_edit_lock_key(change_run_id=body.change_run_id, file_id=body.file_id, sample_id=body.sample_id, location_id=body.location_id, before_date=body.before_date, after_date=body.after_date)
    owner_key, _owner_name = _review_lock_owner()
    now = _now()
    stale_before = now - timedelta(seconds=REVIEW_EDIT_LOCK_TTL_SECONDS)

    def write(conn: Any) -> dict[str, Any]:
        row = conn.execute(
            "SELECT lock_token, owner_key, owner_name, heartbeat_at FROM monitoring_review_edit_locks WHERE lock_key = ?", [lock_key]
        ).fetchone()
        if row and row[3] < stale_before:
            conn.execute("DELETE FROM monitoring_review_edit_locks WHERE lock_key = ?", [lock_key])
            row = None
        if row and row[0] == body.lock_token and row[1] == owner_key:
            conn.execute("UPDATE monitoring_review_edit_locks SET heartbeat_at = ? WHERE lock_key = ?", [now, lock_key])
            return {"ok": True}
        return {"ok": False, "lock": {"username": row[2], "heartbeat_at": row[3].isoformat(timespec="seconds") + "Z", "same_account": row[1] == owner_key} if row else None}

    result = with_ops_write(write)
    return JSONResponse({"success": result["ok"], "lock": result.get("lock")}, status_code=200 if result["ok"] else 409)


def _release_review_edit_lock(body: "ReviewEditLockIn") -> dict[str, bool]:
    lock_key = _review_edit_lock_key(change_run_id=body.change_run_id, file_id=body.file_id, sample_id=body.sample_id, location_id=body.location_id, before_date=body.before_date, after_date=body.after_date)
    owner_key, _owner_name = _review_lock_owner()
    with_ops_write(lambda conn: conn.execute(
        "DELETE FROM monitoring_review_edit_locks WHERE lock_key = ? AND lock_token = ? AND owner_key = ?",
        [lock_key, body.lock_token, owner_key],
    ))
    return {"success": True}


# ---------------------------------------------------------------------------------------------------------------- geometry helpers
def _metres(lat: float) -> tuple[float, float]:
    """Metres per degree of latitude and of longitude at ``lat`` (spherical; ample for areas of a few km²)."""
    return 111_320.0, 111_320.0 * max(0.05, math.cos(math.radians(lat)))


def _area_sq_m(geom: Any) -> float:
    if geom is None or geom.is_empty:
        return 0.0
    c = geom.centroid
    my, mx = _metres(c.y)
    from shapely import affinity
    return float(affinity.scale(geom, xfact=mx, yfact=my, origin=(0, 0)).area)


def _clean_geometry(raw: Any) -> Any:
    """A polygon or multipolygon from GeoJSON, repaired, or ``None`` when it is not usable."""
    if not raw:
        return None
    try:
        geom = shape(raw)
    except Exception:  # noqa: BLE001 - any malformed geometry is simply rejected
        return None
    if geom.is_empty:
        return None
    if not geom.is_valid:
        geom = make_valid(geom)
    if geom.geom_type == "GeometryCollection":
        polys = [g for g in geom.geoms if g.geom_type in ("Polygon", "MultiPolygon") and not g.is_empty]
        geom = unary_union(polys) if polys else None
    if geom is None or geom.is_empty or geom.geom_type not in ("Polygon", "MultiPolygon"):
        return None
    minx, miny, maxx, maxy = geom.bounds
    if not (-180 <= minx <= maxx <= 180 and -90 <= miny <= maxy <= 90):
        return None
    return geom


def _vertex_count(geom: Any) -> int:
    polys = [geom] if geom.geom_type == "Polygon" else list(geom.geoms)
    return sum(len(p.exterior.coords) + sum(len(r.coords) for r in p.interiors) for p in polys)


def _iou(a: Any, b: Any) -> Optional[float]:
    """Overlap of two (multi)polygons: area of the intersection over area of the union. ``None`` when both are empty."""
    if (a is None or a.is_empty) and (b is None or b.is_empty):
        return None
    if a is None or a.is_empty or b is None or b.is_empty:
        return 0.0
    union = a.union(b)
    if union.is_empty:
        return None
    c = union.centroid
    my, mx = _metres(c.y)
    from shapely import affinity
    sa, sb = (affinity.scale(g, xfact=mx, yfact=my, origin=(0, 0)) for g in (a, b))
    u = sa.union(sb).area
    return float(sa.intersection(sb).area / u) if u > 0 else None


# ---------------------------------------------------------------------------------------------------------------- the manifest
def _state_change(count: int, run_finished: bool, source_known: bool) -> str:
    if count > 0:
        return "found"
    if run_finished and source_known:
        return "none"
    return "unavailable"


def _geojson_features(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return []
    if isinstance(value, dict) and value.get("type") == "FeatureCollection":
        return [f for f in value.get("features", []) if isinstance(f, dict) and f.get("geometry")]
    return []


def _split_cloud_by_side(value: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """A combined cloud GeoJSON (one file for both pictures) split by the side each outline was found on. Outlines with no side are left out
    rather than guessed onto the wrong picture."""
    before: list[dict[str, Any]] = []
    after: list[dict[str, Any]] = []
    for f in _geojson_features(value):
        props = f.get("properties") or {}
        side = str(props.get("cloud_side") or str(props.get("feature") or "").removeprefix("cloud_")).lower()
        if side == "before":
            before.append(f)
        elif side == "after":
            after.append(f)
    return before, after


def _split_snow_by_side(value: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The snow GeoJSON of a result split by the picture each outline was found on (``snow_side``); an outline with no side is left out."""
    before: list[dict[str, Any]] = []
    after: list[dict[str, Any]] = []
    for f in _geojson_features(value):
        props = f.get("properties") or {}
        side = str(props.get("snow_side") or str(props.get("feature") or "").removeprefix("snow_")).lower()
        if side == "before":
            before.append(f)
        elif side == "after":
            after.append(f)
    return before, after


def _split_cloud_pair(value: Any) -> tuple[Any, Any]:
    b, a = _split_cloud_by_side(value)
    fc = lambda feats: {"type": "FeatureCollection", "features": feats} if feats else None      # noqa: E731
    return fc(b), fc(a)


def _in_date_order(manifest: dict[str, Any]) -> dict[str, Any]:
    """Make "before" the earlier picture. A scan can be asked for in either order; the viewer must not show the later day as "before"
    (the pictures, their dates and the two cloud outlines swap together, so each still belongs to its own picture)."""
    b, a = manifest["dates"].get("before"), manifest["dates"].get("after")
    if b and a and b > a:
        manifest["dates"] = {"before": a, "after": b}
        manifest["imagery"] = {"before": manifest["imagery"]["after"], "after": manifest["imagery"]["before"]}
        c = manifest["cloud"]
        c["before"], c["after"] = c["after"], c["before"]
        c["before_percent"], c["after_percent"] = c["after_percent"], c["before_percent"]
        c["before_feedback"], c["after_feedback"] = c.get("after_feedback"), c.get("before_feedback")
        s = manifest.get("snow")
        if s:
            s["before"], s["after"] = s["after"], s["before"]
            s["before_percent"], s["after_percent"] = s["after_percent"], s["before_percent"]
    return manifest


def _cloud_block(core_row: Optional[tuple], file_before: Any = None, file_after: Any = None) -> dict[str, Any]:
    """The cloud part: polygons when stored, otherwise just how much cloud there was."""
    before_pct = after_pct = None
    scenario = quality = None
    before = after = None
    if core_row:
        scenario, quality, before_pct, after_pct, b, a = core_row
        before, after = _geojson_features(b), _geojson_features(a)
    if file_before is not None or file_after is not None:
        before = _geojson_features(file_before) or before
        after = _geojson_features(file_after) or after
    has_polygons = bool(before) or bool(after)
    pcts = [p for p in (before_pct, after_pct) if p is not None]
    if has_polygons:
        state = "found"
    elif pcts and max(pcts) <= 0.5:
        state = "none"                       # the picture was clear: nothing to show, and that is the answer
    elif pcts:
        state = "not_stored"                 # there was cloud, but its outline was not kept for this result
    else:
        state = "unknown"
    return {"state": state, "scenario": scenario, "quality": quality, "before_percent": before_pct, "after_percent": after_pct,
            "before": {"type": "FeatureCollection", "features": before or []}, "after": {"type": "FeatureCollection", "features": after or []}}


def _snow_block(row: Optional[tuple], file_before: Any = None, file_after: Any = None) -> dict[str, Any]:
    """The snow part (the second preprocess model, next to cloud): polygons when stored, otherwise just how much snow there was. ``state`` is
    ``found`` (outlines), ``none`` (the pictures were snow-free), ``not_stored`` (there was snow but no outline was kept) or ``unknown`` (snow was not measured)."""
    before_pct = after_pct = None
    before = after = None
    if row:
        before_pct, after_pct, b, a = row
        before, after = _geojson_features(b), _geojson_features(a)
    if file_before is not None or file_after is not None:
        before = _geojson_features(file_before) or before
        after = _geojson_features(file_after) or after
    pcts = [p for p in (before_pct, after_pct) if p is not None]
    if before or after:
        state = "found"
    elif pcts and max(pcts) <= 0.5:
        state = "none"
    elif pcts:
        state = "not_stored"
    else:
        state = "unknown"
    return {"state": state, "before_percent": before_pct, "after_percent": after_pct,
            "before": {"type": "FeatureCollection", "features": before or []}, "after": {"type": "FeatureCollection", "features": after or []}}


def _snow_row(conn: Any, change_run_id: str) -> Optional[tuple]:
    """(before %, after %, before outlines, after outlines) of a stored result: the shared catalogue first, else the Fortress tables (a border block)."""
    for sql, key in (("SELECT snow_before_percent, snow_after_percent, snow_before_geojson, snow_after_geojson FROM change_runs WHERE change_id = ?", change_run_id),
                     ("SELECT snow_before_percent, snow_after_percent, snow_before_geojson, snow_after_geojson FROM monitoring_change_runs WHERE change_run_id = ?", change_run_id)):
        try:
            row = conn.execute(sql, [key]).fetchone()
        except Exception:  # noqa: BLE001 - a database from before the snow columns existed
            row = None
        if row and any(v is not None for v in row):
            return tuple(row)
    return None


def _run_manifest(conn: Any, change_run_id: str) -> Optional[dict[str, Any]]:
    from fortress.api.routes import _change_run                         # lazy: api imports this module at its end

    run = _change_run(conn, change_run_id)
    if run is None:
        return None
    # The change-run API exposes saved feedback as its primary geometry. This
    # review manifest keeps the original model output in the model slot and
    # returns feedback alongside it; the viewer promotes ``correction`` when it
    # renders, so both comparison and primary result stay available.
    model_result = run.get("model_result") or {}
    model_geojson = run.get("model_geojson") if run.get("model_geojson") is not None else run.get("geojson")
    features = _geojson_features(model_geojson)
    try:
        core = conn.execute("SELECT cloud_scenario, cloud_quality, cloud_before_percent, cloud_after_percent, cloud_before_geojson, cloud_after_geojson "
                            "FROM change_runs WHERE change_id = ?", [change_run_id]).fetchone()
    except Exception:  # noqa: BLE001 - a database without the shared catalogue just has no stored cloud outlines
        core = None
    finished = str(run.get("status") or "") in ("completed", "succeeded", "completed_with_warnings")
    if core is None:
        # No copy in the shared master tables (a border-corridor result): the outlines are kept in the Fortress tables.
        own = None
        try:
            own = conn.execute("SELECT cloud_scenario, cloud_quality, cloud_before_geojson, cloud_after_geojson FROM monitoring_change_runs WHERE change_run_id = ?", [change_run_id]).fetchone()
        except Exception:  # noqa: BLE001 - a database from before the columns existed
            own = None
        core = (own[0] if own else None, own[1] if own else None, run.get("cloud_before_percent"), run.get("cloud_after_percent"),
                own[2] if own else None, own[3] if own else None)
    approved_cloud_before = _approved_component_from_conn(
        conn, kind="cloud", side="before", change_run_id=change_run_id,
    )
    approved_cloud_after = _approved_component_from_conn(
        conn, kind="cloud", side="after", change_run_id=change_run_id,
    )
    # The original cloud outlines remain in change_runs for provenance. An
    # approved review is the presentation layer for just its corresponding
    # image, leaving the other side untouched.
    cloud_denominator = run.get("valid_area_sq_m") or run.get("total_area_sq_m")
    before_percent, after_percent = core[2], core[3]
    if cloud_denominator and float(cloud_denominator) > 0:
        if approved_cloud_before and approved_cloud_before.get("area_sq_m") is not None:
            before_percent = 100.0 * float(approved_cloud_before["area_sq_m"]) / float(cloud_denominator)
        if approved_cloud_after and approved_cloud_after.get("area_sq_m") is not None:
            after_percent = 100.0 * float(approved_cloud_after["area_sq_m"]) / float(cloud_denominator)
    core = (
        core[0], core[1], before_percent, after_percent,
        approved_cloud_before["geojson"] if approved_cloud_before else core[4],
        approved_cloud_after["geojson"] if approved_cloud_after else core[5],
    )
    cloud = _cloud_block(core)
    cloud["before_feedback"] = _approval_ref(approved_cloud_before)
    cloud["after_feedback"] = _approval_ref(approved_cloud_after)
    if (approved_cloud_before or approved_cloud_after) and not cloud["before"]["features"] and not cloud["after"]["features"]:
        cloud["state"] = "none"
    artifacts = {a["kind"]: a["url"] for a in run.get("artifacts", [])}

    def pair(side: str, suffix: str) -> dict[str, Any]:
        desc = run.get(side) or {}
        png = next((u for k, u in artifacts.items() if k.lower().endswith(f"_{suffix}.png")), None)
        pgw = next((u for k, u in artifacts.items() if k.lower().endswith(f"_{suffix}.pgw")), None)
        acq_date = str(run.get(f"{'before' if side == 'before' else 'after'}_date") or "") or None
        mosaic_id = desc.get("mosaic_id")
        loc_id = run.get("location_id")
        if loc_id is None and run.get("location_name"):
            try:
                row_loc = conn.execute(
                    "SELECT location_id FROM locations WHERE lower(location_name) = lower(?)",
                    [run.get("location_name")],
                ).fetchone()
                if row_loc:
                    loc_id = row_loc[0]
            except Exception:
                pass
        if mosaic_id is None and loc_id and acq_date:
            try:
                row = conn.execute(
                    "SELECT mosaic_id FROM mosaics WHERE location_id = ? AND acquisition_date = CAST(? AS DATE) ORDER BY mosaic_no DESC LIMIT 1",
                    [loc_id, acq_date],
                ).fetchone()
                if row:
                    mosaic_id = row[0]
            except Exception:
                pass
        if mosaic_id is not None:
            mosaic_id = _public_mosaic_id(mosaic_id)
        image_url = f"/mosaics/image/{mosaic_id}" if mosaic_id is not None else (png or desc.get("image_url"))
        kind = "mosaic" if mosaic_id is not None else ("artifact" if (png and pgw) else "none")
        return {
            "date": acq_date,
            "mosaic_id": mosaic_id,
            "image_url": image_url,
            "world_file_url": pgw,
            "kind": kind,
            # the result's own picture as map tiles (resampled once), when it is not a catalogued mosaic: no size limit and nothing decoded in the page
            "tiles_info_url": f"/fortress/change-runs/{quote(change_run_id, safe='')}/tiles/{suffix}/info" if kind == "artifact" else None,
        }

    aoi = run.get("aoi") or {}
    return _in_date_order({
        "key": {"kind": "run", "change_run_id": change_run_id},
        "location": {"id": run.get("location_id"), "name": run.get("location_name"), "center_lat": aoi.get("center_lat"),
                     "center_lon": aoi.get("center_lon"), "radius_m": aoi.get("radius_m"), "area": aoi.get("square_geometry") or aoi.get("geometry")},
        "dates": {"before": str(run.get("before_date") or "") or None, "after": str(run.get("after_date") or "") or None},
        "model": {"name": run.get("model"), "threshold": run.get("threshold")},
        "imagery": {"before": pair("before", "past"), "after": pair("after", "present")},
        "change": {"state": _state_change(len(features), finished, True), "source": "database" if features else "none", "count": len(features),
                   "area_sq_m": model_result.get("changed_area_sq_m", run.get("changed_area_sq_m")),
                   "percent": model_result.get("changed_area_percent", run.get("changed_area_percent")),
                   "valid_area_sq_m": run.get("valid_area_sq_m"), "total_area_sq_m": run.get("total_area_sq_m"),
                   "geojson": {"type": "FeatureCollection", "features": features}},
        "cloud": cloud,
        "snow": _snow_block(_snow_row(conn, change_run_id)),
        "status": run.get("status"),
        "download_url": run.get("download_url"),
    })


_EMPTY_FC = {"type": "FeatureCollection", "features": []}


def _approval_ref(result: dict[str, Any] | None) -> dict[str, Any] | None:
    if not result:
        return None
    return {key: result.get(key) for key in ("sample_id", "approved_by", "approved_at")}


def _approved_component_from_conn(
    conn: Any,
    *,
    kind: str,
    side: str | None = None,
    change_run_id: str | None = None,
    file_id: str | None = None,
    location_id: int | None = None,
    before_date: str | None = None,
    after_date: str | None = None,
) -> dict[str, Any] | None:
    """Fetch the latest approved result for one component, never a draft.

    The versioned result tables are authoritative. The older correction/sample
    tables remain a read-only fallback for approvals created before the new
    materialization schema was deployed.
    """
    clauses = ["kind = ?", "status = 'approved'"]
    params: list[Any] = [kind]
    if side is None:
        clauses.append("side IS NULL")
    else:
        clauses.append("side = ?")
        params.append(side)
    if change_run_id and file_id:
        clauses.append("(change_run_id = ? OR file_id = ?)")
        params.extend([change_run_id, file_id])
    elif change_run_id:
        clauses.append("change_run_id = ?")
        params.append(change_run_id)
    elif file_id:
        clauses.append("file_id = ?")
        params.append(file_id)
    elif location_id is not None and before_date and after_date:
        clauses.extend([
            "location_id = ?",
            "before_date = CAST(? AS DATE)",
            "after_date = CAST(? AS DATE)",
        ])
        params.extend([location_id, before_date, after_date])
    else:
        return None

    where = " AND ".join(clauses)
    try:
        row = conn.execute(
            f"""SELECT sample_id, geojson, decision, feature_count, area_sq_m,
                       approved_by, approved_at, source_created_at
                FROM monitoring_approved_results WHERE {where}
                ORDER BY approved_at DESC NULLS LAST, sample_id DESC LIMIT 1""",
            params,
        ).fetchone()
    except Exception:  # existing installation before the additive schema migration
        row = None
    if row:
        try:
            decoded = json.loads(row[1]) if row[1] else _EMPTY_FC
        except (TypeError, ValueError):
            decoded = _EMPTY_FC
        features = _geojson_features(decoded)
        return {
            "state": "approved", "sample_id": row[0], "decision": row[2],
            "count": len(features), "area_sq_m": row[4], "geojson": {
                "type": "FeatureCollection", "features": features,
            },
            "approved_by": row[5],
            "approved_at": row[6].isoformat(timespec="seconds") if row[6] else None,
            "reviewed_by": row[5],
            "reviewed_at": row[6].isoformat(timespec="seconds") if row[6] else None,
            "created_at": row[7].isoformat(timespec="seconds") if row[7] else None,
        }

    # Compatibility fallback. New approvals are always copied to the
    # versioned tables in the same transaction as the status change.
    clauses = ["COALESCE(kind, 'change') = ?", "review_status = 'approved'"]
    params = [kind]
    if side is None:
        clauses.append("side IS NULL")
    else:
        clauses.append("side = ?")
        params.append(side)
    if change_run_id and file_id:
        clauses.append("(change_run_id = ? OR file_id = ?)")
        params.extend([change_run_id, file_id])
    elif change_run_id:
        clauses.append("change_run_id = ?")
        params.append(change_run_id)
    elif file_id:
        clauses.append("file_id = ?")
        params.append(file_id)
    elif location_id is not None and before_date and after_date:
        clauses.extend([
            "location_id = ?",
            "before_date = CAST(? AS DATE)",
            "after_date = CAST(? AS DATE)",
        ])
        params.extend([location_id, before_date, after_date])
    else:
        return None
    row = conn.execute(
        f"""SELECT sample_id, final_geojson, decision, final_area_sq_m,
                   reviewed_by, reviewed_at, created_at
            FROM monitoring_review_samples WHERE {' AND '.join(clauses)}
            ORDER BY COALESCE(reviewed_at, updated_at, created_at) DESC,
                     sample_id DESC LIMIT 1""", params,
    ).fetchone()
    if not row:
        return None
    try:
        decoded = json.loads(row[1]) if row[1] else _EMPTY_FC
    except (TypeError, ValueError):
        decoded = _EMPTY_FC
    features = _geojson_features(decoded)
    return {
        "state": "approved", "sample_id": row[0], "decision": row[2],
        "count": len(features), "area_sq_m": row[3], "geojson": {
            "type": "FeatureCollection", "features": features,
        },
        "approved_by": row[4],
        "approved_at": row[5].isoformat(timespec="seconds") if row[5] else None,
        "reviewed_by": row[4],
        "reviewed_at": row[5].isoformat(timespec="seconds") if row[5] else None,
        "created_at": row[6].isoformat(timespec="seconds") if row[6] else None,
    }


def _primary_feedback_from_conn(conn: Any, *, change_run_id: str | None = None, file_id: str | None = None,
                                location_id: int | None = None, before_date: str | None = None,
                                after_date: str | None = None) -> dict[str, Any]:
    """Use only an admin-approved correction as primary geometry.

    Submitted feedback remains visible in its review workflow, but it must not
    replace model output in operational maps or exports until approved.
    """
    result = _approved_component_from_conn(
        conn, kind="change", change_run_id=change_run_id, file_id=file_id,
        location_id=location_id, before_date=before_date, after_date=after_date,
    )
    if result:
        return result
    return {"state": "none", "sample_id": None, "reviewed_by": None, "reviewed_at": None,
            "approved_by": None, "approved_at": None, "created_at": None,
            "updated_at": None, "decision": None, "area_sq_m": None,
            "count": 0, "geojson": _EMPTY_FC}


def _primary_feedback(*, change_run_id: str | None = None, file_id: str | None = None,
                      location_id: int | None = None, before_date: str | None = None,
                      after_date: str | None = None) -> dict[str, Any]:
    """Use the newest approved feedback as the primary result."""
    return with_ops_read(lambda conn: _primary_feedback_from_conn(
        conn, change_run_id=change_run_id, file_id=file_id,
        location_id=location_id, before_date=before_date, after_date=after_date,
    ))


def _my_samples(conn: Any, **where: Any) -> dict[str, Any]:
    user_id = getattr(_scope.current_scope(), "user_id", None)
    clauses, params = [], []
    for column, value in where.items():
        if value is not None:
            clauses.append(f"{column} = ?")
            params.append(value)
    if not clauses:
        return {"count": 0, "mine": None}
    sql = "FROM monitoring_review_samples WHERE (" + " OR ".join(clauses) + ")"
    count = conn.execute("SELECT COUNT(*) " + sql, params).fetchone()[0]
    mine = None
    if user_id:
        row = conn.execute("SELECT sample_id, decision, created_at " + sql + " AND user_id = ? ORDER BY created_at DESC LIMIT 1", params + [user_id]).fetchone()
        if row:
            mine = {"sample_id": row[0], "decision": row[1], "created_at": row[2].isoformat(timespec="seconds")}
    by_part: dict[str, Any] = {}
    if user_id:
        for sid, decision, created, kind, side in conn.execute(
                "SELECT sample_id, decision, created_at, COALESCE(kind, 'change'), side " + sql + " AND user_id = ? ORDER BY created_at ASC", params + [user_id]).fetchall():
            by_part["change" if kind == "change" else f"cloud_{side}"] = {"sample_id": sid, "decision": decision, "created_at": created.isoformat(timespec="seconds")}
    return {"count": int(count), "mine": by_part.get("change", mine if mine and not by_part else None), "mine_by_part": by_part}


def _output_files(file_id: str) -> dict[str, Any]:
    """What the temporary output folder of an assistant run still holds (it is cleared after a few hours)."""
    try:
        from geoint.sdk.core import cd_outputs as cd
    except Exception:  # noqa: BLE001
        return {}
    kinds = ("past_png", "past_pgw", "present_png", "present_pgw", "geojson", "cloud_geojson", "snow_geojson")
    found: dict[str, Any] = {}
    for kind in kinds:
        try:
            path = cd._resolve(file_id, kind)
        except Exception:  # noqa: BLE001
            path = None
        if path is not None:
            found[kind] = path
    return found


def _read_json(path: Any) -> Any:
    try:
        return json.loads(open(path, encoding="utf-8").read())
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------------------------------------------- golden samples
class SampleFeature(BaseModel):
    feature_id: str = Field(min_length=1, max_length=120)
    origin: Literal["model", "user"]
    status: Literal["kept", "edited", "deleted", "added"]
    geometry: Optional[dict[str, Any]] = None              # the final geometry (``None`` when deleted)
    original_geometry: Optional[dict[str, Any]] = None     # what the model drew (``None`` when added)
    label_id: Optional[str] = Field(default=None, max_length=80)
    label: Optional[str] = Field(default=None, max_length=80)
    color: Optional[str] = Field(default=None, max_length=20)
    properties: dict[str, Any] = {}


class SampleIn(BaseModel):
    idempotency_key: Optional[str] = Field(default=None, max_length=80)
    source_kind: Literal["alert", "assistant", "timeline", "other"] = "other"
    change_run_id: Optional[str] = Field(default=None, max_length=80)
    file_id: Optional[str] = Field(default=None, max_length=300)
    location_id: Optional[int] = None
    location_name: Optional[str] = Field(default=None, max_length=200)
    before_date: Optional[date] = None
    after_date: Optional[date] = None
    model: Optional[str] = Field(default=None, max_length=80)
    threshold: Optional[float] = None
    before_mosaic_id: Optional[str] = Field(default=None, max_length=40)
    after_mosaic_id: Optional[str] = Field(default=None, max_length=40)
    decision: Literal["accepted", "corrected", "no_change"]
    kind: Literal["change", "cloud"] = "change"
    side: Optional[Literal["before", "after"]] = None          # which picture a cloud sample is about
    features: list[SampleFeature] = Field(default=[], max_length=MAX_FEATURES)
    ops: list[dict[str, Any]] = Field(default=[], max_length=3000)
    note: str = Field(default="", max_length=2000)
    client: dict[str, Any] = {}
    edit_lock_token: Optional[str] = Field(default=None, max_length=128)


class ReviewEditLockIn(BaseModel):
    change_run_id: Optional[str] = Field(default=None, max_length=80)
    file_id: Optional[str] = Field(default=None, max_length=300)
    sample_id: Optional[str] = Field(default=None, max_length=80)
    location_id: Optional[int] = None
    before_date: Optional[date] = None
    after_date: Optional[date] = None
    lock_token: str = Field(min_length=24, max_length=128)


def _jdump(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), default=str)


_ADMIN_BASELINE_KEY = "_fortress_admin_baseline"


def _capture_admin_baseline(properties: dict[str, Any], *, status: str, geometry_json: str | None,
                            label: str | None) -> dict[str, Any]:
    """Remember a feature's state before the first admin edit, so reversions are detectable."""
    if _ADMIN_BASELINE_KEY in properties:
        return properties
    geometry = None
    if geometry_json:
        try:
            parsed = _clean_geometry(json.loads(geometry_json))
            geometry = mapping(parsed) if parsed is not None else None
        except (TypeError, ValueError):
            geometry = None
    properties[_ADMIN_BASELINE_KEY] = {
        "exists": status != "deleted",
        "geometry": geometry,
        "label": label,
    }
    return properties


def _admin_baseline_changed(properties: dict[str, Any], *, status: str, geometry_json: str | None,
                            label: str | None) -> bool | None:
    """Return whether the current annotation differs from its pre-admin state; None means legacy data."""
    baseline = properties.get(_ADMIN_BASELINE_KEY)
    if not isinstance(baseline, dict):
        return None
    current_exists = status != "deleted"
    if current_exists != bool(baseline.get("exists")):
        return True
    if not current_exists:
        return False
    original = _clean_geometry(baseline.get("geometry"))
    current = None
    if geometry_json:
        try:
            current = _clean_geometry(json.loads(geometry_json))
        except (TypeError, ValueError):
            current = None
    if (original is None) != (current is None):
        return True
    if original is not None and current is not None and not original.equals(current):
        return True
    original_label = baseline.get("label")
    return original_label != label


def _legacy_admin_delta(*, origin: str, status: str, geometry_json: str | None,
                        original_geometry_json: str | None, label: str | None,
                        original_label: str | None) -> bool:
    """Approximate current net change for older review rows that predate admin baselines."""
    if status == "deleted" or origin == "user":
        return status != "kept"
    current = _clean_geometry(json.loads(geometry_json)) if geometry_json else None
    original = _clean_geometry(json.loads(original_geometry_json)) if original_geometry_json else None
    shape_changed = (current is None) != (original is None) or (
        current is not None and original is not None and not current.equals(original)
    )
    label_changed = original_label is not None and label != original_label
    if original_label is None and not shape_changed:
        return status == "edited"
    return shape_changed or label_changed


def _admin_touch_map(ops: list[Any]) -> dict[str, dict[str, Any]]:
    touched: dict[str, dict[str, Any]] = {}
    for item in ops:
        if not isinstance(item, dict) or not str(item.get("op") or "").startswith("admin_"):
            continue
        for key in ("feature_ids", "created_feature_ids"):
            ids = item.get(key)
            if isinstance(ids, list):
                for feature_id in ids:
                    if isinstance(feature_id, str) and feature_id:
                        touched[feature_id] = {"actor": item.get("actor"), "at": item.get("at")}
    return touched


def _public_review_properties(properties: dict[str, Any]) -> dict[str, Any]:
    """Keep admin comparison metadata private to the review feature row."""
    return {key: value for key, value in properties.items() if key != _ADMIN_BASELINE_KEY}


def _feedback_properties(feature: SampleFeature) -> tuple[dict[str, Any], Optional[str], Optional[str]]:
    """Return canonical GIAS label metadata for one separately stored feedback shape."""
    props = dict(feature.properties or {})
    raw_id = str(feature.label_id or props.get("label_id") or "").strip().lower()
    raw_label = str(feature.label or props.get("label") or props.get("feature_class") or props.get("class") or "").strip()
    raw_color = str(feature.color or props.get("color") or "").strip().lower()
    id_label = _GIAS_LABEL_BY_ID.get(raw_id) or _GIAS_LABEL_ALIASES.get(raw_id)
    normalized_label = _GIAS_LABEL_ALIASES.get(raw_label.lower(), raw_label)
    name_label = next((name for name in GIAS_FEEDBACK_LABELS if name.lower() == normalized_label.lower()), None)
    color_label = _GIAS_LABEL_BY_COLOR.get(raw_color)
    candidate = id_label or name_label or (color_label if not raw_label else None)
    candidate_color = GIAS_FEEDBACK_LABELS[candidate]["color"] if candidate else None
    metadata_conflict = (raw_id and not id_label) or (raw_label and not name_label) or (id_label and raw_label and name_label != id_label)
    color_conflict = bool(raw_color and candidate_color and raw_color != candidate_color.lower())
    if feature.status == "deleted" and (not candidate or metadata_conflict or color_conflict):
        # Keep an unlabeled removed model polygon as unlabeled. It is not part
        # of the final geometry, so no class needs to be guessed for it.
        for key in ("label_id", "label", "color", "feature_class", "class"):
            props.pop(key, None)
        return props, None, None
    if raw_id and not id_label:
        allowed_ids = ", ".join(item["id"] for item in GIAS_FEEDBACK_LABELS.values())
        raise HTTPException(status_code=400, detail=f"Polygon {feature.feature_id} has an unknown GIAS label ID; use one of: {allowed_ids}")
    if id_label and raw_label and name_label != id_label:
        raise HTTPException(status_code=400, detail=f"Polygon {feature.feature_id} has conflicting label ID and label name")
    if raw_label and not name_label and not id_label:
        allowed = ", ".join(GIAS_FEEDBACK_LABELS)
        raise HTTPException(status_code=400, detail=f"Polygon {feature.feature_id} needs a GIAS label assigned; choose one of: {allowed}")
    label_was_selected = bool(raw_id or raw_label or color_label)
    label = candidate
    if not label:
        # If the user did not select a label, do not make it as "Others".
        # Leave label unset and assign the red color given for Infrastructure (#b91c1c).
        infra_color = GIAS_FEEDBACK_LABELS["Infrastructure"]["color"]
        for key in ("label_id", "label", "feature_class", "class"):
            props.pop(key, None)
        props["color"] = infra_color
        return props, None, infra_color
    if label not in GIAS_FEEDBACK_LABELS:
        allowed = ", ".join(GIAS_FEEDBACK_LABELS)
        raise HTTPException(status_code=400, detail=f"Polygon {feature.feature_id} must use one of: {allowed}")
    expected_color = GIAS_FEEDBACK_LABELS[label]["color"]
    if label_was_selected and raw_color and raw_color != expected_color.lower():
        raise HTTPException(status_code=400, detail=f"Polygon {feature.feature_id} has the wrong color for label {label}")
    props.update({
        "label_id": GIAS_FEEDBACK_LABELS[label]["id"],
        "label": label,
        "color": expected_color,
    })
    return props, label, expected_color


def _summary(r: Any) -> dict[str, Any]:
    keys = ("sample_id", "created_at", "updated_at", "username", "source_kind", "change_run_id", "file_id", "location_id", "location_name", "before_date", "after_date",
            "decision", "n_model", "n_kept", "n_edited", "n_deleted", "n_added", "model_area_sq_m", "final_area_sq_m", "iou_model_vs_final", "note", "review_status", "reviewed_by", "reviewed_at", "kind", "side")
    d = dict(zip(keys, r))
    for k in ("created_at", "updated_at", "reviewed_at"):
        d[k] = d[k].isoformat(timespec="seconds") if d[k] is not None else None
    for k in ("before_date", "after_date"):
        d[k] = str(d[k]) if d[k] is not None else None
    return d


_SUMMARY_SQL = ("SELECT sample_id, created_at, updated_at, username, source_kind, change_run_id, file_id, location_id, location_name, before_date, after_date, decision, "
                "n_model, n_kept, n_edited, n_deleted, n_added, model_area_sq_m, final_area_sq_m, iou_model_vs_final, note, review_status, reviewed_by, reviewed_at, COALESCE(kind, 'change'), side FROM monitoring_review_samples")


class StatusIn(BaseModel):
    status: Literal["approved", "rejected", "submitted"]
    edit_lock_token: str = Field(min_length=24, max_length=128)


class DeleteAnnotationsIn(BaseModel):
    feature_ids: list[str] = Field(min_length=1, max_length=MAX_FEATURES)
    edit_lock_token: str = Field(min_length=24, max_length=128)


class RestoreAnnotationsIn(BaseModel):
    feature_ids: list[str] = Field(min_length=1, max_length=MAX_FEATURES)
    edit_lock_token: str = Field(min_length=24, max_length=128)


class AnnotationGeometryChange(BaseModel):
    feature_id: str = Field(min_length=1, max_length=120)
    geometry: Optional[dict[str, Any]] = None
    label_id: Optional[Literal["road", "infrastructure", "Military Deployment", "others", ""]] = None


class AnnotationAdditionIn(BaseModel):
    geometry: dict[str, Any]
    label_id: Optional[Literal["road", "infrastructure", "Military Deployment", "others", ""]] = None


class AnnotationGeometryUpdateIn(BaseModel):
    features: list[AnnotationGeometryChange] = Field(default_factory=list, max_length=MAX_FEATURES)
    additions: list[AnnotationAdditionIn] = Field(default_factory=list, max_length=MAX_FEATURES)
    edit_lock_token: str = Field(min_length=24, max_length=128)


class AnnotationFlagIn(BaseModel):
    sample_id: str = Field(min_length=1, max_length=80)
    feature_id: str = Field(min_length=1, max_length=120)
    reason: Literal["Incorrect geometry", "Incorrect label", "False positive", "Missing area", "Duplicate annotation", "Requires review", "Other"]
    comment: str = Field(default="", max_length=2000)
    edit_lock_token: str = Field(min_length=24, max_length=128)


class AnnotationFlagStatusIn(BaseModel):
    status: Literal["flagged", "under_review", "resolved", "cleared"]
    edit_lock_token: str = Field(min_length=24, max_length=128)


def _save_correction_snapshot(conn: Any, sample: tuple[Any, ...], status: str, actor: str, reviewed_at: datetime) -> None:
    """Materialize reviewed geometry in a separate table in this DB, never in source result tables."""
    (sample_id, run_id, file_id, location_id, location_name, before_date, after_date,
     decision, area_sq_m, geojson, created_at) = sample
    try:
        decoded = json.loads(geojson) if geojson else _EMPTY_FC
    except (TypeError, ValueError):
        decoded = _EMPTY_FC
    canonical = {"type": "FeatureCollection", "features": _geojson_features(decoded)}
    conn.execute(
        """INSERT INTO monitoring_corrections
           (correction_id, sample_id, change_run_id, file_id, location_id, location_name, before_date, after_date,
            decision, feature_count, area_sq_m, geojson, status, reviewed_by, reviewed_at, source_created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT (sample_id) DO UPDATE SET
             change_run_id = excluded.change_run_id, file_id = excluded.file_id,
             location_id = excluded.location_id, location_name = excluded.location_name,
             before_date = excluded.before_date, after_date = excluded.after_date,
             decision = excluded.decision, feature_count = excluded.feature_count,
             area_sq_m = excluded.area_sq_m, geojson = excluded.geojson,
             status = excluded.status, reviewed_by = excluded.reviewed_by,
             reviewed_at = excluded.reviewed_at, source_created_at = excluded.source_created_at""",
        [sample_id, sample_id, run_id, file_id, location_id, location_name, before_date, after_date, decision,
         len(canonical["features"]), area_sq_m, _jdump(canonical), status, actor, reviewed_at, created_at],
    )


def _save_approved_result_snapshot(
    conn: Any, sample_id: str, status: str, actor: str, reviewed_at: datetime,
) -> bool:
    """Materialize an approved change/cloud review as a versioned result.

    `monitoring_change_features`, the master catalog, and cloud source outlines
    are never updated. Each approval is linked to its submitted sample and
    original run; geometry is stored both as a FeatureCollection and as
    normalized child rows for direct spatial/query use.
    """
    sample = conn.execute(
        """SELECT sample_id, change_run_id, file_id, location_id, location_name,
                  before_date, after_date, decision, final_area_sq_m,
                  final_geojson, created_at, COALESCE(kind, 'change'), side
             FROM monitoring_review_samples WHERE sample_id = ?""",
        [sample_id],
    ).fetchone()
    if not sample:
        return False
    (sid, run_id, file_id, location_id, location_name, before_date, after_date,
     decision, area_sq_m, raw_geojson, created_at, kind, side) = sample
    if status != "approved":
        # If an already approved item is reopened for rework or rejected, it
        # must stop being the current visualization. Keep its version and
        # children for audit/history.
        conn.execute(
            "UPDATE monitoring_approved_results SET status = ?, approved_by = ?, approved_at = ? WHERE sample_id = ?",
            [status, actor, reviewed_at, sid],
        )
        return False

    try:
        decoded = json.loads(raw_geojson) if raw_geojson else _EMPTY_FC
    except (TypeError, ValueError):
        decoded = _EMPTY_FC
    features = _geojson_features(decoded)
    source_metadata: dict[str, Any] = {}
    if kind == "change" and run_id:
        try:
            source_row = conn.execute(
                "SELECT change_geojson FROM change_runs WHERE change_id = ?", [run_id]
            ).fetchone()
            source_payload = json.loads(source_row[0]) if source_row and source_row[0] else None
            if isinstance(source_payload, dict) and isinstance(source_payload.get("metadata"), dict):
                source_metadata = dict(source_payload["metadata"])
        except Exception:  # old/imported results may not have a shared catalog row
            source_metadata = {}
    canonical = {
        "type": "FeatureCollection",
        "name": location_name or str(run_id or file_id or sample_id),
        "metadata": {
            **source_metadata,
            "source": "monitoring_approved_results",
            "approved_sample_id": str(sample_id),
            "approved_by": actor,
            "approved_at": reviewed_at.isoformat(timespec="seconds") + "Z",
        },
        "features": features,
    }
    conn.execute(
        """INSERT INTO monitoring_approved_results
           (approved_result_id, sample_id, change_run_id, file_id, location_id,
            location_name, before_date, after_date, kind, side, decision,
            feature_count, area_sq_m, geojson, status, approved_by, approved_at,
            source_created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'approved', ?, ?, ?)
           ON CONFLICT (sample_id) DO UPDATE SET
             change_run_id = excluded.change_run_id, file_id = excluded.file_id,
             location_id = excluded.location_id, location_name = excluded.location_name,
             before_date = excluded.before_date, after_date = excluded.after_date,
             kind = excluded.kind, side = excluded.side, decision = excluded.decision,
             feature_count = excluded.feature_count, area_sq_m = excluded.area_sq_m,
             geojson = excluded.geojson, status = 'approved',
             approved_by = excluded.approved_by, approved_at = excluded.approved_at,
             source_created_at = excluded.source_created_at""",
        [sid, sid, run_id, file_id, location_id, location_name, before_date,
         after_date, kind, side, decision, len(features), area_sq_m,
         _jdump(canonical), actor, reviewed_at, created_at],
    )
    conn.execute(
        "DELETE FROM monitoring_approved_result_features WHERE approved_result_id = ?",
        [sid],
    )
    originals = {
        str(row[0]): row[1]
        for row in conn.execute(
            "SELECT feature_id, original_geometry_geojson FROM monitoring_review_sample_features WHERE sample_id = ?",
            [sid],
        ).fetchall()
    }
    rows = []
    for feature in features:
        properties = feature.get("properties") or {}
        feature_id = str(feature.get("id") or properties.get("feature_id") or "")
        geometry = feature.get("geometry")
        if not feature_id or not geometry:
            continue
        try:
            area = _area_sq_m(shape(geometry))
        except Exception:  # malformed geometry is excluded from the normalized index
            area = 0.0
        rows.append((
            sid, feature_id, properties.get("origin"), properties.get("status"),
            properties.get("label"), properties.get("color"), area,
            _jdump(geometry), originals.get(feature_id), _jdump(properties),
        ))
    if rows:
        conn.executemany(
            """INSERT INTO monitoring_approved_result_features
               (approved_result_id, feature_id, origin, status, label, color,
                area_sq_m, geometry_geojson, original_geometry_geojson, properties_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            rows,
        )
    return True


