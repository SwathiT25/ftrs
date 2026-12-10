"""The review viewer: what the manifest says for found / none / not-stored parts, and the corrected samples that are kept for training."""
from __future__ import annotations

import json
from datetime import date, datetime

import pytest
from fastapi import HTTPException

from fortress.api import routes as api
from fortress.modules.medium_resolution.daily_scan.application import pipeline
from fortress.modules.medium_resolution.change_detection.review import workflow as review
from fortress.modules.medium_resolution.api import review_routes as review_api
from geoint.modules.medium_resolution.store import schema
from geoint.sdk import scope


@pytest.fixture()
def ops(tmp_path, monkeypatch):
    db = tmp_path / "ops.duckdb"
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(db))
    monkeypatch.setenv("GEOINT_MASTER_DB_PATH", str(db))               # one file, as in production
    schema._SCHEMA_READY.clear()
    schema.ensure_schema(db)
    return db


def square(x, y, size=0.001):
    return {"type": "Polygon", "coordinates": [[[x, y], [x + size, y], [x + size, y + size], [x, y + size], [x, y]]]}


def fc(*geoms):
    return json.dumps({"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {}, "geometry": g} for g in geoms]})


def _run(run_id, *, change=(), cloud_before=None, cloud_pct=(None, None), loc=7, status="completed"):
    """A scan result: its polygons in the Fortress tables, the cloud part in the core table."""
    def write(c):
        pipeline._upsert_location_and_aoi(c, loc, f"Place {loc}", 30.0, 78.0, 3000.0, source="core")
        aoi = c.execute("SELECT aoi_id FROM monitoring_location_aois WHERE location_id = ?", [loc]).fetchone()[0]
        c.execute("INSERT INTO monitoring_change_runs (change_run_id, location_id, aoi_id, after_imagery_run_id, before_date, after_date, status, model, threshold, "
                  "changed_area_sq_m, changed_area_percent, changed_feature_count, cloud_before_percent, cloud_after_percent) VALUES (?, ?, ?, 'ai', ?, ?, ?, 'mccanet', 0.5, 10, 0.1, ?, ?, ?)",
                  [run_id, loc, aoi, date(2026, 9, 25), date(2026, 9, 27), status, len(change), cloud_pct[0], cloud_pct[1]])
        from shapely.geometry import shape
        for i, g in enumerate(change):
            c.execute("INSERT INTO monitoring_change_features (feature_id, change_run_id, feature_index, feature_class, area_sq_m, geometry_wkt) VALUES (?, ?, ?, 'change', 1.0, ?)",
                      [f"{run_id}-{i}", run_id, i, shape(g).wkt])
        c.execute("INSERT INTO locations (location_id, location_name) SELECT ?, ? WHERE NOT EXISTS (SELECT 1 FROM locations WHERE location_id = ?)", [loc, f"Place {loc}", loc])
        c.execute("INSERT INTO change_runs (change_id, location_id, status, cloud_scenario, cloud_quality, cloud_before_percent, cloud_after_percent, cloud_before_geojson) VALUES (?, ?, 'completed', 'one_cloudy', 'partial', ?, ?, ?)",
                  [run_id, loc, cloud_pct[0], cloud_pct[1], cloud_before])
    schema.with_ops_write(write)


def test_a_result_with_change_and_cloud_is_found_from_the_database(ops):
    _run("r1", change=[square(78, 30), square(78.01, 30)], cloud_before=fc(square(78.02, 30)), cloud_pct=(5.0, 0.0))
    m = review_api.review_run("r1")
    assert m["change"]["state"] == "found" and m["change"]["count"] == 2 and m["change"]["source"] == "database"
    assert m["cloud"]["state"] == "found" and len(m["cloud"]["before"]["features"]) == 1
    assert m["dates"] == {"before": "2026-09-25", "after": "2026-09-27"} and m["model"]["name"] == "mccanet" and m["location"]["name"] == "Place 7"


def test_existing_database_schema_upgrade_is_additive_and_idempotent(ops):
    _run("schema-upgrade", change=[square(78, 30)])
    approved = review_api.submit_sample(_sample(change_run_id="schema-upgrade", features=[
        _feat("schema-upgrade-0", "model", "kept", square(78, 30), square(78, 30)),
    ]))
    _set_sample_status(approved["sample_id"], "approved")
    # Model a database that already has approved reviews but predates the new
    # materialized tables. Only those additive result tables are recreated.
    schema.with_ops_write(lambda conn: (
        conn.execute("DROP TABLE monitoring_approved_result_features"),
        conn.execute("DROP TABLE monitoring_approved_results"),
    ))
    schema._SCHEMA_READY.discard(ops)
    schema.ensure_schema(ops)
    tables = schema.with_ops_read(lambda conn: {
        row[0] for row in conn.execute(
            "SELECT table_name FROM information_schema.tables"
        ).fetchall()
    })
    assert "monitoring_approved_results" in tables
    assert "monitoring_approved_result_features" in tables
    assert schema.with_ops_read(lambda conn: conn.execute(
        "SELECT COUNT(*) FROM monitoring_change_features WHERE change_run_id = 'schema-upgrade'"
    ).fetchone()[0]) == 1
    backfilled = schema.with_ops_read(lambda conn: conn.execute(
        "SELECT kind, status, feature_count FROM monitoring_approved_results WHERE sample_id = ?",
        [approved["sample_id"]],
    ).fetchone())
    assert backfilled == ("change", "approved", 1)
    schema._SCHEMA_READY.discard(ops)
    schema.ensure_schema(ops)
    assert schema.with_ops_read(lambda conn: conn.execute(
        "SELECT COUNT(*) FROM monitoring_approved_results WHERE sample_id = ?",
        [approved["sample_id"]],
    ).fetchone()[0]) == 1


def test_no_change_and_no_cloud_are_answers_not_blanks(ops):
    _run("r2", change=[], cloud_pct=(0.0, 0.0))
    m = review_api.review_run("r2")
    assert m["change"]["state"] == "none" and m["cloud"]["state"] == "none"


def test_cloud_without_stored_outlines_is_said_plainly(ops):
    _run("r3", change=[square(78, 30)], cloud_before=None, cloud_pct=(12.0, 3.0))
    m = review_api.review_run("r3")
    assert m["cloud"]["state"] == "not_stored" and m["cloud"]["before_percent"] == 12.0
    assert m["change"]["state"] == "found"


def test_an_unfinished_run_with_no_polygons_is_unavailable_not_none(ops):
    _run("r4", change=[], status="running", cloud_pct=(0.0, 0.0))
    assert review_api.review_run("r4")["change"]["state"] == "unavailable"
    with pytest.raises(HTTPException) as e:
        review_api.review_run("missing")
    assert e.value.status_code == 404


def _sample(**kw):
    base = dict(source_kind="alert", change_run_id="r1", location_id=7, location_name="Place 7", before_date=date(2026, 9, 25), after_date=date(2026, 9, 27),
                model="mccanet", threshold=0.5, decision="corrected", features=[], ops=[{"op": "delete", "id": "a"}], note="trees, not construction")
    base.update(kw)
    lock_token = "U" * 32
    identity = {key: base[key] for key in ("change_run_id", "file_id", "location_id", "before_date", "after_date") if base.get(key) is not None}
    review_api.acquire_review_edit_lock(review.ReviewEditLockIn(**identity, lock_token=lock_token))
    base["edit_lock_token"] = lock_token
    return review.SampleIn(**base)


def _feat(fid, origin, status, geom, original=None, *, label="Others", color="#1d4ed8"):
    return review.SampleFeature(feature_id=fid, origin=origin, status=status, geometry=geom, original_geometry=original, label=label, color=color)


def _set_sample_status(sample_id, status):
    token = "V" * 32
    lock = review.ReviewEditLockIn(sample_id=sample_id, lock_token=token)
    review_api.acquire_admin_review_edit_lock(lock)
    try:
        return review_api.set_sample_status(sample_id, review.StatusIn(status=status, edit_lock_token=token))
    finally:
        review_api.release_admin_review_edit_lock(lock)


def test_a_correction_is_stored_with_who_what_and_how_far_it_moved(ops):
    _run("r1", change=[square(78, 30)])
    tok = scope.set_scope(scope.Scope(actor="user:kavin_r", user_id="u-1"))
    try:
        a, b = square(78, 30), square(78.01, 30)
        out = review_api.submit_sample(_sample(idempotency_key="k1", features=[
            _feat("a", "model", "kept", a, a),
            _feat("b", "model", "deleted", None, b),
            _feat("n", "user", "added", square(78.02, 30)),
        ]))
        assert out["counts"] == {"kept": 1, "edited": 0, "deleted": 1, "added": 1} and 0 < out["iou_model_vs_final"] < 1
        again = review_api.submit_sample(_sample(idempotency_key="k1", features=[_feat("a", "model", "kept", a, a)]))
        assert again["duplicate"] is True and again["sample_id"] == out["sample_id"]
        mine = review_api.my_samples(limit=50, offset=0)
        assert mine["total"] == 1 and mine["items"][0]["username"] == "kavin_r" and mine["items"][0]["n_deleted"] == 1
        allrows = review_api.all_samples(limit=50, offset=0, username="KAVIN_R", decision=None)
        assert allrows["total"] == 1 and allrows["by_decision"] == {"corrected": 1}
        exported = review_api.export_samples().body.decode().strip().splitlines()
        rec = json.loads(exported[0])
        assert rec["user"]["username"] == "kavin_r" and len(rec["features"]) == 3 and rec["ops"][0]["op"] == "delete"
        assert {f["status"] for f in rec["features"]} == {"kept", "deleted", "added"}
        assert {f["label"] for f in rec["features"]} == {"Others"}
        assert _set_sample_status(out["sample_id"], "approved")["review_status"] == "approved"
    finally:
        scope.reset_scope(tok)


@pytest.mark.parametrize("kw,fragment", [
    (dict(decision="accepted", features=[_feat("a", "model", "deleted", None, square(78, 30))]), "Accepted"),
    (dict(decision="no_change", features=[_feat("n", "user", "added", square(78, 30))]), "No change"),
    (dict(features=[_feat("a", "model", "kept", {"type": "Point", "coordinates": [78, 30]}, square(78, 30))]), "not a valid area"),
    (dict(features=[_feat("a", "model", "kept", square(78, 30), None)]), "what the model drew"),
    (dict(features=[_feat("a", "user", "kept", square(78, 30)), _feat("a", "user", "added", square(78, 31))]), "twice"),
    (dict(features=[_feat("a", "user", "added", {"type": "Polygon", "coordinates": [[[500, 30], [501, 30], [501, 31], [500, 30]]]})]), "not a valid area"),
])
def test_a_bad_correction_is_refused_with_a_reason(ops, kw, fragment):
    with pytest.raises(HTTPException) as e:
        review_api.submit_sample(_sample(**kw))
    assert e.value.status_code == 400 and fragment in e.value.detail


def test_a_place_the_person_was_not_given_cannot_be_corrected(ops):
    tok = scope.set_scope(scope.Scope(actor="user:x", user_id="u-2", locations=frozenset({1, 2})))
    try:
        with pytest.raises(HTTPException) as e:
            review_api.submit_sample(_sample(location_id=7))
        assert e.value.status_code == 404
    finally:
        scope.reset_scope(tok)


def test_a_no_change_decision_is_a_valid_golden_sample(ops):
    out = review_api.submit_sample(_sample(decision="no_change", features=[_feat("a", "model", "deleted", None, square(78, 30))]))
    assert out["counts"]["deleted"] == 1 and out["iou_model_vs_final"] == 0.0


def test_feedback_uses_the_four_gias_labels_and_keeps_the_label_with_the_sample(ops):
    out = review_api.submit_sample(_sample(idempotency_key="label-1", features=[
        _feat("a", "user", "added", square(78, 30), label="Road", color="#ca8a04"),
    ]))
    assert out["duplicate"] is False
    row = schema.with_ops_read(lambda c: c.execute(
        "SELECT label, color, properties_json FROM monitoring_review_sample_features WHERE sample_id = ?", [out["sample_id"]]
    ).fetchone())
    assert row[0] == "Road" and row[1] == "#ca8a04" and json.loads(row[2])["label"] == "Road"


def test_feedback_rejects_a_label_outside_gias_classes(ops):
    with pytest.raises(HTTPException) as e:
        review_api.submit_sample(_sample(features=[_feat("a", "user", "added", square(78, 30), label="Buildings")]))
    assert e.value.status_code == 400 and "Road" in e.value.detail and "Others" in e.value.detail


def test_unlabeled_saved_shapes_stay_unlabeled_and_get_the_infrastructure_color(ops):
    out = review_api.submit_sample(_sample(features=[_feat("missing", "model", "kept", square(78, 30), square(78, 30), label=None, color=None)]))
    row = schema.with_ops_read(lambda c: c.execute(
        "SELECT label, color, properties_json FROM monitoring_review_sample_features WHERE sample_id = ?", [out["sample_id"]]
    ).fetchone())
    # An unlabeled shape is NOT turned into "Others": no label is stored and it gets the Infrastructure red.
    assert row[0] is None and row[1] == "#b91c1c" and "label" not in json.loads(row[2])


def test_an_unlabeled_deleted_shape_is_stored_without_guessing_others(ops):
    out = review_api.submit_sample(_sample(decision="no_change", features=[
        _feat("removed", "model", "deleted", None, square(78, 30), label=None, color=None),
    ]))
    row = schema.with_ops_read(lambda c: c.execute(
        "SELECT label, color, properties_json FROM monitoring_review_sample_features WHERE sample_id = ?", [out["sample_id"]]
    ).fetchone())
    assert row == (None, None, "{}")


def test_admin_restore_is_audited_and_restored_shapes_can_be_reworked(ops):
    kept, removed = square(78, 30), square(78.01, 30)
    actor = scope.set_scope(scope.Scope(actor="user:validation-admin", user_id="validation-admin"))
    saved = review_api.submit_sample(_sample(idempotency_key="restore-roundtrip", features=[
        _feat("keep", "model", "kept", kept, kept, label="Road", color="#ca8a04"),
        _feat("restore-me", "model", "deleted", None, removed, label="Others", color="#1d4ed8"),
    ]))
    lock = review.ReviewEditLockIn(sample_id=saved["sample_id"], lock_token="R" * 32)
    try:
        assert review_api.acquire_admin_review_edit_lock(lock).status_code == 200
        restored = review_api.restore_sample_annotations(saved["sample_id"], review.RestoreAnnotationsIn(
            feature_ids=["restore-me"], edit_lock_token=lock.lock_token,
        ))
        assert restored["restored_count"] == 1 and restored["review_status"] == "submitted"

        detail = review_api.sample_detail(saved["sample_id"])
        item = next(feature for feature in detail["features"] if feature["feature_id"] == "restore-me")
        assert item["status"] == "kept" and item["geometry"] == removed
        assert {feature["id"] for feature in detail["final_geojson"]["features"]} == {"keep", "restore-me"}

        reworked = review_api.update_sample_annotations(saved["sample_id"], review.AnnotationGeometryUpdateIn(
            features=[review.AnnotationGeometryChange(feature_id="restore-me", label_id="infrastructure")],
            edit_lock_token=lock.lock_token,
        ))
        assert reworked["updated_count"] == 1
        detail = review_api.sample_detail(saved["sample_id"])
        item = next(feature for feature in detail["features"] if feature["feature_id"] == "restore-me")
        assert item["status"] == "edited" and item["label"] == "Infrastructure" and item["color"] == "#b91c1c"

        deleted = review_api.delete_sample_annotations(saved["sample_id"], review.DeleteAnnotationsIn(
            feature_ids=["restore-me"], edit_lock_token=lock.lock_token,
        ))
        assert deleted["deleted_count"] == 1
        assert next(feature for feature in review_api.sample_detail(saved["sample_id"])["features"] if feature["feature_id"] == "restore-me")["status"] == "deleted"
        review_api.restore_sample_annotations(saved["sample_id"], review.RestoreAnnotationsIn(
            feature_ids=["restore-me"], edit_lock_token=lock.lock_token,
        ))
        final = review_api.sample_detail(saved["sample_id"])
        item = next(feature for feature in final["features"] if feature["feature_id"] == "restore-me")
        assert item["status"] == "edited" and item["label"] == "Infrastructure"
        assert len(final["final_geojson"]["features"]) == 2
        assert [entry["op"] for entry in final["ops"]][-3:] == ["admin_rework_annotations", "admin_delete_annotations", "admin_restore_annotations"]
    finally:
        review_api.release_admin_review_edit_lock(lock)
        scope.reset_scope(actor)


def test_admin_restore_rejects_active_shapes_and_requires_the_edit_lock(ops):
    original = square(78, 30)
    actor = scope.set_scope(scope.Scope(actor="user:validation-admin", user_id="validation-admin"))
    saved = review_api.submit_sample(_sample(idempotency_key="restore-guard", features=[
        _feat("active", "model", "kept", original, original),
    ]))
    request = review.RestoreAnnotationsIn(feature_ids=["active"], edit_lock_token="R" * 32)
    lock = review.ReviewEditLockIn(sample_id=saved["sample_id"], lock_token="S" * 32)
    try:
        review_api.acquire_admin_review_edit_lock(lock)
        with pytest.raises(HTTPException) as no_lock:
            review_api.restore_sample_annotations(saved["sample_id"], request)
        assert no_lock.value.status_code == 423
        with pytest.raises(HTTPException) as active:
            review_api.restore_sample_annotations(saved["sample_id"], review.RestoreAnnotationsIn(
                feature_ids=["active"], edit_lock_token=lock.lock_token,
            ))
        assert active.value.status_code == 409
    finally:
        review_api.release_admin_review_edit_lock(lock)
        scope.reset_scope(actor)


def test_admin_update_marker_tracks_net_change_and_clears_on_reversion(ops):
    model_geometry = square(78, 30)
    user_geometry = square(78.001, 30)
    _run("admin-net-change", change=[model_geometry])
    actor = scope.set_scope(scope.Scope(actor="user:validation-admin", user_id="validation-admin"))
    saved = review_api.submit_sample(_sample(change_run_id="admin-net-change", idempotency_key="admin-net-change-sample", features=[
        review.SampleFeature(feature_id="admin-net-feature", origin="model", status="edited", geometry=user_geometry,
                             original_geometry=model_geometry, label="Infrastructure", color="#b91c1c",
                             properties={"original_label": "Road"}),
    ]))
    lock = review.ReviewEditLockIn(sample_id=saved["sample_id"], lock_token="N" * 32)
    try:
        review_api.acquire_admin_review_edit_lock(lock)

        # Saving the same geometry and label is a no-op in the annotation state.
        review_api.update_sample_annotations(saved["sample_id"], review.AnnotationGeometryUpdateIn(
            features=[review.AnnotationGeometryChange(feature_id="admin-net-feature", geometry=user_geometry)],
            edit_lock_token=lock.lock_token,
        ))
        feature = review_api.sample_detail(saved["sample_id"])["features"][0]
        assert feature["admin_updated"] is False
        assert feature["status"] == "edited"

        # A correction back to the model is a current admin edit, but returning to
        # the reviewer's saved state clears the marker while preserving audit ops.
        review_api.update_sample_annotations(saved["sample_id"], review.AnnotationGeometryUpdateIn(
            features=[review.AnnotationGeometryChange(feature_id="admin-net-feature", geometry=model_geometry, label_id="road")],
            edit_lock_token=lock.lock_token,
        ))
        feature = review_api.sample_detail(saved["sample_id"])["features"][0]
        assert feature["admin_updated"] is True
        assert feature["status"] == "kept"

        review_api.update_sample_annotations(saved["sample_id"], review.AnnotationGeometryUpdateIn(
            features=[review.AnnotationGeometryChange(feature_id="admin-net-feature", geometry=user_geometry, label_id="infrastructure")],
            edit_lock_token=lock.lock_token,
        ))
        detail = review_api.sample_detail(saved["sample_id"])
        feature = detail["features"][0]
        assert feature["admin_updated"] is False
        assert feature["status"] == "edited"
        assert [op["op"] for op in detail["ops"]][-3:] == [
            "admin_rework_annotations", "admin_rework_annotations", "admin_rework_annotations",
        ]
    finally:
        review_api.release_admin_review_edit_lock(lock)
        scope.reset_scope(actor)


def test_unapproved_admin_rework_never_replaces_the_original_or_approved_result(ops):
    model_geometry = square(78, 30)
    _run("latest-feedback-primary", change=[model_geometry])
    older = review_api.submit_sample(_sample(change_run_id="latest-feedback-primary", idempotency_key="primary-older", features=[
        _feat("latest-feedback-primary-0", "model", "kept", model_geometry, model_geometry, label="Road", color="#ca8a04"),
    ]))
    newer = review_api.submit_sample(_sample(change_run_id="latest-feedback-primary", idempotency_key="primary-newer", features=[
        _feat("latest-feedback-primary-0", "model", "edited", square(78.002, 30), model_geometry, label="Road", color="#ca8a04"),
    ]))
    schema.with_ops_write(lambda conn: conn.execute(
        "UPDATE monitoring_review_samples SET created_at = ?, updated_at = ? WHERE sample_id = ?",
        [datetime(2026, 10, 20), datetime(2026, 10, 20), older["sample_id"]],
    ))
    schema.with_ops_write(lambda conn: conn.execute(
        "UPDATE monitoring_review_samples SET created_at = ?, updated_at = ? WHERE sample_id = ?",
        [datetime(2026, 10, 22), datetime(2026, 10, 22), newer["sample_id"]],
    ))

    _set_sample_status(newer["sample_id"], "approved")

    actor = scope.set_scope(scope.Scope(actor="user:validation-admin", user_id="validation-admin"))
    lock = review.ReviewEditLockIn(sample_id=older["sample_id"], lock_token="P" * 32)
    try:
        review_api.acquire_admin_review_edit_lock(lock)
        review_api.update_sample_annotations(older["sample_id"], review.AnnotationGeometryUpdateIn(
            features=[review.AnnotationGeometryChange(feature_id="latest-feedback-primary-0", geometry=square(78.003, 30))],
            edit_lock_token=lock.lock_token,
        ))
    finally:
        review_api.release_admin_review_edit_lock(lock)
        scope.reset_scope(actor)

    manifest = review_api.review_run("latest-feedback-primary")
    assert manifest["correction"]["sample_id"] == newer["sample_id"]
    assert manifest["correction"]["state"] == "approved"
    assert manifest["correction"]["geojson"]["features"][0]["geometry"] == review_api.sample_detail(newer["sample_id"])["final_geojson"]["features"][0]["geometry"]
    original_count = schema.with_ops_read(lambda conn: conn.execute(
        "SELECT COUNT(*) FROM monitoring_change_features WHERE change_run_id = 'latest-feedback-primary'"
    ).fetchone()[0])
    assert original_count == 1


def test_approved_label_correction_is_separate_and_never_rewrites_the_original_result(ops):
    original = square(78, 30)
    _run("review-immutable", change=[original])
    before_wkt = schema.with_ops_read(lambda c: c.execute(
        "SELECT geometry_wkt FROM monitoring_change_features WHERE change_run_id = 'review-immutable'"
    ).fetchone()[0])

    submitted = review_api.submit_sample(_sample(change_run_id="review-immutable", idempotency_key="immutable-label", features=[
        _feat("review-immutable-0", "model", "edited", original, original, label="Infrastructure", color="#b91c1c"),
    ]))
    out = _set_sample_status(submitted["sample_id"], "approved")
    manifest = review_api.review_run("review-immutable")

    assert out["correction_saved"] is True
    assert manifest["correction"]["state"] == "approved"
    assert manifest["correction"]["count"] == 1
    properties = manifest["correction"]["geojson"]["features"][0]["properties"]
    assert properties["label"] == "Infrastructure" and properties["color"] == "#b91c1c"
    after_wkt = schema.with_ops_read(lambda c: c.execute(
        "SELECT geometry_wkt FROM monitoring_change_features WHERE change_run_id = 'review-immutable'"
    ).fetchone()[0])
    assert after_wkt == before_wkt
    stored = schema.with_ops_read(lambda c: c.execute(
        "SELECT sample_id, status, feature_count, geojson FROM monitoring_corrections WHERE sample_id = ?", [submitted["sample_id"]]
    ).fetchone())
    assert stored[:3] == (submitted["sample_id"], "approved", 1)
    stored_properties = json.loads(stored[3])["features"][0]["properties"]
    assert stored_properties["label"] == "Infrastructure" and stored_properties["color"] == "#b91c1c"
    approved = schema.with_ops_read(lambda c: c.execute(
        "SELECT sample_id, kind, side, status, feature_count FROM monitoring_approved_results WHERE sample_id = ?",
        [submitted["sample_id"]],
    ).fetchone())
    assert approved == (submitted["sample_id"], "change", None, "approved", 1)
    approved_feature = schema.with_ops_read(lambda c: c.execute(
        "SELECT label, color FROM monitoring_approved_result_features WHERE approved_result_id = ?",
        [submitted["sample_id"]],
    ).fetchone())
    assert approved_feature == ("Infrastructure", "#b91c1c")


def test_submitted_feedback_stays_pending_until_admin_approval(ops):
    kept, removed = square(78, 30), square(78.01, 30)
    _run("feedback-primary", change=[kept, removed])
    submitted = review_api.submit_sample(_sample(change_run_id="feedback-primary", features=[
        _feat("feedback-primary-0", "model", "kept", kept, kept),
        _feat("feedback-primary-1", "model", "deleted", None, removed),
    ]))

    manifest = review_api.review_run("feedback-primary")
    assert manifest["correction"]["state"] == "none"
    assert manifest["change"]["count"] == 2
    assert schema.with_ops_read(lambda c: c.execute(
        "SELECT COUNT(*) FROM monitoring_approved_results WHERE sample_id = ?", [submitted["sample_id"]]
    ).fetchone()[0]) == 0

    _set_sample_status(submitted["sample_id"], "approved")
    manifest = review_api.review_run("feedback-primary")
    assert manifest["correction"]["state"] == "approved"
    assert manifest["correction"]["sample_id"] == submitted["sample_id"]
    assert manifest["correction"]["count"] == 1
    assert manifest["correction"]["geojson"]["features"][0]["id"] == "feedback-primary-0"
    # Approval is a separate primary result; the original model rows remain intact.
    assert manifest["change"]["count"] == 2
    assert schema.with_ops_read(lambda c: c.execute(
        "SELECT COUNT(*) FROM monitoring_change_features WHERE change_run_id = 'feedback-primary'"
    ).fetchone()[0]) == 2


def test_change_run_api_uses_only_approved_feedback_and_keeps_model_geometry_for_review(ops):
    original, removed = square(78, 30), square(78.01, 30)
    _run("feedback-api-primary", change=[original, removed])
    submitted = review_api.submit_sample(_sample(change_run_id="feedback-api-primary", features=[
        _feat("feedback-api-primary-0", "model", "edited", square(78, 30, 0.002), original, label="Infrastructure", color="#b91c1c"),
        _feat("feedback-api-primary-1", "model", "deleted", None, removed),
    ]))

    pending = schema.with_ops_read(lambda conn: api._change_run(conn, "feedback-api-primary"))
    assert pending["primary_feedback"]["state"] == "none"
    assert len(pending["geojson"]["features"]) == 2

    _set_sample_status(submitted["sample_id"], "approved")

    result = schema.with_ops_read(lambda conn: api._change_run(conn, "feedback-api-primary"))

    assert result["primary_feedback"]["state"] == "approved"
    assert result["primary_feedback"]["count"] == 1
    assert len(result["geojson"]["features"]) == 1
    assert result["geojson"]["features"][0]["properties"]["label"] == "Infrastructure"
    assert len(result["model_geojson"]["features"]) == 2
    alert_geojson = schema.with_ops_read(lambda conn: api._db_change_geojson(conn, "feedback-api-primary"))
    assert len(alert_geojson["features"]) == 1
    assert alert_geojson["metadata"]["source"] == "monitoring_approved_results"
    assert schema.with_ops_read(lambda c: c.execute(
        "SELECT COUNT(*) FROM monitoring_change_features WHERE change_run_id = 'feedback-api-primary'"
    ).fetchone()[0]) == 2


def test_rejected_feedback_is_not_primary_and_previous_feedback_returns(ops):
    kept, removed = square(78, 30), square(78.01, 30)
    _run("feedback-rejected", change=[kept, removed])
    first = review_api.submit_sample(_sample(change_run_id="feedback-rejected", features=[
        _feat("feedback-rejected-0", "model", "kept", kept, kept),
    ]))
    _set_sample_status(first["sample_id"], "approved")
    later = review_api.submit_sample(_sample(change_run_id="feedback-rejected", features=[]))
    _set_sample_status(later["sample_id"], "rejected")
    manifest = review_api.review_run("feedback-rejected")
    assert manifest["correction"]["state"] == "approved"
    assert manifest["correction"]["sample_id"] == first["sample_id"]
    assert manifest["correction"]["count"] == 1


def test_approved_before_and_after_cloud_reviews_are_separate_and_override_only_their_side(ops):
    original_before = square(78, 30)
    original_after = square(78.01, 30)
    _run("cloud-approval", change=[square(78.02, 30)],
         cloud_before=fc(original_before), cloud_pct=(5.0, 6.0))
    schema.with_ops_write(lambda conn: conn.execute(
        "UPDATE change_runs SET cloud_after_geojson = ? WHERE change_id = ?",
        [fc(original_after), "cloud-approval"],
    ))
    before_sample = review_api.submit_sample(_sample(
        change_run_id="cloud-approval", kind="cloud", side="before",
        idempotency_key="cloud-before-approved", features=[
            _feat("cloud-before-1", "model", "edited", square(78.001, 30), original_before),
        ],
    ))
    after_sample = review_api.submit_sample(_sample(
        change_run_id="cloud-approval", kind="cloud", side="after",
        idempotency_key="cloud-after-approved", features=[
            _feat("cloud-after-1", "model", "deleted", None, original_after),
        ],
    ))
    _set_sample_status(before_sample["sample_id"], "approved")
    _set_sample_status(after_sample["sample_id"], "approved")

    manifest = review_api.review_run("cloud-approval")
    assert manifest["cloud"]["before_feedback"]["sample_id"] == before_sample["sample_id"]
    assert manifest["cloud"]["after_feedback"]["sample_id"] == after_sample["sample_id"]
    assert manifest["cloud"]["before"]["features"][0]["geometry"] == square(78.001, 30)
    assert manifest["cloud"]["after"]["features"] == []
    stored = schema.with_ops_read(lambda conn: conn.execute(
        """SELECT kind, side, status FROM monitoring_approved_results
             WHERE sample_id IN (?, ?) ORDER BY side""",
        [before_sample["sample_id"], after_sample["sample_id"]],
    ).fetchall())
    assert stored == [("cloud", "after", "approved"), ("cloud", "before", "approved")]
    # Original core cloud outlines remain unchanged after the feedback approvals.
    originals = schema.with_ops_read(lambda conn: conn.execute(
        "SELECT cloud_before_geojson, cloud_after_geojson FROM change_runs WHERE change_id = ?",
        ["cloud-approval"],
    ).fetchone())
    assert json.loads(originals[0]) == json.loads(fc(original_before))
    assert json.loads(originals[1]) == json.loads(fc(original_after))


def test_reworking_approved_sample_hides_stale_result_and_reapproval_publishes_new_geometry(ops):
    original = square(78, 30)
    first_edit = square(78.001, 30)
    second_edit = square(78.002, 30)
    _run("approval-rework", change=[original])
    original_wkt = schema.with_ops_read(lambda conn: conn.execute(
        "SELECT geometry_wkt FROM monitoring_change_features WHERE change_run_id = 'approval-rework'"
    ).fetchone()[0])
    submitted = review_api.submit_sample(_sample(change_run_id="approval-rework", features=[
        _feat("approval-rework-0", "model", "edited", first_edit, original,
              label="Infrastructure", color="#b91c1c"),
    ]))
    _set_sample_status(submitted["sample_id"], "approved")

    actor = scope.set_scope(scope.Scope(actor="user:review-admin", user_id="review-admin"))
    lock = review.ReviewEditLockIn(sample_id=submitted["sample_id"], lock_token="R" * 32)
    try:
        review_api.acquire_admin_review_edit_lock(lock)
        review_api.update_sample_annotations(submitted["sample_id"], review.AnnotationGeometryUpdateIn(
            features=[review.AnnotationGeometryChange(feature_id="approval-rework-0", geometry=second_edit)],
            edit_lock_token=lock.lock_token,
        ))
    finally:
        review_api.release_admin_review_edit_lock(lock)
        scope.reset_scope(actor)

    pending = schema.with_ops_read(lambda conn: api._change_run(conn, "approval-rework"))
    assert pending["primary_feedback"]["state"] == "none"
    assert json.loads(json.dumps(pending["geojson"]["features"][0]["geometry"])) == original
    assert schema.with_ops_read(lambda conn: conn.execute(
        "SELECT status FROM monitoring_approved_results WHERE sample_id = ?",
        [submitted["sample_id"]],
    ).fetchone()[0]) == "submitted"

    _set_sample_status(submitted["sample_id"], "approved")
    approved = schema.with_ops_read(lambda conn: api._change_run(conn, "approval-rework"))
    assert approved["primary_feedback"]["state"] == "approved"
    assert approved["geojson"]["features"][0]["geometry"] == second_edit
    assert schema.with_ops_read(lambda conn: conn.execute(
        "SELECT geometry_wkt FROM monitoring_change_features WHERE change_run_id = 'approval-rework'"
    ).fetchone()[0]) == original_wkt


def test_a_cloud_correction_is_kept_apart_from_the_change_one_and_needs_its_picture(ops):
    tok = scope.set_scope(scope.Scope(actor="user:kavin_r", user_id="u-1"))
    try:
        a = square(78, 30)
        with pytest.raises(HTTPException) as e:
            review_api.submit_sample(_sample(kind="cloud", features=[_feat("a", "model", "kept", a, a)]))
        assert e.value.status_code == 400 and "before or after" in e.value.detail
        review_api.submit_sample(_sample(idempotency_key="c1", kind="cloud", side="before", decision="accepted", features=[_feat("a", "model", "kept", a, a)]))
        review_api.submit_sample(_sample(idempotency_key="c2", kind="change", side="after", decision="accepted", features=[_feat("a", "model", "kept", a, a)]))
        recs = [json.loads(x) for x in review_api.export_samples().body.decode().strip().splitlines()]
        assert {(r["kind"], r["side"]) for r in recs} == {("cloud", "before"), ("change", None)}      # a change sample never carries a side
    finally:
        scope.reset_scope(tok)


def test_a_combined_cloud_file_is_split_by_side_not_put_on_one_picture():
    combined = json.loads(fc(square(78, 30), square(78.01, 30), square(78.02, 30)))
    combined["features"][0]["properties"] = {"cloud_side": "before"}
    combined["features"][1]["properties"] = {"cloud_side": "after"}
    combined["features"][2]["properties"] = {"feature": "cloud_after"}
    b, a = review._split_cloud_by_side(combined)
    assert len(b) == 1 and len(a) == 2
    assert review._split_cloud_by_side({"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {}, "geometry": square(78, 30)}]}) == ([], [])   # no side: not guessed


def test_the_earlier_day_is_always_before_and_everything_swaps_with_it():
    m = {"dates": {"before": "2026-09-27", "after": "2026-09-25"},
         "imagery": {"before": {"date": "2026-09-27"}, "after": {"date": "2026-09-25"}},
         "cloud": {"before_percent": 30, "after_percent": 2, "before": {"features": ["late"]}, "after": {"features": ["early"]}}}
    out = review._in_date_order(m)
    assert out["dates"] == {"before": "2026-09-25", "after": "2026-09-27"}
    assert out["imagery"]["before"]["date"] == "2026-09-25"
    assert (out["cloud"]["before_percent"], out["cloud"]["after_percent"]) == (2, 30)
    assert out["cloud"]["before"]["features"] == ["early"]
    ok = {"dates": {"before": "2026-09-25", "after": "2026-09-27"}, "imagery": {"before": 1, "after": 2}, "cloud": {"before_percent": 1, "after_percent": 2, "before": 1, "after": 2}}
    assert review._in_date_order(dict(ok))["imagery"] == {"before": 1, "after": 2}          # already in order: untouched
