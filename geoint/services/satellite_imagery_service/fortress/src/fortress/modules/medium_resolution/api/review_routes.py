"""HTTP routes (thin handlers). The logic lives in fortress.modules.medium_resolution.change_detection.review.workflow."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from typing import Any, Optional
from fastapi.responses import JSONResponse, Response
import json
from fortress.modules.medium_resolution.change_detection.review import workflow as svc
from fortress.modules.medium_resolution.change_detection.review.workflow import AnnotationFlagIn, AnnotationFlagStatusIn, AnnotationGeometryUpdateIn, DeleteAnnotationsIn, RestoreAnnotationsIn, ReviewEditLockIn, SampleIn, StatusIn

router = APIRouter(prefix="/review", tags=["fortress-review"])

@router.get("/runs/{change_run_id}")
def review_run(change_run_id: str) -> dict[str, Any]:
    """Everything the viewer needs for a scan result (the target of an alert link)."""
    def read(conn: Any) -> Optional[dict[str, Any]]:
        manifest = svc._run_manifest(conn, change_run_id)
        if manifest is not None:
            manifest["samples"] = svc._my_samples(conn, change_run_id=change_run_id)
        return manifest

    manifest = svc.with_ops_read(read)
    if manifest is None:
        raise HTTPException(status_code=404, detail="Change run not found")
    manifest["correction"] = svc._primary_feedback(
        change_run_id=change_run_id,
        location_id=manifest["location"].get("id"),
        before_date=manifest["dates"].get("before"),
        after_date=manifest["dates"].get("after"),
    )
    return manifest


@router.get("/outputs/{file_id}")
def review_output(file_id: str) -> dict[str, Any]:
    """The same manifest for an assistant result, identified by its output id (``<place>_<before>_<after>_<model>``)."""
    m = svc._FILE_ID.match(file_id or "")
    if not m and svc._UUID.match(str(file_id or "").strip()):
        # An assistant cache row without a geojson_path hands out the change-run UUID as
        # its file id; serve it from the stored run (the same manifest /review/runs/{id}
        # returns) so an existing result is not rejected as unknown.
        fid = str(file_id).strip()

        def read_run(conn: Any) -> Optional[dict[str, Any]]:
            manifest = svc._run_manifest(conn, fid)
            if manifest is None:
                return None
            manifest["key"] = {"kind": "output", "file_id": fid, "change_run_id": fid}
            manifest["samples"] = svc._my_samples(conn, change_run_id=fid, file_id=fid)
            return manifest

        manifest = svc.with_ops_read(read_run)
        if manifest is None:
            raise HTTPException(status_code=404, detail="No change-detection run found for this id.")
        manifest["correction"] = svc._primary_feedback(
            change_run_id=fid,
            file_id=fid,
            location_id=manifest.get("location", {}).get("id"),
            before_date=manifest.get("dates", {}).get("before"),
            after_date=manifest.get("dates", {}).get("after"),
        )
        return manifest
    if not m:
        raise HTTPException(status_code=404, detail="No change-detection run found for this id.")
    name, pre, post, model = m.group("name"), m.group("pre"), m.group("post"), m.group("model")
    norm = lambda t: "".join(ch for ch in str(t).lower() if ch.isalnum())     # noqa: E731

    def read(conn: Any) -> dict[str, Any]:
        loc = None
        for lid, lname in conn.execute("SELECT location_id, location_name FROM locations").fetchall():
            if norm(lname) == norm(name):
                loc = (int(lid), str(lname))
                break
        run_id = None
        if loc:
            row = conn.execute("SELECT change_id FROM change_runs WHERE location_id = ? AND before_date = CAST(? AS DATE) AND after_date = CAST(? AS DATE) "
                               "ORDER BY created_at DESC LIMIT 1", [loc[0], pre, post]).fetchone()
            run_id = row[0] if row else None
        base = svc._run_manifest(conn, str(run_id)) if run_id else None
        files = svc._output_files(file_id)
        if base is None:
            aoi = conn.execute("SELECT center_lat, center_lon, radius_m FROM locations WHERE location_id = ?", [loc[0]]).fetchone() if loc else None
            change = svc._geojson_features(svc._read_json(files["geojson"])) if "geojson" in files else []
            cloud_before, cloud_after = svc._split_cloud_pair(
                svc._read_json(files["cloud_geojson"]) if "cloud_geojson" in files else None
            )
            cloud = svc._cloud_block(None, cloud_before, cloud_after)
            snow_b, snow_a = svc._split_snow_by_side(svc._read_json(files["snow_geojson"]) if "snow_geojson" in files else None)
            snow = svc._snow_block(None, {"type": "FeatureCollection", "features": snow_b} if snow_b else None, {"type": "FeatureCollection", "features": snow_a} if snow_a else None)
            cloud["before_feedback"] = None
            cloud["after_feedback"] = None
            for side in ("before", "after"):
                approved_cloud = svc._approved_component_from_conn(
                    conn, kind="cloud", side=side, file_id=file_id,
                )
                if approved_cloud:
                    cloud[side] = approved_cloud["geojson"]
                    cloud[f"{side}_feedback"] = svc._approval_ref(approved_cloud)
            base = {
                "key": {"kind": "output", "file_id": file_id},
                "location": {"id": loc[0] if loc else None, "name": loc[1] if loc else name.replace("_", " "),
                             "center_lat": aoi[0] if aoi else None, "center_lon": aoi[1] if aoi else None, "radius_m": aoi[2] if aoi else None, "area": None},
                "dates": {"before": pre, "after": post}, "model": {"name": model, "threshold": None},
                "imagery": {"before": {"date": pre, "mosaic_id": None, "image_url": None, "world_file_url": None, "kind": "none"},
                            "after": {"date": post, "mosaic_id": None, "image_url": None, "world_file_url": None, "kind": "none"}},
                "change": {"state": "found" if change else ("none" if files else "unavailable"), "source": "file" if change else "none", "count": len(change),
                           "area_sq_m": None, "percent": None, "valid_area_sq_m": None, "total_area_sq_m": None,
                           "geojson": {"type": "FeatureCollection", "features": change}},
                "cloud": cloud, "snow": snow,
                "status": "completed" if files else None, "download_url": None,
            }
        base["key"] = {"kind": "output", "file_id": file_id, "change_run_id": run_id}
        if run_id is None:
            base = svc._in_date_order(base)                                # a result with no stored run: still show the earlier day as "before"
        # The picture files of the assistant run, when they are still on disk, are the exact pair the model compared: ``past`` is the first
        # date of the id and ``present`` the second, which are swapped here when the first date is the later one.
        root = f"/sidecar/assistant/cd-outputs/{svc.quote(file_id, safe='')}"
        flipped = pre > post
        for side, kind, d_val in ((("after", "past", post), ("before", "present", pre)) if flipped else (("before", "past", pre), ("after", "present", post))):
            m_id = None
            if loc and d_val:
                try:
                    r = conn.execute(
                        "SELECT mosaic_id FROM mosaics WHERE location_id = ? AND acquisition_date = CAST(? AS DATE) ORDER BY mosaic_no DESC LIMIT 1",
                        [loc[0], d_val],
                    ).fetchone()
                    if r:
                        m_id = r[0]
                except Exception:
                    pass
            if m_id is not None:
                pub_id = svc._public_mosaic_id(m_id)
                base["imagery"][side].update(
                    mosaic_id=pub_id,
                    image_url=f"/mosaics/image/{pub_id}",
                    kind="mosaic",
                )
            elif f"{kind}_png" in files and f"{kind}_pgw" in files:
                base["imagery"][side].update(
                    image_url=f"{root}/{kind}_png",
                    world_file_url=f"{root}/{kind}_pgw",
                    kind="artifact",
                )
            if f"{kind}_pgw" in files and not base["imagery"][side].get("world_file_url"):
                base["imagery"][side]["world_file_url"] = f"{root}/{kind}_pgw"
        if loc or any(base["imagery"][s].get("mosaic_id") is not None for s in ("before", "after")):
            base["status"] = "completed"
        base["samples"] = svc._my_samples(conn, file_id=file_id, change_run_id=str(run_id) if run_id else None)
        return base

    manifest = svc.with_ops_read(read)
    manifest["correction"] = svc._primary_feedback(
        change_run_id=manifest.get("key", {}).get("change_run_id"),
        file_id=file_id,
        location_id=manifest.get("location", {}).get("id"),
        before_date=manifest.get("dates", {}).get("before"),
        after_date=manifest.get("dates", {}).get("after"),
    )
    # File-only assistant results can outlive neither their temporary files
    # nor a DB change-run row. If an approved sample is linked by file_id,
    # promote its geometry for the same result viewer and keep the model output
    # available as provenance.
    if manifest["correction"]["state"] == "approved" and not manifest.get("key", {}).get("change_run_id"):
        manifest["change"]["model_geojson"] = manifest["change"]["geojson"]
        manifest["change"]["geojson"] = manifest["correction"]["geojson"]
        manifest["change"]["count"] = manifest["correction"]["count"]
        manifest["change"]["area_sq_m"] = manifest["correction"]["area_sq_m"]
        manifest["change"]["state"] = "found" if manifest["correction"]["count"] else "none"
    return manifest


@router.post("/edit-locks/acquire")
def acquire_review_edit_lock(body: ReviewEditLockIn) -> JSONResponse:
    if body.sample_id is not None:
        raise HTTPException(status_code=400, detail="Use a result identity to edit feedback")
    return svc._acquire_review_edit_lock(body)


@router.post("/edit-locks/heartbeat")
def heartbeat_review_edit_lock(body: ReviewEditLockIn) -> JSONResponse:
    if body.sample_id is not None:
        raise HTTPException(status_code=400, detail="Use a result identity to edit feedback")
    return svc._heartbeat_review_edit_lock(body)


@router.post("/edit-locks/release")
def release_review_edit_lock(body: ReviewEditLockIn) -> dict[str, bool]:
    if body.sample_id is not None:
        raise HTTPException(status_code=400, detail="Use a result identity to edit feedback")
    return svc._release_review_edit_lock(body)


@router.post("/admin/edit-locks/acquire")
def acquire_admin_review_edit_lock(body: ReviewEditLockIn) -> JSONResponse:
    if not body.sample_id or any((body.change_run_id, body.file_id, body.location_id is not None)):
        raise HTTPException(status_code=400, detail="An administrator validation lock must identify one submitted sample")
    return svc._acquire_review_edit_lock(body)


@router.post("/admin/edit-locks/heartbeat")
def heartbeat_admin_review_edit_lock(body: ReviewEditLockIn) -> JSONResponse:
    if not body.sample_id or any((body.change_run_id, body.file_id, body.location_id is not None)):
        raise HTTPException(status_code=400, detail="An administrator validation lock must identify one submitted sample")
    return svc._heartbeat_review_edit_lock(body)


@router.post("/admin/edit-locks/release")
def release_admin_review_edit_lock(body: ReviewEditLockIn) -> dict[str, bool]:
    if not body.sample_id or any((body.change_run_id, body.file_id, body.location_id is not None)):
        raise HTTPException(status_code=400, detail="An administrator validation lock must identify one submitted sample")
    return svc._release_review_edit_lock(body)


@router.post("/samples", status_code=201)
def submit_sample(body: SampleIn) -> dict[str, Any]:
    """Store a corrected result. The server re-checks every polygon, recomputes the areas and the overlap with what the model drew, and
    records who submitted it."""
    if body.location_id is not None and not svc._scope.location_visible(body.location_id):
        raise HTTPException(status_code=404, detail="Change run not found")      # a place the person was not given does not exist for them
    if body.kind == "cloud" and body.side is None:
        raise HTTPException(status_code=400, detail="Say which picture the cloud outline is for (before or after)")
    if body.kind == "change":
        body.side = None
    if not (body.change_run_id or body.file_id or body.location_id is not None):
        raise HTTPException(status_code=400, detail="Say which result this correction belongs to")
    lock_key = svc._review_edit_lock_key(change_run_id=body.change_run_id, file_id=body.file_id, location_id=body.location_id,
                                     before_date=body.before_date, after_date=body.after_date)
    if not body.edit_lock_token or not svc._REVIEW_LOCK_TOKEN.fullmatch(body.edit_lock_token):
        raise HTTPException(status_code=423, detail="Open this result in edit mode to acquire its editing lock")

    rows, originals, finals, vertices = [], [], [], 0
    seen: set[str] = set()
    counts = {"kept": 0, "edited": 0, "deleted": 0, "added": 0}
    for f in body.features:
        if f.feature_id in seen:
            raise HTTPException(status_code=400, detail=f"Polygon {f.feature_id} is listed twice")
        seen.add(f.feature_id)
        final = svc._clean_geometry(f.geometry) if f.status != "deleted" else None
        original = svc._clean_geometry(f.original_geometry) if f.origin == "model" else None
        if f.status != "deleted" and final is None:
            raise HTTPException(status_code=400, detail=f"Polygon {f.feature_id} is not a valid area")
        if f.origin == "model" and f.status in ("kept", "edited", "deleted") and original is None:
            raise HTTPException(status_code=400, detail=f"Polygon {f.feature_id} is missing what the model drew")
        if f.status == "added" and f.origin != "user":
            raise HTTPException(status_code=400, detail=f"Polygon {f.feature_id}: only a drawn polygon can be 'added'")
        feedback_properties, feedback_label, feedback_color = svc._feedback_properties(f)
        if final is not None:
            vertices += svc._vertex_count(final)
            finals.append(final)
        if original is not None:
            originals.append(original)
        counts[f.status] += 1
        rows.append((f, final, original, feedback_properties, feedback_label, feedback_color))
    if vertices > svc.MAX_VERTICES:
        raise HTTPException(status_code=400, detail="That is too much detail to store; simplify the drawing")
    if body.decision == "no_change" and finals:
        raise HTTPException(status_code=400, detail="'No change' cannot have polygons")
    if body.decision == "accepted" and (counts["edited"] or counts["deleted"] or counts["added"]):
        raise HTTPException(status_code=400, detail="'Accepted' means nothing was changed")

    final_union = svc.unary_union(finals) if finals else None
    original_union = svc.unary_union(originals) if originals else None
    iou = svc._iou(original_union, final_union)
    sample_id = svc.new_id()
    submitted_at = svc._now()
    actor = svc._scope.current_actor("api") or "api"
    scope = svc._scope.current_scope()
    user_id = getattr(scope, "user_id", None)
    username = actor.split(":", 1)[1] if ":" in actor else actor
    original_fc = {"type": "FeatureCollection", "features": [{"type": "Feature", "id": f.feature_id, "properties": {**props, "origin": f.origin, "status": f.status}, "geometry": svc.mapping(o)} for f, _, o, props, _label, _color in rows if o is not None]}
    final_fc = {"type": "FeatureCollection", "features": [{"type": "Feature", "id": f.feature_id, "properties": {**props, "origin": f.origin, "status": f.status}, "geometry": svc.mapping(g)} for f, g, _o, props, _label, _color in rows if g is not None]}

    def write(conn: Any) -> dict[str, Any]:
        svc._require_review_edit_lock(conn, lock_key=lock_key, token=body.edit_lock_token)
        if body.idempotency_key:
            row = conn.execute("SELECT sample_id FROM monitoring_review_samples WHERE idempotency_key = ?", [body.idempotency_key]).fetchone()
            if row:
                return {"sample_id": row[0], "duplicate": True}
        conn.execute(
            """INSERT INTO monitoring_review_samples (sample_id, idempotency_key, created_at, updated_at, user_id, username, source_kind, change_run_id, file_id,
                   location_id, location_name, before_date, after_date, model, threshold, before_mosaic_id, after_mosaic_id, decision,
                   n_model, n_kept, n_edited, n_deleted, n_added, model_area_sq_m, final_area_sq_m, iou_model_vs_final, note, ops_json,
                   client_json, original_geojson, final_geojson, kind, side)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [sample_id, body.idempotency_key, submitted_at, submitted_at, user_id, username, body.source_kind, body.change_run_id, body.file_id, body.location_id,
             body.location_name, body.before_date, body.after_date, body.model, body.threshold, body.before_mosaic_id, body.after_mosaic_id,
             body.decision, len(originals), counts["kept"], counts["edited"], counts["deleted"], counts["added"],
             svc._area_sq_m(original_union), svc._area_sq_m(final_union), iou, body.note.strip(), svc._jdump(body.ops), svc._jdump(body.client),
             svc._jdump(original_fc), svc._jdump(final_fc), body.kind, body.side])
        feature_rows = [
            [sample_id, f.feature_id, f.origin, f.status, label, color, svc._area_sq_m(g), svc._jdump(svc.mapping(g)) if g is not None else None,
             svc._jdump(svc.mapping(o)) if o is not None else None, svc._jdump(props)]
            for f, g, o, props, label, color in rows
        ]
        # A valid review can remove every shape. DuckDB rejects executemany([]),
        # while the sample itself still needs to be recorded as primary feedback.
        if feature_rows:
            conn.executemany(
                "INSERT INTO monitoring_review_sample_features (sample_id, feature_id, origin, status, label, color, area_sq_m, geometry_geojson, original_geometry_geojson, properties_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                feature_rows,
            )
        from fortress.api.routes import _audit
        _audit(conn, "review.sample_submit", "review_sample", sample_id,
               {"decision": body.decision, "change_run_id": body.change_run_id, "file_id": body.file_id, "location_id": body.location_id, **counts})
        return {"sample_id": sample_id, "duplicate": False}

    out = svc.with_ops_write(write)
    return {**out, "decision": body.decision, "counts": counts, "iou_model_vs_final": iou}


@router.get("/samples")
def my_samples(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)) -> dict[str, Any]:
    """The signed-in person's own corrections, newest first."""
    user_id = getattr(svc._scope.current_scope(), "user_id", None)
    if not user_id:
        return {"items": [], "total": 0}
    def read(conn: Any) -> dict[str, Any]:
        rows = conn.execute(svc._SUMMARY_SQL + " WHERE user_id = ? ORDER BY COALESCE(updated_at, created_at) DESC LIMIT ? OFFSET ?", [user_id, limit, offset]).fetchall()
        total = conn.execute("SELECT COUNT(*) FROM monitoring_review_samples WHERE user_id = ?", [user_id]).fetchone()[0]
        return {"items": [svc._summary(r) for r in rows if svc._scope.location_visible(r[7]) or r[7] is None], "total": int(total)}
    return svc.with_ops_read(read)


@router.get("/admin/samples")
def all_samples(limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0), username: Optional[str] = None, decision: Optional[str] = None) -> dict[str, Any]:
    """Every submitted correction (administrators): who drew what, and how far it moved from the model."""
    where, params = [], []
    if username:
        where.append("lower(username) = ?"); params.append(username.strip().lower())
    if decision in ("accepted", "corrected", "no_change"):
        where.append("decision = ?"); params.append(decision)
    cond = (" WHERE " + " AND ".join(where)) if where else ""
    def read(conn: Any) -> dict[str, Any]:
        rows = conn.execute(svc._SUMMARY_SQL + cond + " ORDER BY COALESCE(updated_at, created_at) DESC LIMIT ? OFFSET ?", params + [limit, offset]).fetchall()
        total = conn.execute("SELECT COUNT(*) FROM monitoring_review_samples" + cond, params).fetchone()[0]
        by = conn.execute("SELECT decision, COUNT(*) FROM monitoring_review_samples GROUP BY 1").fetchall()
        return {"items": [svc._summary(r) for r in rows], "total": int(total), "by_decision": {k: int(v) for k, v in by}}
    return svc.with_ops_read(read)


@router.get("/admin/flags")
def list_annotation_flags(status: Optional[str] = None, limit: int = Query(100, ge=1, le=500)) -> dict[str, Any]:
    """The shared in-app notification queue for annotation review flags."""
    allowed = {"flagged", "under_review", "resolved", "cleared"}
    if status and status not in allowed:
        raise HTTPException(status_code=400, detail="Unknown flag status")
    where, params = (" WHERE f.status = ?", [status]) if status else (" WHERE f.status IN ('flagged', 'under_review')", [])
    rows = svc.with_ops_read(lambda conn: conn.execute(
        """SELECT f.flag_id, f.sample_id, f.feature_id, f.reason, f.comment, f.status, f.flagged_by, f.flagged_at,
                  f.updated_by, f.updated_at, s.location_name, s.before_date, s.after_date, s.change_run_id, s.file_id
           FROM monitoring_review_flags f JOIN monitoring_review_samples s ON s.sample_id = f.sample_id""" + where +
        " ORDER BY CASE f.status WHEN 'flagged' THEN 0 WHEN 'under_review' THEN 1 ELSE 2 END, f.flagged_at DESC LIMIT ?",
        params + [limit],
    ).fetchall())
    keys = ("flag_id", "sample_id", "feature_id", "reason", "comment", "status", "flagged_by", "flagged_at", "updated_by", "updated_at", "location_name", "before_date", "after_date", "change_run_id", "file_id")
    items = []
    for row in rows:
        item = dict(zip(keys, row))
        for key in ("flagged_at", "updated_at"):
            item[key] = item[key].isoformat(timespec="seconds") if item[key] else None
        for key in ("before_date", "after_date"):
            item[key] = str(item[key]) if item[key] else None
        items.append(item)
    return {"items": items, "open_count": sum(item["status"] in ("flagged", "under_review") for item in items)}


@router.post("/admin/flags", status_code=201)
def flag_annotation(body: AnnotationFlagIn) -> dict[str, Any]:
    """Flag one saved annotation for administrator review without changing its geometry or label."""
    actor = svc._scope.current_actor("api") or "api"
    now = svc._now()
    flag_id = svc.new_id()
    def write(conn: Any) -> None:
        svc._require_review_edit_lock(conn, lock_key=svc._review_edit_lock_key(sample_id=body.sample_id), token=body.edit_lock_token)
        exists = conn.execute(
            "SELECT 1 FROM monitoring_review_sample_features WHERE sample_id = ? AND feature_id = ?",
            [body.sample_id, body.feature_id],
        ).fetchone()
        if not exists:
            raise HTTPException(status_code=404, detail="Annotation not found")
        conn.execute(
            """INSERT INTO monitoring_review_flags (flag_id, sample_id, feature_id, reason, comment, status, flagged_by, flagged_at, updated_by, updated_at)
               VALUES (?, ?, ?, ?, ?, 'flagged', ?, ?, ?, ?)
               ON CONFLICT (sample_id, feature_id) DO UPDATE SET flag_id = excluded.flag_id, reason = excluded.reason, comment = excluded.comment,
                 status = 'flagged', flagged_by = excluded.flagged_by, flagged_at = excluded.flagged_at,
                 updated_by = excluded.updated_by, updated_at = excluded.updated_at""",
            [flag_id, body.sample_id, body.feature_id, body.reason, body.comment.strip(), actor, now, actor, now],
        )
        from fortress.api.routes import _audit
        _audit(conn, "review.annotation_flagged", "review_annotation", f"{body.sample_id}:{body.feature_id}", {"reason": body.reason})
    svc.with_ops_write(write)
    return {"sample_id": body.sample_id, "feature_id": body.feature_id, "status": "flagged", "flagged_by": actor, "flagged_at": now.isoformat(timespec="seconds")}


@router.post("/admin/flags/{flag_id}/status")
def set_annotation_flag_status(flag_id: str, body: AnnotationFlagStatusIn) -> dict[str, Any]:
    actor = svc._scope.current_actor("api") or "api"
    now = svc._now()
    def write(conn: Any) -> dict[str, Any] | None:
        row = conn.execute("SELECT sample_id, feature_id FROM monitoring_review_flags WHERE flag_id = ?", [flag_id]).fetchone()
        if not row:
            return None
        svc._require_review_edit_lock(conn, lock_key=svc._review_edit_lock_key(sample_id=row[0]), token=body.edit_lock_token)
        conn.execute("UPDATE monitoring_review_flags SET status = ?, updated_by = ?, updated_at = ? WHERE flag_id = ?", [body.status, actor, now, flag_id])
        from fortress.api.routes import _audit
        _audit(conn, "review.annotation_flag_status", "review_annotation", f"{row[0]}:{row[1]}", {"status": body.status})
        return {"flag_id": flag_id, "sample_id": row[0], "feature_id": row[1], "status": body.status, "updated_by": actor, "updated_at": now.isoformat(timespec="seconds")}
    result = svc.with_ops_write(write)
    if not result:
        raise HTTPException(status_code=404, detail="Flag not found")
    return result


@router.post("/admin/samples/{sample_id}/status")
def set_sample_status(sample_id: str, body: StatusIn) -> dict[str, Any]:
    """Approve/reject a sample and atomically publish or retire its result snapshot."""
    actor = svc._scope.current_actor("api") or "api"
    reviewed_at = svc._now()
    sample = svc.with_ops_read(lambda conn: conn.execute(
        """SELECT sample_id, change_run_id, file_id, location_id, location_name, before_date, after_date,
                  decision, final_area_sq_m, final_geojson, review_status, reviewed_by, reviewed_at, created_at,
                  COALESCE(kind, 'change'), side
           FROM monitoring_review_samples WHERE sample_id = ?""", [sample_id]
    ).fetchone())
    if sample is None:
        raise HTTPException(status_code=404, detail="Sample not found")
    def write(conn: Any) -> bool:
        current = conn.execute(
            """SELECT sample_id, change_run_id, file_id, location_id, location_name,
                      before_date, after_date, decision, final_area_sq_m, final_geojson,
                      review_status, reviewed_by, reviewed_at, created_at,
                      COALESCE(kind, 'change'), side
                 FROM monitoring_review_samples WHERE sample_id = ?""",
            [sample_id],
        ).fetchone()
        if not current:
            return False
        lock_key = svc._review_edit_lock_key(sample_id=sample[0])
        svc._require_review_edit_lock(conn, lock_key=lock_key, token=body.edit_lock_token)
        if current[14] == "change":
            svc._save_correction_snapshot(conn, current[:10] + (current[13],), body.status, actor, reviewed_at)
        svc._save_approved_result_snapshot(conn, sample_id, body.status, actor, reviewed_at)
        conn.execute("UPDATE monitoring_review_samples SET review_status = ?, reviewed_by = ?, reviewed_at = ?, updated_at = ? WHERE sample_id = ?", [body.status, actor, reviewed_at, reviewed_at, sample_id])
        from fortress.api.routes import _audit
        _audit(conn, "review.sample_status", "review_sample", sample_id, {"status": body.status})
        return True
    if not svc.with_ops_write(write):
        raise HTTPException(status_code=404, detail="Sample not found")
    return {
        "sample_id": sample_id,
        "review_status": body.status,
        "correction_saved": sample[14] == "change",
        "approved_result_saved": body.status == "approved",
    }


@router.get("/admin/samples/export")
def export_samples(status: Optional[str] = None) -> Response:
    """All corrections as JSON Lines, one sample per line, with every polygon: ready for training or reinforcement learning."""
    cond, params = "", []
    if status in ("approved", "rejected", "submitted"):
        cond, params = " WHERE review_status = ?", [status]
    def read(conn: Any) -> list[str]:
        rows = conn.execute("SELECT sample_id, created_at, username, user_id, source_kind, change_run_id, file_id, location_id, location_name, before_date, after_date, model, threshold, "
                            "before_mosaic_id, after_mosaic_id, decision, n_model, n_kept, n_edited, n_deleted, n_added, model_area_sq_m, final_area_sq_m, iou_model_vs_final, "
                            "note, ops_json, client_json, review_status, reviewed_by, reviewed_at, COALESCE(kind, 'change'), side FROM monitoring_review_samples" + cond + " ORDER BY created_at", params).fetchall()
        out = []
        for r in rows:
            sid = r[0]
            feats = conn.execute("SELECT feature_id, origin, status, label, color, area_sq_m, geometry_geojson, original_geometry_geojson, properties_json FROM monitoring_review_sample_features WHERE sample_id = ? ORDER BY feature_id", [sid]).fetchall()
            rec = {"sample_id": sid, "created_at": r[1].isoformat(timespec="seconds"), "user": {"username": r[2], "user_id": r[3]}, "source": r[4],
                   "change_run_id": r[5], "file_id": r[6], "location": {"id": r[7], "name": r[8]}, "before_date": str(r[9]) if r[9] else None,
                   "after_date": str(r[10]) if r[10] else None, "model": r[11], "threshold": r[12], "before_mosaic_id": r[13], "after_mosaic_id": r[14],
                   "decision": r[15], "counts": {"model": r[16], "kept": r[17], "edited": r[18], "deleted": r[19], "added": r[20]},
                   "model_area_sq_m": r[21], "final_area_sq_m": r[22], "iou_model_vs_final": r[23], "note": r[24],
                   "ops": json.loads(r[25] or "[]"), "client": json.loads(r[26] or "{}"), "review_status": r[27], "reviewed_by": r[28], "reviewed_at": r[29], "kind": r[30], "side": r[31],
                   "features": [{"feature_id": f[0], "origin": f[1], "status": f[2], "label": f[3], "color": f[4], "area_sq_m": f[5], "geometry": json.loads(f[6]) if f[6] else None,
                                 "original_geometry": json.loads(f[7]) if f[7] else None, "properties": svc._public_review_properties(json.loads(f[8] or "{}"))} for f in feats]}
            out.append(json.dumps(rec, separators=(",", ":"), default=str))
        return out
    lines = svc.with_ops_read(read)
    return Response("\n".join(lines) + ("\n" if lines else ""), media_type="application/x-ndjson",
                    headers={"Content-Disposition": 'attachment; filename="review_samples.jsonl"'})


@router.get("/admin/samples/{sample_id}")
def sample_detail(sample_id: str) -> dict[str, Any]:
    """Return the saved correction details an administrator must inspect before accepting or rejecting it."""
    def read(conn: Any) -> dict[str, Any] | None:
        row = conn.execute(svc._SUMMARY_SQL + " WHERE sample_id = ?", [sample_id]).fetchone()
        if not row:
            return None
        extra = conn.execute(
            "SELECT original_geojson, final_geojson, ops_json, client_json FROM monitoring_review_samples WHERE sample_id = ?",
            [sample_id],
        ).fetchone()
        features = conn.execute(
            "SELECT feature_id, origin, status, label, color, area_sq_m, geometry_geojson, original_geometry_geojson, properties_json "
            "FROM monitoring_review_sample_features WHERE sample_id = ? ORDER BY feature_id",
            [sample_id],
        ).fetchall()
        parse = lambda value, fallback: json.loads(value) if value else fallback
        ops = parse(extra[2] if extra else None, [])
        admin_touches = svc._admin_touch_map(ops if isinstance(ops, list) else [])
        original_fc = parse(extra[0] if extra else None, {"type": "FeatureCollection", "features": []})
        original_labels = {
            str(feature.get("id")): ((feature.get("properties") or {}).get("original_label") or (feature.get("properties") or {}).get("label"))
            for feature in svc._geojson_features(original_fc)
            if feature.get("id") is not None
        }

        def feature_detail(item: Any) -> dict[str, Any]:
            properties = parse(item[8], {})
            if not isinstance(properties, dict):
                properties = {}
            changed = svc._admin_baseline_changed(properties, status=item[2], geometry_json=item[6], label=item[3])
            if changed is None:
                try:
                    changed = item[0] in admin_touches and svc._legacy_admin_delta(
                        origin=item[1], status=item[2], geometry_json=item[6], original_geometry_json=item[7],
                        label=item[3], original_label=original_labels.get(item[0], properties.get("original_label")),
                    )
                except (TypeError, ValueError):
                    changed = item[0] in admin_touches and item[2] != "kept"
            touch = admin_touches.get(item[0], {}) if changed else {}
            return {
                "feature_id": item[0], "origin": item[1], "status": item[2], "label": item[3], "color": item[4], "area_sq_m": item[5],
                "geometry": parse(item[6], None), "original_geometry": parse(item[7], None),
                "properties": svc._public_review_properties(properties), "admin_updated": changed,
                "admin_updated_by": touch.get("actor"), "admin_updated_at": touch.get("at"),
            }

        return {
            **svc._summary(row),
            "original_geojson": parse(extra[0] if extra else None, {"type": "FeatureCollection", "features": []}),
            "final_geojson": parse(extra[1] if extra else None, {"type": "FeatureCollection", "features": []}),
            "ops": ops,
            "client": parse(extra[3] if extra else None, {}),
            "features": [feature_detail(item) for item in features],
        }

    detail = svc.with_ops_read(read)
    if detail is None:
        raise HTTPException(status_code=404, detail="Sample not found")
    return detail


@router.put("/admin/samples/{sample_id}/annotations")
def update_sample_annotations(sample_id: str, body: AnnotationGeometryUpdateIn) -> dict[str, Any]:
    """Save admin geometry/label fixes and new shapes while retaining original outlines for audit."""
    if not body.features and not body.additions:
        raise HTTPException(status_code=400, detail="Make a geometry or label change, or add an annotation")
    changes = {item.feature_id: item for item in body.features}
    if len(changes) != len(body.features):
        raise HTTPException(status_code=400, detail="An annotation was included more than once")
    if any(item.geometry is None and item.label_id is None for item in body.features):
        raise HTTPException(status_code=400, detail="An annotation change needs geometry or a label")
    if len(body.features) + len(body.additions) > svc.MAX_FEATURES:
        raise HTTPException(status_code=400, detail="Too many annotations in one update")
    actor = svc._scope.current_actor("api") or "api"
    now = svc._now()

    def write(conn: Any) -> dict[str, Any] | None:
        sample = conn.execute(
            "SELECT sample_id, change_run_id, file_id, location_id, location_name, before_date, after_date, decision, "
            "final_area_sq_m, final_geojson, review_status, reviewed_by, reviewed_at, created_at, COALESCE(kind, 'change'), "
            "original_geojson, ops_json FROM monitoring_review_samples WHERE sample_id = ?", [sample_id]
        ).fetchone()
        if not sample:
            return None
        svc._require_review_edit_lock(conn, lock_key=svc._review_edit_lock_key(sample_id=sample_id), token=body.edit_lock_token)
        rows = conn.execute(
            "SELECT feature_id, origin, status, label, color, geometry_geojson, original_geometry_geojson, properties_json "
            "FROM monitoring_review_sample_features WHERE sample_id = ? ORDER BY feature_id", [sample_id]
        ).fetchall()
        by_id = {row[0]: row for row in rows}
        missing = [feature_id for feature_id in changes if feature_id not in by_id]
        if missing:
            raise HTTPException(status_code=404, detail="One or more selected annotations no longer exist")
        if any(by_id[feature_id][2] == "deleted" for feature_id in changes):
            raise HTTPException(status_code=400, detail="Restore deleted annotations before editing them")

        try:
            original_fc = json.loads(sample[15]) if sample[15] else {"type": "FeatureCollection", "features": []}
        except (TypeError, ValueError):
            original_fc = {"type": "FeatureCollection", "features": []}
        original_labels = {
            str(feature.get("id")): ((feature.get("properties") or {}).get("original_label") or (feature.get("properties") or {}).get("label"))
            for feature in svc._geojson_features(original_fc)
            if feature.get("id") is not None
        }

        changed_ids: list[str] = []
        vertex_total = 0
        for feature_id, change in changes.items():
            row = by_id[feature_id]
            existing_geometry = svc._clean_geometry(json.loads(row[5])) if row[5] else None
            geometry = svc._clean_geometry(change.geometry) if change.geometry is not None else existing_geometry
            if geometry is None:
                raise HTTPException(status_code=400, detail=f"Annotation {feature_id} is not a valid area")
            vertex_total += svc._vertex_count(geometry)
            if vertex_total > svc.MAX_VERTICES:
                raise HTTPException(status_code=400, detail="That is too much detail to store; simplify the drawing")
            original = svc._clean_geometry(json.loads(row[6])) if row[6] else None
            label = row[3]
            color = row[4]
            properties = json.loads(row[7]) if row[7] else {}
            properties = svc._capture_admin_baseline(properties, status=row[2], geometry_json=row[5], label=row[3])
            label_changed = False
            if change.label_id is not None:
                stripped = change.label_id.strip()
                if not stripped:
                    label = None
                    color = svc.GIAS_FEEDBACK_LABELS["Infrastructure"]["color"]
                    properties.update({"label_id": None, "label": None, "color": color})
                    label_changed = row[3] is not None
                else:
                    resolved_label = svc._GIAS_LABEL_BY_ID.get(stripped.lower())
                    if resolved_label is None:
                        raise HTTPException(status_code=400, detail="Choose a valid GIAS label")
                    label = resolved_label
                    color = svc.GIAS_FEEDBACK_LABELS[label]["color"]
                    properties.update({"label_id": svc.GIAS_FEEDBACK_LABELS[label]["id"], "label": label, "color": color})
                    label_changed = row[3] != label
            model_geometry_changed = original is None or not geometry.equals(original)
            original_label = original_labels.get(feature_id, properties.get("original_label"))
            label_changed_from_model = (label != original_label) if isinstance(original_label, str) else label_changed
            status = "added" if row[1] == "user" else ("edited" if model_geometry_changed or label_changed_from_model else "kept")
            conn.execute(
                "UPDATE monitoring_review_sample_features SET status = ?, label = ?, color = ?, geometry_geojson = ?, area_sq_m = ?, properties_json = ? WHERE sample_id = ? AND feature_id = ?",
                [status, label, color, svc._jdump(svc.mapping(geometry)), svc._area_sq_m(geometry), svc._jdump(properties), sample_id, feature_id],
            )
            changed_ids.append(feature_id)

        created_ids: list[str] = []
        for addition in body.additions:
            geometry = svc._clean_geometry(addition.geometry)
            if geometry is None:
                raise HTTPException(status_code=400, detail="A new annotation is not a valid area")
            vertex_total += svc._vertex_count(geometry)
            if vertex_total > svc.MAX_VERTICES:
                raise HTTPException(status_code=400, detail="That is too much detail to store; simplify the drawing")
            raw_id = addition.label_id.strip().lower() if addition.label_id else None
            label = svc._GIAS_LABEL_BY_ID.get(raw_id) if raw_id else None
            infra_color = svc.GIAS_FEEDBACK_LABELS["Infrastructure"]["color"]
            color = svc.GIAS_FEEDBACK_LABELS[label]["color"] if label else infra_color
            feature_id = f"admin_{svc.new_id()}"
            properties = {"origin": "user", "status": "added", "label_id": svc.GIAS_FEEDBACK_LABELS[label]["id"] if label else None, "label": label, "color": color,
                          svc._ADMIN_BASELINE_KEY: {"exists": False, "geometry": None, "label": None}}
            conn.execute(
                "INSERT INTO monitoring_review_sample_features (sample_id, feature_id, origin, status, label, color, area_sq_m, geometry_geojson, original_geometry_geojson, properties_json) VALUES (?, ?, 'user', 'added', ?, ?, ?, ?, NULL, ?)",
                [sample_id, feature_id, label, color, svc._area_sq_m(geometry), svc._jdump(svc.mapping(geometry)), svc._jdump(properties)],
            )
            created_ids.append(feature_id)

        updated_rows = conn.execute(
            "SELECT feature_id, origin, status, label, color, geometry_geojson, original_geometry_geojson, properties_json "
            "FROM monitoring_review_sample_features WHERE sample_id = ? ORDER BY feature_id", [sample_id]
        ).fetchall()
        final_features: list[dict[str, Any]] = []
        final_geometries = []
        counts = {"kept": 0, "edited": 0, "deleted": 0, "added": 0}
        for feature_id, origin, status, label, color, geometry_json, _original_json, properties_json in updated_rows:
            counts[status] = counts.get(status, 0) + 1
            if status == "deleted" or not geometry_json:
                continue
            geometry = svc._clean_geometry(json.loads(geometry_json))
            if geometry is None:
                continue
            final_geometries.append(geometry)
            properties = json.loads(properties_json) if properties_json else {}
            properties = {**properties, "origin": origin, "status": status}
            if label:
                properties["label"] = label
            if color:
                properties["color"] = color
            final_features.append({"type": "Feature", "id": feature_id, "properties": svc._public_review_properties(properties), "geometry": svc.mapping(geometry)})
        original_fc = json.loads(sample[15]) if sample[15] else {"type": "FeatureCollection", "features": []}
        originals = [svc._clean_geometry(feature["geometry"]) for feature in svc._geojson_features(original_fc) if feature.get("geometry")]
        original_geometries = [geometry for geometry in originals if geometry is not None]
        original_union = svc.unary_union([geometry for geometry in original_geometries if not geometry.is_empty]) if original_geometries else None
        final_union = svc.unary_union([geometry for geometry in final_geometries if not geometry.is_empty]) if final_geometries else None
        previous_ops = json.loads(sample[16]) if sample[16] else []
        if not isinstance(previous_ops, list):
            previous_ops = []
        previous_ops.append({"op": "admin_rework_annotations", "feature_ids": changed_ids, "created_feature_ids": created_ids, "actor": actor, "at": now.isoformat(timespec="seconds") + "Z"})
        decision = "no_change" if not final_features else "corrected"
        final_fc = {"type": "FeatureCollection", "features": final_features}
        conn.execute(
            "UPDATE monitoring_review_samples SET decision = ?, n_kept = ?, n_edited = ?, n_deleted = ?, n_added = ?, "
            "final_area_sq_m = ?, iou_model_vs_final = ?, final_geojson = ?, ops_json = ?, review_status = 'submitted', updated_at = ?, "
            "reviewed_by = NULL, reviewed_at = NULL WHERE sample_id = ?",
            [decision, counts["kept"], counts["edited"], counts["deleted"], counts["added"], svc._area_sq_m(final_union),
             svc._iou(original_union, final_union), svc._jdump(final_fc), svc._jdump(previous_ops), now, sample_id],
        )
        if sample[14] == "change":
            snapshot = (sample_id, sample[1], sample[2], sample[3], sample[4], sample[5], sample[6], decision,
                        svc._area_sq_m(final_union), svc._jdump(final_fc), sample[13])
            svc._save_correction_snapshot(conn, snapshot, "submitted", actor, now)
        svc._save_approved_result_snapshot(conn, sample_id, "submitted", actor, now)
        from fortress.api.routes import _audit
        all_ids = changed_ids + created_ids
        _audit(conn, "review.annotations_reworked", "review_sample", sample_id, {"feature_ids": changed_ids, "created_feature_ids": created_ids})
        return {"sample_id": sample_id, "updated_count": len(changed_ids), "created_count": len(created_ids), "feature_ids": all_ids, "review_status": "submitted"}

    result = svc.with_ops_write(write)
    if result is None:
        raise HTTPException(status_code=404, detail="Sample not found")
    return result


@router.post("/admin/samples/{sample_id}/annotations/delete")
def delete_sample_annotations(sample_id: str, body: DeleteAnnotationsIn) -> dict[str, Any]:
    """Soft-delete selected feedback annotations, preserving their originals and audit history."""
    feature_ids = list(dict.fromkeys(value.strip() for value in body.feature_ids if value.strip()))
    if not feature_ids:
        raise HTTPException(status_code=400, detail="Select at least one annotation")
    actor = svc._scope.current_actor("api") or "api"
    now = svc._now()

    def write(conn: Any) -> dict[str, Any] | None:
        sample = conn.execute(
            "SELECT original_geojson, ops_json, change_run_id, file_id, location_id, before_date, after_date "
            "FROM monitoring_review_samples WHERE sample_id = ?", [sample_id]
        ).fetchone()
        if not sample:
            return None
        lock_key = svc._review_edit_lock_key(sample_id=sample_id)
        svc._require_review_edit_lock(conn, lock_key=lock_key, token=body.edit_lock_token)
        rows = conn.execute(
            "SELECT feature_id, origin, status, label, color, geometry_geojson, original_geometry_geojson, properties_json "
            "FROM monitoring_review_sample_features WHERE sample_id = ? ORDER BY feature_id", [sample_id]
        ).fetchall()
        by_id = {row[0]: row for row in rows}
        missing = [feature_id for feature_id in feature_ids if feature_id not in by_id]
        if missing:
            raise HTTPException(status_code=404, detail="One or more selected annotations no longer exist")
        changed = [feature_id for feature_id in feature_ids if by_id[feature_id][2] != "deleted"]
        if not changed:
            return {"sample_id": sample_id, "deleted_count": 0, "feature_ids": []}
        for feature_id in changed:
            row = by_id[feature_id]
            properties = json.loads(row[7]) if row[7] else {}
            properties = svc._capture_admin_baseline(properties, status=row[2], geometry_json=row[5], label=row[3])
            properties["_deleted_status"] = row[2]
            conn.execute(
                "UPDATE monitoring_review_sample_features SET status = 'deleted', properties_json = ? "
                "WHERE sample_id = ? AND feature_id = ?", [svc._jdump(properties), sample_id, feature_id]
            )
        updated_rows = conn.execute(
            "SELECT feature_id, origin, status, label, color, geometry_geojson, original_geometry_geojson, properties_json "
            "FROM monitoring_review_sample_features WHERE sample_id = ? ORDER BY feature_id", [sample_id]
        ).fetchall()
        final_features: list[dict[str, Any]] = []
        final_geometries = []
        counts = {"kept": 0, "edited": 0, "deleted": 0, "added": 0}
        for feature_id, origin, status, label, color, geometry_json, _original_json, properties_json in updated_rows:
            counts[status] = counts.get(status, 0) + 1
            geometry = json.loads(geometry_json) if geometry_json else None
            properties = json.loads(properties_json) if properties_json else {}
            if status == "deleted" or geometry is None:
                continue
            final_geometries.append(svc.make_valid(svc.shape(geometry)))
            properties = {**properties, "origin": origin, "status": status}
            if label:
                properties["label"] = label
            if color:
                properties["color"] = color
            final_features.append({"type": "Feature", "id": feature_id, "properties": svc._public_review_properties(properties), "geometry": geometry})
        original_fc = json.loads(sample[0]) if sample[0] else {"type": "FeatureCollection", "features": []}
        original_geometries = [svc.make_valid(svc.shape(feature["geometry"])) for feature in svc._geojson_features(original_fc)]
        original_union = svc.unary_union([geometry for geometry in original_geometries if not geometry.is_empty]) if original_geometries else None
        final_union = svc.unary_union([geometry for geometry in final_geometries if not geometry.is_empty]) if final_geometries else None
        previous_ops = json.loads(sample[1]) if sample[1] else []
        if not isinstance(previous_ops, list):
            previous_ops = []
        previous_ops.append({"op": "admin_delete_annotations", "feature_ids": changed, "actor": actor, "at": now.isoformat(timespec="seconds") + "Z"})
        decision = "no_change" if not final_features else "corrected"
        conn.execute(
            "UPDATE monitoring_review_samples SET decision = ?, n_kept = ?, n_edited = ?, n_deleted = ?, n_added = ?, "
            "final_area_sq_m = ?, iou_model_vs_final = ?, final_geojson = ?, ops_json = ?, review_status = 'submitted', updated_at = ?, "
            "reviewed_by = NULL, reviewed_at = NULL WHERE sample_id = ?",
            [decision, counts["kept"], counts["edited"], counts["deleted"], counts["added"], svc._area_sq_m(final_union),
             svc._iou(original_union, final_union), svc._jdump({"type": "FeatureCollection", "features": final_features}), svc._jdump(previous_ops), now, sample_id],
        )
        refreshed_sample = conn.execute(
            "SELECT sample_id, change_run_id, file_id, location_id, location_name, before_date, after_date, decision, "
            "final_area_sq_m, final_geojson, review_status, reviewed_by, reviewed_at, created_at, COALESCE(kind, 'change') "
            "FROM monitoring_review_samples WHERE sample_id = ?", [sample_id]
        ).fetchone()
        if refreshed_sample and refreshed_sample[14] == "change":
            svc._save_correction_snapshot(conn, refreshed_sample[:10] + (refreshed_sample[13],), "submitted", actor, now)
        svc._save_approved_result_snapshot(conn, sample_id, "submitted", actor, now)
        from fortress.api.routes import _audit
        _audit(conn, "review.annotations_deleted", "review_sample", sample_id, {"feature_ids": changed})
        return {"sample_id": sample_id, "deleted_count": len(changed), "feature_ids": changed, "review_status": "submitted"}

    result = svc.with_ops_write(write)
    if result is None:
        raise HTTPException(status_code=404, detail="Sample not found")
    return result


@router.post("/admin/samples/{sample_id}/annotations/restore")
def restore_sample_annotations(sample_id: str, body: RestoreAnnotationsIn) -> dict[str, Any]:
    """Restore soft-deleted annotation geometry and return its correction to admin review."""
    feature_ids = list(dict.fromkeys(value.strip() for value in body.feature_ids if value.strip()))
    if not feature_ids:
        raise HTTPException(status_code=400, detail="Select at least one removed annotation")
    actor = svc._scope.current_actor("api") or "api"
    now = svc._now()

    def write(conn: Any) -> dict[str, Any] | None:
        sample = conn.execute(
            "SELECT original_geojson, ops_json FROM monitoring_review_samples WHERE sample_id = ?", [sample_id]
        ).fetchone()
        if not sample:
            return None
        svc._require_review_edit_lock(conn, lock_key=svc._review_edit_lock_key(sample_id=sample_id), token=body.edit_lock_token)
        rows = conn.execute(
            "SELECT feature_id, origin, status, label, color, area_sq_m, geometry_geojson, original_geometry_geojson, properties_json "
            "FROM monitoring_review_sample_features WHERE sample_id = ? ORDER BY feature_id", [sample_id]
        ).fetchall()
        by_id = {row[0]: row for row in rows}
        if any(feature_id not in by_id for feature_id in feature_ids):
            raise HTTPException(status_code=404, detail="One or more removed annotations no longer exist")
        if any(by_id[feature_id][2] != "deleted" for feature_id in feature_ids):
            raise HTTPException(status_code=409, detail="Only removed annotations can be restored")

        restored: list[str] = []
        for feature_id in feature_ids:
            row = by_id[feature_id]
            properties = json.loads(row[8]) if row[8] else {}
            properties = svc._capture_admin_baseline(properties, status=row[2], geometry_json=row[6], label=row[3])
            geometry_json = row[6] or row[7]
            geometry = svc._clean_geometry(json.loads(geometry_json)) if geometry_json else None
            if geometry is None:
                raise HTTPException(status_code=409, detail="This older removal has no saved geometry to restore")
            previous_status = properties.pop("_deleted_status", None)
            if previous_status not in {"kept", "edited", "added"}:
                previous_status = "added" if row[1] == "user" else "kept"
            conn.execute(
                "UPDATE monitoring_review_sample_features SET status = ?, geometry_geojson = ?, area_sq_m = ?, properties_json = ? "
                "WHERE sample_id = ? AND feature_id = ?",
                [previous_status, svc._jdump(svc.mapping(geometry)), svc._area_sq_m(geometry), svc._jdump(properties), sample_id, feature_id],
            )
            restored.append(feature_id)

        updated_rows = conn.execute(
            "SELECT feature_id, origin, status, label, color, geometry_geojson, properties_json "
            "FROM monitoring_review_sample_features WHERE sample_id = ? ORDER BY feature_id", [sample_id]
        ).fetchall()
        final_features: list[dict[str, Any]] = []
        final_geometries = []
        counts = {"kept": 0, "edited": 0, "deleted": 0, "added": 0}
        for feature_id, origin, status, label, color, geometry_json, properties_json in updated_rows:
            counts[status] = counts.get(status, 0) + 1
            if status == "deleted" or not geometry_json:
                continue
            geometry = svc._clean_geometry(json.loads(geometry_json))
            if geometry is None:
                continue
            final_geometries.append(geometry)
            properties = json.loads(properties_json) if properties_json else {}
            properties = {**properties, "origin": origin, "status": status}
            if label:
                properties["label"] = label
            if color:
                properties["color"] = color
            final_features.append({"type": "Feature", "id": feature_id, "properties": svc._public_review_properties(properties), "geometry": svc.mapping(geometry)})

        original_fc = json.loads(sample[0]) if sample[0] else {"type": "FeatureCollection", "features": []}
        original_geometries = [svc._clean_geometry(feature["geometry"]) for feature in svc._geojson_features(original_fc) if feature.get("geometry")]
        original_geometries = [geometry for geometry in original_geometries if geometry is not None and not geometry.is_empty]
        original_union = svc.unary_union(original_geometries) if original_geometries else None
        final_union = svc.unary_union([geometry for geometry in final_geometries if not geometry.is_empty]) if final_geometries else None
        previous_ops = json.loads(sample[1]) if sample[1] else []
        if not isinstance(previous_ops, list):
            previous_ops = []
        previous_ops.append({"op": "admin_restore_annotations", "feature_ids": restored, "actor": actor, "at": now.isoformat(timespec="seconds") + "Z"})
        decision = "no_change" if not final_features else "corrected"
        final_fc = {"type": "FeatureCollection", "features": final_features}
        conn.execute(
            "UPDATE monitoring_review_samples SET decision = ?, n_kept = ?, n_edited = ?, n_deleted = ?, n_added = ?, "
            "final_area_sq_m = ?, iou_model_vs_final = ?, final_geojson = ?, ops_json = ?, review_status = 'submitted', updated_at = ?, "
            "reviewed_by = NULL, reviewed_at = NULL WHERE sample_id = ?",
            [decision, counts["kept"], counts["edited"], counts["deleted"], counts["added"], svc._area_sq_m(final_union),
             svc._iou(original_union, final_union), svc._jdump(final_fc), svc._jdump(previous_ops), now, sample_id],
        )
        snapshot = conn.execute(
            "SELECT sample_id, change_run_id, file_id, location_id, location_name, before_date, after_date, decision, "
            "final_area_sq_m, final_geojson, created_at, COALESCE(kind, 'change') FROM monitoring_review_samples WHERE sample_id = ?",
            [sample_id],
        ).fetchone()
        if snapshot and snapshot[11] == "change":
            svc._save_correction_snapshot(conn, snapshot[:11], "submitted", actor, now)
        svc._save_approved_result_snapshot(conn, sample_id, "submitted", actor, now)
        from fortress.api.routes import _audit
        _audit(conn, "review.annotations_restored", "review_sample", sample_id, {"feature_ids": restored})
        return {"sample_id": sample_id, "restored_count": len(restored), "feature_ids": restored, "review_status": "submitted"}

    result = svc.with_ops_write(write)
    if result is None:
        raise HTTPException(status_code=404, detail="Sample not found")
    return result
