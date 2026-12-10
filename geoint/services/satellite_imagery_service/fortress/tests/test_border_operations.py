"""Operations and reference layers against a real (temporary) operations database."""
from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from fortress.modules.medium_resolution.daily_scan.application import pipeline
from geoint.modules.medium_resolution.store import schema
from geoint.sdk import host
from fortress import services

from fortress.modules.medium_resolution.border_blocks.infrastructure import reference, store


@pytest.fixture()
def ops(tmp_path, monkeypatch):
    db = tmp_path / "ops.duckdb"
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(db))
    monkeypatch.setenv("GEOINT_MASTER_DB_PATH", str(tmp_path / "master.duckdb"))
    schema._SCHEMA_READY.clear()
    schema.ensure_schema(db)
    for module in (store, reference):
        monkeypatch.setattr(module, "_ready", False)
    reference._cache.clear()
    store.ensure_schema()
    return db


def _count(sql, *params):
    return host.ops_read(lambda c: c.execute(sql, list(params)).fetchone()[0])


def _seed_location(location_id, name):
    host.ops_write(lambda c: services.upsert_scan_location(c, location_id, name, 30.0 + location_id, 78.0, 3000.0, "core"))


# ------------------------------------------------------------------------------------------------ border operations
def test_plan_is_a_dry_run_that_creates_nothing(ops):
    plan = store.public_plan(store.plan_border(["BTN"], 2, 1, 6))
    assert plan["codes"] == ["BTN"] and plan["total"]["total_tiles"] > plan["total"]["border_tiles"] > 0
    assert plan["targets"] > 0 and not plan["too_many"]
    assert _count("SELECT COUNT(*) FROM monitoring_locations WHERE source = 'border'") == 0
    assert _count("SELECT COUNT(*) FROM fortress_operations") == 0


def test_a_border_operation_creates_scan_targets_the_default_scan_never_touches(ops):
    _seed_location(1, "Alpha")
    op = store.create_border("Bhutan watch", ["BTN"], 1, 1, 6, "user:admin")
    assert op["kind"] == "border" and op["targets_total"] > 50 and op["targets_scanned"] == 0
    assert _count("SELECT COUNT(*) FROM monitoring_locations WHERE source = 'border'") == 0              # made lazily: planning a corridor is instant
    assert _count("SELECT COUNT(*) FROM fortress_border_blocks") == op["targets_total"]
    assert _count("SELECT MIN(location_id) FROM fortress_border_blocks") > store.BORDER_ID_BASE
    store.run(op["operation_id"], max_targets=5, plan_only=False, logical_date=None, actor="u")
    host.ops_write(lambda c: c.execute("UPDATE monitoring_scan_runs SET status = 'completed'"))
    assert _count("SELECT COUNT(*) FROM monitoring_locations WHERE source = 'border' AND active = true") == 5
    # the daily/default scan covers the monitored list only
    run_id = pipeline.create_scan_run(date.today() - timedelta(days=3), force=True)
    items = host.ops_read(lambda c: c.execute("SELECT location_id FROM monitoring_scan_items WHERE run_id = ?", [run_id]).fetchall())
    assert [i[0] for i in items] == [1]
    # each target has a square area of interest
    aoi = host.ops_read(lambda c: c.execute("SELECT radius_m, square_geojson FROM monitoring_location_aois a JOIN monitoring_locations l USING (location_id) WHERE l.source = 'border' LIMIT 1").fetchone())
    assert 2000 < aoi[0] < 4000 and json.loads(aoi[1])["geometry"]["type"] == "Polygon"


def test_names_must_be_unique_and_the_limit_is_enforced(ops):
    store.create_border("Alpha ops", ["BTN"], 0, 0, 6, "u")
    with pytest.raises(store.OperationError) as dup:
        store.create_border("alpha OPS", ["BTN"], 0, 0, 6, "u")
    assert dup.value.status == 409
    with pytest.raises(store.OperationError):
        store.create_border("Everything", None, 150, 150, 2, "u")            # far beyond MAX_TARGETS
    assert _count("SELECT COUNT(*) FROM fortress_operations") == 1


def test_running_queues_a_batch_least_recently_scanned_first(ops):
    op = store.create_border("Bhutan", ["BTN"], 0, 0, 6, "user:admin")
    preview = store.run(op["operation_id"], max_targets=5, plan_only=True, logical_date=None, actor="u")
    assert preview["batch"] == 5 and "run_id" not in preview
    assert _count("SELECT COUNT(*) FROM monitoring_scan_runs") == 0               # a plan only queues nothing
    first = store.run(op["operation_id"], max_targets=5, plan_only=False, logical_date=None, actor="u")
    assert first["status"] == "queued" and first["batch"] == 5
    items = {r[0] for r in host.ops_read(lambda c: c.execute("SELECT location_id FROM monitoring_scan_items WHERE run_id = ?", [first["run_id"]]).fetchall())}
    assert len(items) == 5
    with pytest.raises(store.OperationError) as busy:                           # a second run while one is queued is refused
        store.run(op["operation_id"], max_targets=5, plan_only=False, logical_date=None, actor="u")
    assert busy.value.status == 409
    host.ops_write(lambda c: c.execute("UPDATE monitoring_scan_runs SET status = 'completed'"))
    second = store.run(op["operation_id"], max_targets=5, plan_only=False, logical_date=None, actor="u")
    nxt = {r[0] for r in host.ops_read(lambda c: c.execute("SELECT location_id FROM monitoring_scan_items WHERE run_id = ?", [second["run_id"]]).fetchall())}
    assert len(nxt) == 5 and not (items & nxt)                                  # rotation: the next batch is targets not scanned yet
    assert store.get(op["operation_id"])["targets_scanned"] >= 5
    assert store.get(op["operation_id"])["last_run_id"] == second["run_id"]


def test_deleting_removes_unscanned_blocks_and_keeps_scanned_ones_inactive(ops):
    op = store.create_border("Bhutan", ["BTN"], 0, 0, 6, "user:admin")
    total = op["targets_total"]
    run = store.run(op["operation_id"], max_targets=3, plan_only=False, logical_date=None, actor="u")
    host.ops_write(lambda c: c.execute("UPDATE monitoring_scan_runs SET status = 'completed'"))
    store.delete(op["operation_id"], "user:admin")
    assert _count("SELECT COUNT(*) FROM fortress_operations") == 0
    left = _count("SELECT COUNT(*) FROM monitoring_locations WHERE source = 'border'")
    assert left == 3 and run["batch"] == 3 and total > 3                          # only the 3 that were scanned stay (inactive, history kept)
    assert _count("SELECT COUNT(*) FROM fortress_border_blocks") == 3
    assert _count("SELECT COUNT(*) FROM monitoring_locations WHERE source = 'border' AND active = true") == 0


def test_two_operations_share_blocks(ops):
    a = store.create_border("Shared A", ["BTN"], 0, 0, 6, "u")
    b = store.create_border("Shared B", ["BTN"], 0, 0, 6, "u")
    assert a["targets_total"] == b["targets_total"]
    assert _count("SELECT COUNT(*) FROM fortress_border_blocks") == a["targets_total"]
    store.delete(a["operation_id"], "u")
    assert _count("SELECT COUNT(*) FROM fortress_border_blocks") == b["targets_total"]   # still used by B


# ------------------------------------------------------------------------------------------------ predefined & coordinates
def test_predefined_operation(ops):
    for i, n in ((1, "Alpha"), (2, "Bravo"), (3, "Charlie")):
        _seed_location(i, n)
    op = store.create_predefined("Two sectors", [1, 3], False, "u")
    assert op["kind"] == "predefined" and op["targets_total"] == 2
    assert store.create_predefined("All", None, True, "u")["targets_total"] == 3
    with pytest.raises(store.OperationError):
        store.create_predefined("Bad", [99], False, "u")
    with pytest.raises(store.OperationError):
        store.create_predefined("Empty", [], False, "u")
    ran = store.run(op["operation_id"], max_targets=10, plan_only=False, logical_date=None, actor="u")
    assert {r[0] for r in host.ops_read(lambda c: c.execute("SELECT location_id FROM monitoring_scan_items WHERE run_id = ?", [ran["run_id"]]).fetchall())} == {1, 3}


def test_coordinates_operation_adds_monitored_locations(ops, monkeypatch):
    made = []

    def fake_create(name, lat, lon, radius):
        made.append(name)
        location_id = 100 + len(made)
        host.ops_write(lambda c: services.upsert_scan_location(c, location_id, name, lat, lon, radius, "ui"))
        return location_id

    monkeypatch.setattr(services, "create_monitored_location", fake_create)
    monkeypatch.setattr(services, "delete_monitored_location", lambda i: host.ops_write(lambda c: c.execute("DELETE FROM monitoring_locations WHERE location_id = ?", [i])))
    op = store.create_coordinates("New points", [{"name": "Point one", "lat": 34.1, "lon": 78.2}, {"name": "Point two", "lat": 34.5, "lon": 78.9, "radius_m": 1500}], "u")
    assert op["kind"] == "coordinates" and op["targets_total"] == 2 and made == ["Point one", "Point two"]
    page = store.targets(op["operation_id"], 10, 0)
    assert [t["label"] for t in page["items"]] == ["Point one", "Point two"] and page["items"][1]["radius_m"] == 1500
    with pytest.raises(store.OperationError):
        store.create_coordinates("Nothing", [], "u")


def test_a_failing_coordinate_leaves_nothing_behind(ops, monkeypatch):
    created, removed = [], []

    def fake_create(name, lat, lon, radius):
        if name == "Bad":
            raise RuntimeError("duplicate")
        created.append(name)
        return len(created)

    monkeypatch.setattr(services, "create_monitored_location", fake_create)
    monkeypatch.setattr(services, "delete_monitored_location", lambda i: removed.append(i))
    with pytest.raises(RuntimeError):
        store.create_coordinates("Mixed", [{"name": "Good", "lat": 1.0, "lon": 1.0}, {"name": "Bad", "lat": 2.0, "lon": 2.0}], "u")
    assert removed == [1] and _count("SELECT COUNT(*) FROM fortress_operations") == 0


# ------------------------------------------------------------------------------------------------ drawing and editing
def test_coverage_runs_add_up_to_the_counts(ops):
    cov = store.coverage(["BTN"], 2, 1)
    runs = cov["runs"]["BTN"]
    count = lambda part: sum(b - a + 1 for _, a, b in runs[part])                 # noqa: E731
    total = cov["total"]
    assert (count("border"), count("india"), count("foreign")) == (total["border_tiles"], total["india_tiles"], total["foreign_tiles"])
    assert cov["zoom"] == 15 and total["total_tiles"] == count("border") + count("india") + count("foreign")
    with pytest.raises(store.OperationError):
        store.coverage(["BTN"], 501, 0)


def test_border_lines_carry_name_and_code(ops):
    lines = store.border_lines(["PAK", "CHN"])
    assert [f["properties"]["CODE"] for f in lines["features"]] == ["PAK", "CHN"]
    assert lines["features"][0]["properties"]["BORDER"] == "INDIA-PAKISTAN" and lines["features"][0]["geometry"]["type"].endswith("LineString")


def test_operation_geometry_flags_scanned_targets(ops):
    op = store.create_border("Bhutan map", ["BTN"], 0, 0, 6, "u")
    store.run(op["operation_id"], max_targets=3, plan_only=False, logical_date=None, actor="u")
    geo = store.geometry(op["operation_id"])
    assert len(geo["features"]) == op["targets_total"] and sum(f["properties"]["queued"] for f in geo["features"]) == 3
    assert geo["features"][0]["geometry"]["type"] == "Polygon"


def test_editing_a_predefined_operation(ops):
    for i, n in ((1, "Alpha"), (2, "Bravo"), (3, "Charlie")):
        _seed_location(i, n)
    op = store.create_predefined("Pair", [1, 2], False, "u")
    opid = op["operation_id"]
    after = store.update(opid, name="Pair renamed", location_ids=[2, 3], add_points=None, remove_location_ids=None, border=None, actor="u")
    assert after["name"] == "Pair renamed" and after["targets_total"] == 2
    assert [t["location_id"] for t in store.targets(opid, 10, 0)["items"]] == [2, 3]
    assert store.update(opid, name=None, location_ids=None, add_points=None, remove_location_ids=[2], border=None, actor="u")["targets_total"] == 1
    with pytest.raises(store.OperationError):                                               # an operation cannot end up empty
        store.update(opid, name=None, location_ids=None, add_points=None, remove_location_ids=[3], border=None, actor="u")
    with pytest.raises(store.OperationError):
        store.update(opid, name=None, location_ids=[99], add_points=None, remove_location_ids=None, border=None, actor="u")
    store.create_predefined("Other", [1], False, "u")
    with pytest.raises(store.OperationError) as dup:
        store.update(opid, name="other", location_ids=None, add_points=None, remove_location_ids=None, border=None, actor="u")
    assert dup.value.status == 409


def test_editing_keeps_the_scan_history_of_targets_that_stay(ops):
    for i, n in ((1, "Alpha"), (2, "Bravo")):
        _seed_location(i, n)
    op = store.create_predefined("History", [1, 2], False, "u")
    store.run(op["operation_id"], max_targets=1, plan_only=False, logical_date=None, actor="u")
    queued = {t["location_id"]: t["last_queued_at"] for t in store.targets(op["operation_id"], 10, 0)["items"]}
    store.update(op["operation_id"], name=None, location_ids=[2, 1], add_points=None, remove_location_ids=None, border=None, actor="u")
    assert {t["location_id"]: t["last_queued_at"] for t in store.targets(op["operation_id"], 10, 0)["items"]} == queued


def test_editing_a_border_corridor_rebuilds_the_targets(ops):
    op = store.create_border("Bhutan edit", ["BTN"], 0, 0, 6, "u")
    run = store.run(op["operation_id"], max_targets=4, plan_only=False, logical_date=None, actor="u")
    host.ops_write(lambda c: c.execute("UPDATE monitoring_scan_runs SET status = 'completed'"))
    wider = store.update(op["operation_id"], name=None, location_ids=None, add_points=None, remove_location_ids=None,
                         border={"codes": ["BTN"], "india_n": 3, "foreign_n": 3, "block_tiles": 6}, actor="u")
    assert wider["targets_total"] > op["targets_total"] and wider["params"]["india_n"] == 3
    assert wider["targets_scanned"] == run["batch"]                                        # the 4 scanned blocks are still the same blocks
    back = store.update(op["operation_id"], name=None, location_ids=None, add_points=None, remove_location_ids=None,
                        border={"codes": ["BTN"], "india_n": 0, "foreign_n": 0, "block_tiles": 6}, actor="u")
    assert back["targets_total"] == op["targets_total"]
    assert _count("SELECT COUNT(*) FROM fortress_border_blocks") == op["targets_total"]       # the extra blocks were removed again
    with pytest.raises(store.OperationError):
        store.update(op["operation_id"], name=None, location_ids=[1], add_points=None, remove_location_ids=None, border=None, actor="u")


def test_editing_a_coordinates_operation(ops, monkeypatch):
    made = []

    def fake_create(name, lat, lon, radius):
        made.append(name)
        location_id = 200 + len(made)
        host.ops_write(lambda c: services.upsert_scan_location(c, location_id, name, lat, lon, radius, "ui"))
        return location_id

    monkeypatch.setattr(services, "create_monitored_location", fake_create)
    op = store.create_coordinates("Points", [{"name": "One place", "lat": 30.0, "lon": 78.0}], "u")
    after = store.update(op["operation_id"], name=None, location_ids=None, add_points=[{"name": "Two place", "lat": 31.0, "lon": 79.0}], remove_location_ids=None, border=None, actor="u")
    assert after["targets_total"] == 2 and made == ["One place", "Two place"]
    assert store.update(op["operation_id"], name=None, location_ids=None, add_points=None, remove_location_ids=[201], border=None, actor="u")["targets_total"] == 1
    assert _count("SELECT COUNT(*) FROM monitoring_locations WHERE location_id = 201") == 1         # taking a place out never deletes the monitored location


# ------------------------------------------------------------------------------------------------ regions and the automatic scan
RECT = {"shape": "rectangle", "west": 74.0, "south": 31.0, "east": 74.5, "north": 31.5}


def test_a_region_is_planned_then_created_like_any_operation(ops):
    plan = store.public_plan(store.plan_region(RECT, 6))
    assert plan["targets"] > 50 and plan["area_km2"] > 2000 and not plan["too_many"]
    op = store.create_region("Lahore sector", RECT, 6, "u")
    assert op["kind"] == "region" and op["targets_total"] == plan["targets"] and op["params"]["shape"]["west"] == 74.0
    assert _count("SELECT COUNT(*) FROM monitoring_locations WHERE source = 'border'") == 0
    geo = store.geometry(op["operation_id"])
    assert len(geo["features"]) == plan["targets"] and geo["features"][0]["geometry"]["type"] == "Polygon"
    ran = store.run(op["operation_id"], max_targets=5, plan_only=False, logical_date=None, actor="u")
    assert ran["batch"] == 5 and _count("SELECT COUNT(*) FROM monitoring_locations WHERE source = 'border'") == 5


@pytest.mark.parametrize("shape,message", [
    ({"shape": "rectangle", "west": 75, "south": 31, "east": 74, "north": 32}, "west < east"),
    ({"shape": "circle", "lat": 31, "lon": 74, "radius_km": 0.1}, "radius"),
    ({"shape": "polygon", "geojson": {"type": "Point", "coordinates": [1, 2]}}, "Polygon"),
    ({"shape": "triangle"}, "rectangle"),
    ({"shape": "rectangle", "west": 40, "south": 0, "east": 120, "north": 60}, "too large"),
])
def test_a_bad_region_is_explained(ops, shape, message):
    with pytest.raises(store.OperationError, match=message):
        store.plan_region(shape, 6)


def test_editing_a_region_rebuilds_its_targets(ops):
    op = store.create_region("Grow me", RECT, 6, "u")
    store.run(op["operation_id"], max_targets=3, plan_only=False, logical_date=None, actor="u")
    host.ops_write(lambda c: c.execute("UPDATE monitoring_scan_runs SET status = 'completed'"))
    bigger = {**RECT, "east": 74.8}
    after = store.update(op["operation_id"], name="Grown", location_ids=None, add_points=None, remove_location_ids=None, border=None, region={"shape": bigger, "block_tiles": 6}, actor="u")
    assert after["targets_total"] > op["targets_total"] and after["name"] == "Grown" and after["targets_scanned"] == 3


def test_an_operation_set_to_automatic_joins_only_the_automatic_daily_run(ops):
    for i, n in ((1, "Alpha"), (2, "Bravo")):
        _seed_location(i, n)
    op = store.create_region("Auto region", RECT, 6, "u")
    store.register_auto()
    try:
        # off by default: the automatic run covers the monitored list only
        run0 = pipeline.create_scan_run(date.today() - timedelta(days=5), force=True, automatic=True)
        assert {r[0] for r in host.ops_read(lambda c: c.execute("SELECT location_id FROM monitoring_scan_items WHERE run_id = ?", [run0]).fetchall())} == {1, 2}
        assert store.set_auto(op["operation_id"], True, 7, "u")["auto_enabled"] is True
        # a manual "run everything" never picks automatic operations up
        run1 = pipeline.create_scan_run(date.today() - timedelta(days=6), force=True)
        assert len(host.ops_read(lambda c: c.execute("SELECT location_id FROM monitoring_scan_items WHERE run_id = ?", [run1]).fetchall())) == 2
        # the automatic daily run adds the next batch (7 targets) of the operation
        run2 = pipeline.create_scan_run(date.today() - timedelta(days=7), force=True, automatic=True)
        ids = {r[0] for r in host.ops_read(lambda c: c.execute("SELECT location_id FROM monitoring_scan_items WHERE run_id = ?", [run2]).fetchall())}
        assert {1, 2} <= ids and len(ids) == 9 and all(i > store.BORDER_ID_BASE for i in ids - {1, 2})
        assert store.get(op["operation_id"])["targets_scanned"] == 7
        # the next day's batch continues with the targets not scanned yet
        run3 = pipeline.create_scan_run(date.today() - timedelta(days=8), force=True, automatic=True)
        ids3 = {r[0] for r in host.ops_read(lambda c: c.execute("SELECT location_id FROM monitoring_scan_items WHERE run_id = ?", [run3]).fetchall())} - {1, 2}
        assert len(ids3) == 7 and not (ids3 & (ids - {1, 2}))
        store.set_auto(op["operation_id"], False, None, "u")
        run4 = pipeline.create_scan_run(date.today() - timedelta(days=9), force=True, automatic=True)
        assert len(host.ops_read(lambda c: c.execute("SELECT location_id FROM monitoring_scan_items WHERE run_id = ?", [run4]).fetchall())) == 2
    finally:
        pipeline._auto_target_providers.clear()


def test_a_weekly_operation_only_joins_the_run_on_its_days(ops):
    _seed_location(1, "Alpha")
    op = store.create_region("Weekly region", RECT, 6, "u")
    store.register_auto()
    monday = date(2026, 10, 19)
    try:
        on = store.set_auto(op["operation_id"], True, 5, "u", "weekly", [0])
        assert on["auto_frequency"] == "weekly" and on["auto_weekdays"] == [0] and on["schedule_text"] == "every week, on Monday"
        assert host.ops_read(lambda c: store.auto_due(c, monday)) is True
        assert host.ops_read(lambda c: store.auto_due(c, monday + timedelta(days=1))) is False
        tuesday_run = pipeline.create_scan_run(monday + timedelta(days=1), force=True, automatic=True)
        assert {r[0] for r in host.ops_read(lambda c: c.execute("SELECT location_id FROM monitoring_scan_items WHERE run_id = ?", [tuesday_run]).fetchall())} == {1}
        monday_run = pipeline.create_scan_run(monday, force=True, automatic=True)
        assert len(host.ops_read(lambda c: c.execute("SELECT location_id FROM monitoring_scan_items WHERE run_id = ?", [monday_run]).fetchall())) == 6
        # changing only the schedule keeps the switch on; an empty weekly choice is refused
        kept = store.set_auto(op["operation_id"], None, None, "u", "weekly", [2, 4])
        assert kept["auto_enabled"] is True and kept["auto_weekdays"] == [2, 4] and kept["auto_batch"] == 5
        with pytest.raises(store.OperationError):
            store.set_auto(op["operation_id"], None, None, "u", "weekly", [])
        monthly = store.set_auto(op["operation_id"], None, None, "u", "monthly", None, 5)
        assert monthly["auto_frequency"] == "monthly" and monthly["auto_monthday"] == 5 and monthly["schedule_text"] == "every month, on day 5"
        assert host.ops_read(lambda c: store.auto_due(c, date(2026, 11, 5))) is True and host.ops_read(lambda c: store.auto_due(c, date(2026, 11, 6))) is False
        for day in (29, 30, 31):
            late = store.set_auto(op["operation_id"], None, None, "u", "monthly", None, day)
            assert late["auto_monthday"] == day
            assert store.get(op["operation_id"])["auto_monthday"] == day
            assert host.ops_read(lambda c: store.auto_due(c, date(2026, 2, 28))) is True
            assert host.ops_read(lambda c: store.auto_due(c, date(2026, 2, 27))) is False
        with pytest.raises(store.OperationError):
            store.set_auto(op["operation_id"], None, None, "u", "monthly", None, 32)
        assert store.set_auto(op["operation_id"], None, None, "u", "daily", None)["schedule_text"] == "every day"
    finally:
        pipeline._auto_target_providers.clear()
        pipeline._auto_due_providers.clear()


# ------------------------------------------------------------------------------------------------ reference layers
def _atlas(extra=None, mask=True):
    borders = [{"type": "Feature", "properties": {"DATA_ROLE": "country_border", "CODE": "TST", "COUNTRY": "Testland"},
                "geometry": {"type": "LineString", "coordinates": [[77.0, 30.0], [77.2, 30.2]]}}]
    feats = borders + ([{"type": "Feature", "properties": {"DATA_ROLE": "india_mask"},
                         "geometry": {"type": "Polygon", "coordinates": [[[76, 29], [78, 29], [78, 31], [76, 31], [76, 29]]]}}] if mask else [])
    return json.dumps({"type": "FeatureCollection", "features": feats + (extra or [])}).encode()


def test_packaged_layers_are_served_unchanged(ops):
    info, raw = reference.read_active("india_boundary")
    assert info.source == "packaged" and info.size_bytes == len(raw) > 50_000_000 and info.feature_count == 40
    assert json.loads(raw)["features"][0]["properties"]["STATE"] == "ANDAMAN & NICOBAR"      # the full-resolution file, not a simplified copy


@pytest.mark.parametrize("raw,message", [
    (b"not json", "not a valid GeoJSON"),
    (json.dumps({"type": "Feature"}).encode(), "FeatureCollection"),
    (_atlas(mask=False), "india_mask"),
    (json.dumps({"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"DATA_ROLE": "country_border", "CODE": "X", "COUNTRY": "X"},
                                                              "geometry": {"type": "LineString", "coordinates": [[500, 30], [77, 30]]}}]}).encode(), "longitude/latitude"),
])
def test_bad_atlas_uploads_are_refused_with_a_clear_message(ops, raw, message):
    with pytest.raises(ValueError, match=message):
        reference.validate("border_atlas", raw)


def test_replacing_and_restoring_a_layer(ops):
    packaged = reference.active_info("border_atlas")
    uploaded = reference.save_upload("border_atlas", _atlas(), "mine.geojson", "user:admin")
    assert uploaded.source == "uploaded" and uploaded.version == 1 and uploaded.filename == "mine.geojson"
    assert reference.read_active("border_atlas")[1] == _atlas()                              # byte for byte
    assert reference.atlas_model().names == {"TST": "Testland"}                              # the corridors now follow the new file
    assert [h["version"] for h in reference.history("border_atlas")] == [1]
    reference.save_upload("border_atlas", _atlas(), "again.geojson", "user:admin")
    reference.save_upload("border_atlas", _atlas(), "third.geojson", "user:admin")
    assert [h["version"] for h in reference.history("border_atlas")] == [3, 2]                # active + the one before it
    assert reference.restore("border_atlas", 2, "u").version == 2
    back = reference.restore("border_atlas", None, "u")
    assert back.source == "packaged" and back.sha256 == packaged.sha256
    assert "PAK" in reference.atlas_model().names
    with pytest.raises(KeyError):
        reference.restore("border_atlas", 1, "u")                                            # pruned


# ------------------------------------------------------------------------------------------------ the Data section: border and region analysis
def test_border_analysis_counts_targets_and_pictures_per_border(ops):
    host.ops_write(lambda c: c.execute("CREATE TABLE IF NOT EXISTS mosaics (mosaic_id BIGINT, location_id INTEGER, acquisition_date DATE)"))
    op = store.create_border("Analyse me", ["BTN"], 0, 0, 6, "u")
    store.run(op["operation_id"], max_targets=4, plan_only=False, logical_date=None, actor="u")
    ids = [r[0] for r in host.ops_read(lambda c: c.execute("SELECT location_id FROM fortress_operation_targets WHERE last_queued_at IS NOT NULL").fetchall())]
    from datetime import date as _d, timedelta as _t
    host.ops_write(lambda c: c.executemany("INSERT INTO mosaics VALUES (?, ?, ?)", [(1, ids[0], _d.today() - _t(days=2)), (2, ids[1], _d.today() - _t(days=30))]))
    result = store.border_analysis()
    btn = next(b for b in result["borders"] if b["code"] == "BTN")
    assert btn["planned_targets"] == op["targets_total"] and btn["scanned_targets"] == 4 and btn["with_pictures"] == 2 and btn["fresh_7d"] == 1
    assert btn["newest_picture"] == (_d.today() - _t(days=2)).isoformat()
    assert next(b for b in result["borders"] if b["code"] == "PAK")["planned_targets"] == 0
    assert result["operations"][0]["name"] == "Analyse me" and result["operations"][0]["with_pictures"] == 2


def test_places_in_a_region_and_manual_region_ingest(ops, monkeypatch):
    host.ops_write(lambda c: c.execute("CREATE TABLE IF NOT EXISTS mosaics (mosaic_id BIGINT, location_id INTEGER, acquisition_date DATE)"))
    host.ops_write(lambda c: services.upsert_scan_location(c, 1, "Inside", 31.5, 74.5, 3000.0, "core"))
    host.ops_write(lambda c: services.upsert_scan_location(c, 2, "Outside", 20.0, 80.0, 3000.0, "core"))
    found = store.places_in_region({"shape": "rectangle", "west": 74, "south": 31, "east": 75, "north": 32})
    assert [p["location_name"] for p in found["places"]] == ["Inside"] and found["counts"]["never"] == 1
    sent = {}
    monkeypatch.setattr(services, "ingest_locations", lambda ids, day, actor, scope: sent.update(ids=ids, scope=scope) or "check-1")
    assert store.ingest_region({"shape": "rectangle", "west": 74, "south": 31, "east": 75, "north": 32}, None, "u") == "check-1"
    assert sent == {"ids": [1], "scope": "Region (1 place)"}
    with pytest.raises(store.OperationError):
        store.ingest_region({"shape": "rectangle", "west": 10, "south": 10, "east": 11, "north": 11}, None, "u")
    monkeypatch.setattr(services, "ingest_locations", lambda *a: None)
    with pytest.raises(store.OperationError) as busy:
        store.ingest_region({"shape": "rectangle", "west": 74, "south": 31, "east": 75, "north": 32}, None, "u")
    assert busy.value.status == 409


def test_places_in_the_border_area_of_scanned_tiles(ops):
    from geoint.sdk import host as h
    from fortress.modules.medium_resolution.border_blocks.infrastructure import reference as ref
    from fortress.modules.medium_resolution.border_blocks.domain import tiles as t
    h.ops_write(lambda c: c.execute("CREATE TABLE IF NOT EXISTS mosaics (mosaic_id BIGINT, location_id INTEGER, acquisition_date DATE)"))
    geom = ref.atlas_model().lines["BTN"]
    lon, lat = (geom["coordinates"][0] if geom["type"] == "LineString" else geom["coordinates"][0][0])[:2]
    h.ops_write(lambda c: services.upsert_scan_location(c, 1, "On the border", lat, lon, 3000.0, "core"))
    h.ops_write(lambda c: services.upsert_scan_location(c, 2, "Far away", 12.0, 79.0, 3000.0, "core"))
    found = store.places_along_borders(["BTN"], 1, 1, 6)
    assert [p["location_name"] for p in found["places"]] == ["On the border"] and found["borders"] == ["BTN"] and found["targets"] > 0
    # the same area through an operation made for it
    op = store.create_border("Bhutan", ["BTN"], 1, 1, 6, "u")
    via_op = store.places_along_borders(None, 0, 0, 6, op["operation_id"])
    assert [p["location_name"] for p in via_op["places"]] == ["On the border"] and via_op["label"] == "Bhutan"
    with pytest.raises(store.OperationError):
        store.places_along_borders(["BTN"], 999, 1, 6)
    pred = store.create_predefined("List", [1], False, "u")
    with pytest.raises(store.OperationError):
        store.places_along_borders(None, 0, 0, 6, pred["operation_id"])


def test_operation_ingest_prefers_targets_without_pictures(ops, monkeypatch):
    host.ops_write(lambda c: c.execute("CREATE TABLE IF NOT EXISTS mosaics (mosaic_id BIGINT, location_id INTEGER, acquisition_date DATE)"))
    op = store.create_region("Pictures first", {"shape": "rectangle", "west": 74.0, "south": 31.0, "east": 74.2, "north": 31.2}, 6, "u")
    first_two = [r[0] for r in host.ops_read(lambda c: c.execute("SELECT location_id FROM fortress_operation_targets ORDER BY seq LIMIT 2").fetchall())]
    from datetime import date as _d
    host.ops_write(lambda c: c.executemany("INSERT INTO mosaics VALUES (?, ?, ?)", [(1, first_two[0], _d.today()), (2, first_two[1], _d.today())]))
    sent = {}
    monkeypatch.setattr(services, "ingest_locations", lambda ids, day, actor, scope: sent.update(ids=ids, scope=scope) or "c1")
    out = store.ingest_operation(op["operation_id"], None, 5, "u")
    assert out["targets"] == 5 and not (set(sent["ids"]) & set(first_two))                    # the two that already have pictures are left for later
    assert sent["scope"].startswith("Operation “Pictures first”")


# ------------------------------------------------------------------------------------------------ state-wise and point-to-point
def test_a_state_wise_plan_is_part_of_the_whole_border(ops):
    whole = store.public_plan(store.plan_border(["CHN"], 1, 1, 6))
    arunachal = store.public_plan(store.plan_border(["CHN"], 1, 1, 6, states=["Arunachal Pradesh"]))
    assert arunachal["states"] == ["ARUNACHAL PRADESH"] and arunachal["state_names"] == {"ARUNACHAL PRADESH": "Arunachal Pradesh"}
    assert 0 < arunachal["total"]["border_tiles"] < whole["total"]["border_tiles"] and 0 < arunachal["targets"] < whole["targets"]
    every = store.public_plan(store.plan_border(None, 1, 1, 6, states=["arunachal pradesh"]))                  # no country chosen: every border the state has
    assert every["codes"] == ["CHN", "BTN", "MMR"]
    two = store.public_plan(store.plan_border(["PAK"], 1, 1, 6, states=["Punjab", "Rajasthan"]))
    assert two["codes"] == ["PAK"] and two["states"] == ["PUNJAB", "RAJASTHAN"]


@pytest.mark.parametrize("kwargs,message", [
    ({"codes": ["PAK"], "states": ["Arunachal Pradesh"]}, "no border with Pakistan"),
    ({"codes": None, "states": ["Kerala"]}, "Only states that touch a land border"),
    ({"codes": None, "states": ["Punjab"], "segment": {"a": {"lat": 27.6, "lon": 91.8}, "b": {"lat": 28.2, "lon": 97.0}}}, "states or two points"),
    ({"codes": None, "segment": {"a": {"lat": 10, "lon": 78}, "b": {"lat": 11, "lon": 79}}}, "from the border"),
    ({"codes": None, "segment": {"a": {"lat": 27.6}, "b": {"lat": 28.2, "lon": 97.0}}}, "two points"),
])
def test_a_bad_scope_is_explained(ops, kwargs, message):
    with pytest.raises(store.OperationError, match=message):
        store.plan_border(kwargs.pop("codes"), 1, 1, 6, **kwargs)


def test_a_stretch_between_two_points_is_planned_and_created(ops):
    segment = {"a": {"lat": 27.6, "lon": 91.8}, "b": {"lat": 28.2, "lon": 97.0}}
    plan = store.public_plan(store.plan_border(None, 1, 1, 6, segment=segment))
    assert plan["codes"] == ["CHN"] and plan["segment"]["code"] == "CHN" and 900 < plan["segment"]["length_km"] < 1200
    assert 0 < plan["targets"] < store.public_plan(store.plan_border(["CHN"], 1, 1, 6))["targets"]
    op = store.create_border("Tawang to Kibithu", None, 1, 1, 6, "user:admin", segment=segment)
    assert op["targets_total"] == plan["targets"] and op["params"]["segment"]["code"] == "CHN" and "states" not in op["params"]
    assert _count("SELECT COUNT(*) FROM monitoring_locations WHERE source = 'border'") == 0                       # still nothing scanned or created


def test_a_state_operation_remembers_its_states_and_orders_targets_along_the_border(ops):
    op = store.create_border("Arunachal", ["CHN"], 1, 1, 6, "user:admin", states=["Arunachal Pradesh"])
    assert op["params"]["states"] == ["ARUNACHAL PRADESH"] and op["params"]["codes"] == ["CHN"]
    rows = host.ops_read(lambda c: c.execute("SELECT b.blk_x, b.blk_y FROM fortress_operation_targets t JOIN fortress_border_blocks b USING (location_id) WHERE t.operation_id = ? ORDER BY t.seq", [op["operation_id"]]).fetchall())
    hops = sum(max(abs(p[0] - q[0]), abs(p[1] - q[1])) for p, q in zip(rows, rows[1:]))
    assert hops < 3 * len(rows)                                                  # the next batch is the next stretch of border, not a latitude band
    widened = store.update(op["operation_id"], name=None, location_ids=None, add_points=None, remove_location_ids=None, actor="u",
                           border={"codes": ["CHN", "BTN"], "india_n": 1, "foreign_n": 1, "block_tiles": 6, "states": ["Arunachal Pradesh"]})
    assert widened["targets_total"] > op["targets_total"]
    whole = store.update(op["operation_id"], name=None, location_ids=None, add_points=None, remove_location_ids=None, actor="u",
                         border={"codes": ["CHN"], "india_n": 1, "foreign_n": 1, "block_tiles": 6})
    assert "states" not in whole["params"] and whole["targets_total"] > op["targets_total"]


def test_the_state_list_and_coverage_for_the_map(ops):
    listing = store.border_states()["states"]
    arunachal = next(s for s in listing if s["key"] == "ARUNACHAL PRADESH")
    assert arunachal["name"] == "Arunachal Pradesh" and {b["code"] for b in arunachal["borders"]} == {"CHN", "BTN", "MMR"}
    cov = store.coverage(None, 1, 1, states=["Arunachal Pradesh"])
    assert set(cov["runs"]) == {"CHN", "BTN", "MMR"} and cov["total"]["total_tiles"] > 0 and cov["states"] == ["ARUNACHAL PRADESH"]


def test_a_state_and_country_pair_is_exactly_that_border(ops):
    pair = store.public_plan(store.plan_border(None, 1, 1, 6, states=["Arunachal Pradesh:CHN"]))
    by_codes = store.public_plan(store.plan_border(["CHN"], 1, 1, 6, states=["Arunachal Pradesh"]))
    assert pair["codes"] == ["CHN"] and pair["states"] == ["ARUNACHAL PRADESH:CHN"] and pair["targets"] == by_codes["targets"] and pair["total"] == by_codes["total"]
    mixed = store.public_plan(store.plan_border(None, 1, 1, 6, states=["Arunachal Pradesh:CHN", "Sikkim:BTN"]))
    assert mixed["codes"] == ["CHN", "BTN"] and mixed["targets"] > pair["targets"]
    with pytest.raises(store.OperationError, match="Punjab has no border with China"):
        store.plan_border(None, 1, 1, 6, states=["Punjab:CHN"])


def test_the_map_gets_only_the_chosen_border_line(ops):
    whole = store.coverage(["CHN"], 1, 1)
    assert whole["lines"] is None                                              # a whole border: the map already holds every full line
    part = store.coverage(None, 1, 1, states=["Arunachal Pradesh:CHN"])
    feature = part["lines"]["features"][0]
    assert feature["properties"]["CODE"] == "CHN" and feature["geometry"]["type"] == "MultiLineString" and feature["geometry"]["coordinates"]
    assert sum(len(c) for c in feature["geometry"]["coordinates"]) < sum(len(c) for c in store.border_lines(["CHN"])["features"][0]["geometry"]["coordinates"])
    stretch = store.coverage(None, 1, 1, segment={"a": {"lat": 27.6, "lon": 91.8}, "b": {"lat": 28.2, "lon": 97.0}})
    assert stretch["lines"]["features"][0]["properties"]["CODE"] == "CHN" and stretch["segment"]["length_km"] > 900


def test_the_plan_says_how_much_ground_the_targets_cover(ops):
    plan = store.public_plan(store.plan_border(["BTN"], 1, 1, 6))
    assert plan["target_area_km2"] >= plan["total"]["area_km2"] > 0               # a target is a full square, so it covers at least the strip


# ------------------------------------------------------------------------------------------------ runs: own run row, manual dates, timings
def test_an_operation_run_never_replaces_the_daily_run_of_the_same_date(ops):
    host.ops_write(lambda c: services.upsert_scan_location(c, 1, "Alpha", 30.0, 78.0, 3000.0, "core"))
    day = date(2026, 11, 10)
    daily = pipeline.create_scan_run(day, force=True)
    host.ops_write(lambda c: c.execute("UPDATE monitoring_scan_runs SET status = 'completed' WHERE run_id = ?", [daily]))
    items_before = _count("SELECT COUNT(*) FROM monitoring_scan_items WHERE run_id = ?", daily)
    op = store.create_border("Sikkim Bhutan", None, 3, 3, 6, "user:admin", states=["Sikkim:BTN"])
    first = store.run(op["operation_id"], max_targets=2, plan_only=False, logical_date=None, actor="u", before_date=date(2026, 11, 9), after_date=day)
    host.ops_write(lambda c: c.execute("UPDATE monitoring_scan_runs SET status = 'completed' WHERE run_id = ?", [first["run_id"]]))
    second = store.run(op["operation_id"], max_targets=2, plan_only=False, logical_date=None, actor="u", before_date=date(2026, 11, 9), after_date=day)
    assert first["run_id"] not in (daily, second["run_id"]) and first["before_date"] == "2026-11-09" and first["after_date"] == "2026-11-10"
    assert _count("SELECT COUNT(*) FROM monitoring_scan_items WHERE run_id = ?", daily) == items_before          # the daily run is exactly as it was
    assert _count("SELECT COUNT(*) FROM monitoring_scan_items WHERE run_id = ?", first["run_id"]) == 2            # and the first batch keeps its items
    row = host.ops_read(lambda c: c.execute("SELECT compare_two_dates, requested_before_date, requested_after_date, config_id FROM monitoring_scan_runs WHERE run_id = ?", [first["run_id"]]).fetchone())
    assert row[0] is True and str(row[1]) == "2026-11-09" and str(row[2]) == "2026-11-10" and row[3].startswith("operation:")


@pytest.mark.parametrize("before,after,message", [(date(2026, 11, 10), date(2026, 11, 10), "earlier"), (date(2026, 11, 9), None, "both")])
def test_manual_dates_are_checked(ops, before, after, message):
    op = store.create_border("Sikkim Bhutan", None, 3, 3, 6, "user:admin", states=["Sikkim:BTN"])
    with pytest.raises(store.OperationError, match=message):
        store.run(op["operation_id"], max_targets=2, plan_only=False, logical_date=None, actor="u", before_date=before, after_date=after)


def test_stage_times_are_recorded_and_summed_per_place_and_stage(ops):
    import time
    host.ops_write(lambda c: services.upsert_scan_location(c, 7, "Alpha", 30.0, 78.0, 3000.0, "core"))
    run_id = pipeline.create_scan_run(date(2026, 11, 10), force=True)
    item = host.ops_read(lambda c: c.execute("SELECT item_id FROM monitoring_scan_items WHERE run_id = ?", [run_id]).fetchone())[0]
    pipeline._update_item(item, status="running", started_at_utc=pipeline.datetime.now(pipeline.timezone.utc).replace(tzinfo=None))
    for stage, message in (("searching", "Finding imagery"), ("downloading", "Acquiring after imagery for Alpha"), ("downloading", "Acquiring after imagery for Alpha"),
                           ("baseline", "Finding the previous image"), ("downloading", "Acquiring before imagery for Alpha"), ("change_detection", "Running model")):
        pipeline._set_item_progress(item, stage, 10, message)
        time.sleep(0.05)
    pipeline._update_item(item, status="completed", finished_at_utc=pipeline.datetime.now(pipeline.timezone.utc).replace(tzinfo=None))
    t = pipeline.run_timings(run_id)
    assert [s["stage"] for s in t["places"][0]["stages"]] == ["searching", "downloading_after", "baseline", "downloading_before", "change_detection"]    # a repeated stage is one row
    assert set(t["stages"]) == {"searching", "downloading_after", "baseline", "downloading_before", "change_detection"}
    assert all(v["seconds"] >= 0 for v in t["stages"].values()) and t["places"][0]["seconds"] is not None and t["places"][0]["finished_at_utc"]
    assert pipeline.run_timings("nope") is None


def test_a_missing_stage_log_table_can_never_break_a_scan_item(ops):
    host.ops_write(lambda c: services.upsert_scan_location(c, 9, "Alpha", 30.0, 78.0, 3000.0, "core"))
    run_id = pipeline.create_scan_run(date(2026, 11, 10), force=True)
    item = host.ops_read(lambda c: c.execute("SELECT item_id FROM monitoring_scan_items WHERE run_id = ?", [run_id]).fetchone())[0]
    host.ops_write(lambda c: c.execute("DROP TABLE monitoring_scan_stage_log"))
    pipeline._stage_log_ready = False
    pipeline._set_item_progress(item, "searching", 10, "Finding imagery")                          # a start-up race: the table is not there yet
    assert _count("SELECT COUNT(*) FROM monitoring_scan_stage_log WHERE item_id = ?", item) == 1       # it created the table and logged
    assert _count("SELECT stage FROM monitoring_scan_items WHERE item_id = ?", item) == "searching"
    host.ops_write(lambda c: c.execute("DROP TABLE monitoring_scan_stage_log"))
    pipeline._stage_log_ready = True
    pipeline._set_item_progress(item, "baseline", 20, "Finding the previous image")                # a logging failure is swallowed, progress is still saved
    assert _count("SELECT stage FROM monitoring_scan_items WHERE item_id = ?", item) == "baseline"
    assert pipeline.run_timings(run_id)["places"][0]["stages"] == []                                # and the report copes with a missing table


def test_a_run_that_was_running_at_a_restart_is_resumed_and_read_only_failures_are_retried(ops):
    for i in (21, 22, 23, 24):
        host.ops_write(lambda c, i=i: services.upsert_scan_location(c, i, f"Place {i}", 30.0 + i, 78.0, 3000.0, "core"))
    run_id = pipeline.create_scan_run(date(2026, 11, 11), force=True)
    items = [r[0] for r in host.ops_read(lambda c: c.execute("SELECT item_id FROM monitoring_scan_items WHERE run_id = ? ORDER BY item_id", [run_id]).fetchall())]
    host.ops_write(lambda c: c.execute("UPDATE monitoring_scan_runs SET status = 'running', worker_id = 'old-container' WHERE run_id = ?", [run_id]))
    host.ops_write(lambda c: c.execute("UPDATE monitoring_scan_items SET status = 'running', started_at_utc = now() WHERE item_id = ?", [items[0]]))          # a worker died holding this
    host.ops_write(lambda c: c.execute("UPDATE monitoring_scan_items SET status = 'failed', attempt_count = 166, error_code = 'OSError', error_message = ? WHERE item_id = ?",
                                       ["[Errno 30] Read-only file system: '/mnt/fortress-live-images/zoom_15/Place 22/2026-11-11'", items[1]]))
    host.ops_write(lambda c: c.execute("UPDATE monitoring_scan_items SET status = 'failed', attempt_count = 1, error_code = 'ValueError', error_message = 'bad AOI' WHERE item_id = ?", [items[2]]))
    host.ops_write(lambda c: c.execute("UPDATE monitoring_scan_items SET status = 'completed' WHERE item_id = ?", [items[3]]))
    pipeline._orphans_recovered = False
    assert pipeline._recover_orphaned_runs() == 1
    state = dict(host.ops_read(lambda c: c.execute("SELECT item_id, status FROM monitoring_scan_items WHERE run_id = ?", [run_id]).fetchall()))
    assert state[items[0]] == "queued" and state[items[1]] == "queued"              # the dead worker's place and the read-only failure are queued again
    assert state[items[2]] == "failed" and state[items[3]] == "completed"           # a real failure and a finished place are left alone
    assert _count("SELECT attempt_count FROM monitoring_scan_items WHERE item_id = ?", items[1]) == 0
    assert host.ops_read(lambda c: c.execute("SELECT status FROM monitoring_scan_runs WHERE run_id = ?", [run_id]).fetchone())[0] == "queued"      # so the scheduler picks it up
    assert pipeline._recover_orphaned_runs() == 0                                   # once per start: no restart loop


def test_a_run_with_e_mails_off_keeps_its_alerts_in_the_app_and_is_never_e_mailed_later(ops, monkeypatch):
    op = store.create_border("Sikkim Bhutan", None, 3, 3, 6, "user:admin", states=["Sikkim:BTN"])
    muted = store.run(op["operation_id"], max_targets=1, plan_only=False, logical_date=None, actor="u", before_date=date(2026, 11, 9), after_date=date(2026, 11, 10), email_alerts=False)
    assert muted["email_alerts"] is False and pipeline._run_sends_email(muted["run_id"]) is False
    host.ops_write(lambda c: c.execute("UPDATE monitoring_scan_runs SET status = 'completed' WHERE run_id = ?", [muted["run_id"]]))
    normal = store.run(op["operation_id"], max_targets=1, plan_only=False, logical_date=None, actor="u", before_date=date(2026, 11, 9), after_date=date(2026, 11, 10))
    assert pipeline._run_sends_email(normal["run_id"]) is True                                  # the default is unchanged
    sent = []
    monkeypatch.setattr(pipeline, "configured_alert_recipient_groups", lambda: (["team@example.org"], []))
    monkeypatch.setattr(pipeline, "create_fortress_alert_record", lambda **kw: (1, True))
    monkeypatch.setenv("GEOINT_SMTP_HOST", "smtp.invalid"); monkeypatch.setenv("GEOINT_SMTP_USERNAME", "x@y")
    monkeypatch.setattr(pipeline.smtplib, "SMTP", lambda *a, **k: sent.append(a) or (_ for _ in ()).throw(AssertionError("an e-mail was attempted")))
    host.ops_write(lambda c: services.upsert_scan_location(c, 31, "Alpha", 30.0, 78.0, 3000.0, "core"))
    host.ops_write(lambda c: c.execute("INSERT INTO monitoring_scan_runs (run_id, config_id, logical_local_date, status) VALUES ('r1', 'x', '2026-11-10', 'completed')"))
    cfg = {"alert_enabled": True, "min_changed_area_percent": 0, "min_changed_area_sq_m": 500}
    assert pipeline._send_fortress_alert("chg-1", 31, "Alpha", 6.0, 4000.0, 3, 60000.0, "2026-11-09", "2026-11-10", cfg, send_email=False) is True
    assert not sent                                                                              # nothing was e-mailed
    row = host.ops_read(lambda c: c.execute("SELECT email_sent, email_error FROM monitoring_alerts WHERE change_run_id = 'chg-1'").fetchone())
    assert row[0] is False and row[1] == pipeline.EMAIL_OFF                                      # the in-app alert exists, marked as e-mail off


def test_a_border_block_alert_reaches_the_bell_without_a_core_place_id(ops, monkeypatch, tmp_path):
    from geoint.modules.medium_resolution.alerts import evaluator as alerts
    monkeypatch.setattr(alerts, "ALERT_DB_PATH", str(tmp_path / "alerts.duckdb"), raising=False)
    monkeypatch.setattr(alerts, "_connect", lambda read_only=False: _bell(tmp_path))
    alert_id, inserted = alerts.create_fortress_alert_record(change_run_id="chg-b1", location_id=1_000_000_221, location_name="Border BTN B6 04079-02298", before_date="2026-11-09",
                                                             after_date="2026-11-10", total_area_sq_m=42e6, changed_area_sq_m=9000.0, changed_area_percent=0.02, deep_link="/?changeRun=chg-b1&location=1000000221")
    assert inserted and alert_id
    again = alerts.create_fortress_alert_record(change_run_id="chg-b1", location_id=1_000_000_221, location_name="Border BTN B6 04079-02298", before_date="2026-11-09",
                                                after_date="2026-11-10", total_area_sq_m=42e6, changed_area_sq_m=9000.0, changed_area_percent=0.02, deep_link="/?changeRun=chg-b1&location=1000000221")
    assert again == (alert_id, False)                                                            # idempotent
    conn = _bell(tmp_path)
    row = conn.execute("SELECT location_id, location_name, source, deep_link FROM alerts WHERE fortress_change_run_id = 'chg-b1'").fetchone()
    assert row[0] is None and row[1].startswith("Border BTN") and row[2] == "fortress" and "location=1000000221" in row[3]      # no core id; the block id is in the review link
    alerts.create_fortress_alert_record(change_run_id="chg-c1", location_id=12, location_name="Alpha", before_date=None, after_date=None, total_area_sq_m=1.0, changed_area_sq_m=600.0, changed_area_percent=1.0, deep_link="/x")
    assert conn.execute("SELECT location_id FROM alerts WHERE fortress_change_run_id = 'chg-c1'").fetchone()[0] == 12            # ordinary places keep theirs


def _bell(tmp_path):
    import duckdb
    from geoint.modules.medium_resolution.alerts import evaluator as alerts
    conn = duckdb.connect(str(tmp_path / "bell.duckdb"))
    alerts._ensure_alert_tables(conn)
    return conn


def test_the_canonical_copy_is_skipped_for_border_blocks():
    from geoint.platform import master_db

    class Cursor:
        def __init__(self, row): self.row = row
        def fetchone(self): return self.row

    row = ("chg", 1_000_000_221, None, None, "completed", "m", 0.5, 1.0, 1.0, 1.0, 1.0, 1, 0, 0, 0, "", "", "", "", None, None, None, None, None, None)
    class Conn:
        def execute(self, *a, **k): return Cursor(row)
    assert master_db._sync_canonical_change_run_cursor(Conn(), "chg") is False


def test_a_border_alert_is_named_for_its_operation_and_block_not_a_region(ops):
    op = store.create_border("Sikkim Bhutan", None, 3, 3, 6, "user:admin", states=["Sikkim:BTN"])
    run = store.run(op["operation_id"], max_targets=1, plan_only=False, logical_date=None, actor="u", before_date=date(2026, 11, 9), after_date=date(2026, 11, 10), email_alerts=False)
    border_id = host.ops_read(lambda c: c.execute("SELECT location_id FROM fortress_operation_targets WHERE operation_id = ? LIMIT 1", [op["operation_id"]]).fetchone())[0]
    assert pipeline._alert_name(run["run_id"], border_id, "Border BTN B6 04079-02298") == "Border scan · Sikkim Bhutan · 04079-02298"
    assert pipeline._alert_name(run["run_id"], 12, "Gangtok") == "Gangtok"                       # a monitored place keeps its own name


def test_the_bell_can_show_border_alerts_and_place_alerts_apart():
    from geoint.modules.medium_resolution.alerts import evaluator as alerts
    border, _ = alerts._build_filters(None, None, None, None, False, "border")
    places, _ = alerts._build_filters(None, None, None, None, False, "places")
    everything, _ = alerts._build_filters(None, None, None, None, False, None)
    assert "LIKE 'Border scan%'" in border and "NOT LIKE 'Border scan%'" in places and "Border scan" not in everything


def test_an_operation_lists_its_results_with_a_review_link(ops):
    op = store.create_border("Sikkim Bhutan", None, 3, 3, 6, "user:admin", states=["Sikkim:BTN"])
    nothing = store.results(op["operation_id"])
    assert nothing["targets"] == 16 and nothing["with_results"] == 0 and all(i["review_link"] is None for i in nothing["items"])
    first = host.ops_read(lambda c: c.execute("SELECT location_id, label FROM fortress_operation_targets WHERE operation_id = ? ORDER BY seq LIMIT 1", [op["operation_id"]]).fetchone())
    host.ops_write(lambda c: c.execute(
        """INSERT INTO monitoring_change_runs (change_run_id, location_id, aoi_id, after_imagery_run_id, before_date, after_date, status, model, total_area_sq_m, valid_area_sq_m,
                  changed_area_sq_m, changed_area_percent, changed_feature_count, cloud_before_percent, cloud_after_percent, finished_at_utc)
           VALUES ('chg-9', ?, 'aoi', 'img', '2026-11-09', '2026-11-10', 'completed', 'mccanet', 42000000, 30000000, 9000, 0.03, 4, 3.0, 5.0, now())""", [first[0]]))
    got = store.results(op["operation_id"])
    row = next(i for i in got["items"] if i["location_id"] == first[0])
    assert got["with_results"] == 1 and row["changed_m2"] == 9000 and row["features"] == 4 and row["cloud_after_percent"] == 5.0
    assert row["review_link"].startswith("/?changeRun=chg-9&location=") and "beforeDate=2026-11-09" in row["review_link"] and "afterDate=2026-11-10" in row["review_link"]


def _sikkim_run(email=True):
    op = store.create_border("Sikkim Bhutan", None, 3, 3, 6, "user:admin", states=["Sikkim:BTN"])
    run = store.run(op["operation_id"], max_targets=500, plan_only=False, logical_date=None, actor="u", before_date=date(2026, 11, 9), after_date=date(2026, 11, 10), email_alerts=email)
    return op, run["run_id"]


def test_a_border_scan_downloads_exactly_the_corridor_tiles_and_no_others(ops):
    op, run_id = _sikkim_run()
    assert op["params"]["exact_tiles"] == 239                                                         # 45 border + 103 India-side + 91 other-side
    ids = [r[0] for r in host.ops_read(lambda c: c.execute("SELECT location_id FROM fortress_operation_targets WHERE operation_id = ?", [op["operation_id"]]).fetchall())]
    assert len(ids) == 16
    every = []
    for location_id in ids:
        exact = pipeline._border_block_tiles(location_id, run_id)
        square = pipeline._border_block_tiles(location_id)                                           # no run: the whole 6 x 6 square, as before
        assert len(square) == 36 and set(exact) <= set(square) and 0 < len(exact) <= 36
        every += exact
    assert len(every) == 239 and len(set(every)) == 239                                                # each corridor tile once: none missing, none twice, none extra


def test_an_older_border_operation_gets_its_exact_tiles_when_it_is_run(ops):
    op = store.create_border("Sikkim Bhutan", None, 3, 3, 6, "user:admin", states=["Sikkim:BTN"])
    host.ops_write(lambda c: c.execute("DELETE FROM fortress_operation_tile_runs"))                   # as an operation made before tiles were stored
    store.run(op["operation_id"], max_targets=500, plan_only=False, logical_date=None, actor="u", before_date=date(2026, 11, 9), after_date=date(2026, 11, 10))
    assert _count("SELECT COALESCE(SUM(x_last - x_first + 1), 0) FROM fortress_operation_tile_runs WHERE operation_id = ?", op["operation_id"]) == 239


def test_deleting_an_operation_removes_its_tiles_and_border_blocks_never_become_places(ops):
    op, _ = _sikkim_run()
    assert _count("SELECT COUNT(*) FROM fortress_operation_tile_runs") > 0
    from fortress.api import routes as fortress_api
    assert all(location["source"] != "border" for location in fortress_api._locations_payload(active_only=False)) if hasattr(fortress_api, "_locations_payload") else True
    store.delete(op["operation_id"], "u")
    assert _count("SELECT COUNT(*) FROM fortress_operation_tile_runs") == 0


def _fake_alerts(op_id, run_id, count):
    ids = [r[0] for r in host.ops_read(lambda c: c.execute("SELECT location_id FROM fortress_operation_targets WHERE operation_id = ? ORDER BY seq LIMIT ?", [op_id, count]).fetchall())]
    for n, location_id in enumerate(ids):
        host.ops_write(lambda c, n=n, location_id=location_id: (
            c.execute("""INSERT INTO monitoring_change_runs (change_run_id, location_id, aoi_id, after_imagery_run_id, before_date, after_date, status, model, total_area_sq_m, valid_area_sq_m,
                              changed_area_sq_m, changed_area_percent, changed_feature_count, finished_at_utc)
                         VALUES (?, ?, 'aoi', 'img', '2026-11-09', '2026-11-10', 'completed', 'mccanet', 42000000, 30000000, ?, 0.1, 3, now())""", [f"chg-{n}", location_id, 1000 * (n + 1)]),
            c.execute("UPDATE monitoring_scan_items SET status = 'completed', change_run_id = ? WHERE run_id = ? AND location_id = ?", [f"chg-{n}", run_id, location_id]),
            c.execute("""INSERT INTO monitoring_alerts (alert_id, change_run_id, location_id, severity, rule_version, deep_link, email_to, created_at, email_error)
                         VALUES (?, ?, ?, 'minor', 'v1', ?, '', now(), 'in_run_summary')""", [f"al-{n}", f"chg-{n}", location_id, f"/?changeRun=chg-{n}&location={location_id}"])))


def test_a_scan_sends_one_summary_email_for_all_its_alerts(ops, monkeypatch):
    op, run_id = _sikkim_run()
    _fake_alerts(op["operation_id"], run_id, 5)
    sent = []
    monkeypatch.setenv("GEOINT_SMTP_HOST", "smtp.test")
    monkeypatch.setenv("GEOINT_SMTP_USERNAME", "alerts@test")
    monkeypatch.setattr(pipeline, "configured_alert_recipient_groups", lambda: (["to@test"], ["cc@test"]))
    monkeypatch.setattr(pipeline, "_smtp_send", lambda message: sent.append(message))
    result = pipeline.send_run_summary_email(run_id)
    assert result == {"sent": True, "alerts": 5, "recipients": 2} and len(sent) == 1                  # five blocks, ONE message
    body = sent[0].get_body(("plain",)).get_content()
    assert "Scan: Sikkim Bhutan" in body and "Blocks with an alert: 5" in body and "Compared: 09-11-2026 → 10-11-2026" in body
    assert sum(1 for line in body.splitlines() if line.startswith("- Border scan · Sikkim Bhutan ·")) == 5        # one row per block, largest change first
    assert _count("SELECT COUNT(*) FROM monitoring_alerts WHERE email_sent = true AND email_error IS NULL") == 5
    assert pipeline.send_run_summary_email(run_id) == {"sent": False, "reason": "nothing_to_report"} and len(sent) == 1   # never mailed twice


def test_a_failed_summary_is_not_resent_block_by_block(ops, monkeypatch):
    op, run_id = _sikkim_run()
    _fake_alerts(op["operation_id"], run_id, 3)
    monkeypatch.setenv("GEOINT_SMTP_HOST", "smtp.test")
    monkeypatch.setenv("GEOINT_SMTP_USERNAME", "alerts@test")
    monkeypatch.setattr(pipeline, "configured_alert_recipient_groups", lambda: (["to@test"], []))
    def boom(message):
        raise OSError("relay down")
    monkeypatch.setattr(pipeline, "_smtp_send", boom)
    assert pipeline.send_run_summary_email(run_id)["sent"] is False
    assert _count("SELECT COUNT(*) FROM monitoring_alerts WHERE email_error = 'summary_OSError'") == 3
    monkeypatch.setattr(pipeline, "_send_fortress_alert", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not mail one by one")))
    assert pipeline.retry_unsent_fortress_alerts(run_id) == []                                          # the per-block retry leaves them for the summary
    sent = []
    monkeypatch.setattr(pipeline, "_smtp_send", lambda m: sent.append(m))
    assert pipeline.send_run_summary_email(run_id)["sent"] is True and len(sent) == 1                    # sending the summary again works


def test_a_border_block_picture_is_never_registered_as_a_place_in_the_shared_catalog(ops, monkeypatch, tmp_path):
    op, run_id = _sikkim_run()
    location_id = host.ops_read(lambda c: c.execute("SELECT location_id FROM fortress_operation_targets WHERE operation_id = ? ORDER BY seq LIMIT 1", [op["operation_id"]]).fetchone())[0]
    item = {"item_id": host.ops_read(lambda c: c.execute("SELECT item_id FROM monitoring_scan_items WHERE run_id = ? AND location_id = ?", [run_id, location_id]).fetchone())[0], "run_id": run_id, "location_id": location_id}
    aoi = host.ops_read(lambda c: c.execute("SELECT aoi_id, center_lat, center_lon, radius_m FROM monitoring_location_aois WHERE location_id = ?", [location_id]).fetchone())
    location = {"location_id": location_id, "location_key": f"k{location_id}", "location_name": "Border BTN B6 04079-02298", "aoi_id": aoi[0], "center_lat": aoi[1], "center_lon": aoi[2], "radius_m": aoi[3]}
    monkeypatch.setenv("FORTRESS_PLANET_API_KEY", "key")
    (tmp_path / "border").mkdir(exist_ok=True)
    monkeypatch.setenv("FORTRESS_BORDER_IMAGE_ROOT", str(tmp_path / "border"))
    asked = {}

    def fake_download(**kw):
        asked["tiles"] = kw["tiles_override"]
        return {"acquisition_date": "2026-11-08", "selected_scene_ids": [], "tile_count": 1, "completed_tile_count": 1, "failed_tile_count": 0, "cloud_percent": 0.0,
                "coverage_percent": 100.0, "artifact_root": str(tmp_path), "manifest_path": "", "tile_results": []}

    registered = []
    monkeypatch.setattr(pipeline, "download_scene", fake_download)
    monkeypatch.setattr(pipeline, "register_live_mosaic", lambda **kw: registered.append(kw) or 7)
    got = pipeline._acquire_requested_imagery(item, {"planet_zoom_level": 15, "max_scene_cloud_percent": 100, "min_tile_coverage_percent": 0}, location, date(2026, 11, 8), "after")
    assert got is not None and got.get("mosaic_id") is None and registered == []                      # not a place: nothing goes to the shared catalog
    assert 0 < len(asked["tiles"]) <= 36 and asked["tiles"] == pipeline._border_block_tiles(location_id, run_id)    # and only the corridor tiles were asked for
    assert _count("SELECT COUNT(*) FROM monitoring_imagery_runs WHERE location_id = ? AND mosaic_id IS NOT NULL", location_id) == 0


def _finish(run_id):
    host.ops_write(lambda c: c.execute("UPDATE monitoring_scan_runs SET status = 'completed' WHERE run_id = ?", [run_id]))


def _imagery(item_location, run_id, root, date_text):
    item = host.ops_read(lambda c: c.execute("SELECT item_id FROM monitoring_scan_items WHERE run_id = ? AND location_id = ?", [run_id, item_location]).fetchone())[0]
    img = f"img-{item_location}-{date_text}"
    host.ops_write(lambda c: c.execute(
        """INSERT INTO monitoring_imagery_runs (imagery_run_id, scan_item_id, location_id, aoi_id, provider, requested_date, acquisition_date, status, zoom_level, artifact_root, manifest_path, created_at)
           VALUES (?, ?, ?, 'aoi', 'planet', ?, ?, 'completed', 15, ?, '', now())""", [img, item, item_location, date_text, date_text, str(root)]))
    return img


def test_deleting_the_results_of_an_operation_removes_runs_alerts_and_pictures_but_keeps_the_operation(ops, monkeypatch, tmp_path):
    (tmp_path / "border").mkdir(exist_ok=True)
    monkeypatch.setenv("FORTRESS_BORDER_IMAGE_ROOT", str(tmp_path / "border"))
    op, run_id = _sikkim_run()
    _fake_alerts(op["operation_id"], run_id, 3)
    first = host.ops_read(lambda c: c.execute("SELECT location_id FROM fortress_operation_targets WHERE operation_id = ? ORDER BY seq LIMIT 1", [op["operation_id"]]).fetchone())[0]
    folder = tmp_path / "border" / "zoom_15" / "Block A" / "2026-11-05"
    (folder.parent / "mosaics").mkdir(parents=True)
    folder.mkdir()
    (folder / "tile.png").write_bytes(b"x")
    (folder.parent / "mosaics" / "mosaic_2026-11-05_zoom15.png").write_bytes(b"x")
    (folder.parent / "mosaics" / "mosaic_2026-11-05_zoom15.pgw").write_text("1\n")
    _imagery(first, run_id, folder, "2026-11-05")
    _finish(run_id)
    result = store.purge_results(op["operation_id"], "u")
    assert (result["runs"], result["change_results"], result["alerts"], result["imagery"]) == (1, 3, 3, 1) and result["files_removed"] == 3
    for table in ("monitoring_scan_runs", "monitoring_scan_items", "monitoring_change_runs", "monitoring_alerts", "monitoring_imagery_runs", "monitoring_scan_stage_log"):
        assert _count(f"SELECT COUNT(*) FROM {table}") == 0, table
    assert not folder.exists() and not (folder.parent / "mosaics" / "mosaic_2026-11-05_zoom15.png").exists() and not (folder.parent / "mosaics" / "mosaic_2026-11-05_zoom15.pgw").exists()
    assert store.get(op["operation_id"])["targets_total"] == 16 and store.get(op["operation_id"])["targets_scanned"] == 0         # the operation stays, as never run
    assert store.purge_results(op["operation_id"], "u")["runs"] == 0                                                                # nothing left: a second call is harmless


def test_results_of_an_operation_that_was_deleted_earlier_can_still_be_removed(ops):
    op, run_id = _sikkim_run()
    _fake_alerts(op["operation_id"], run_id, 2)
    _finish(run_id)
    store.delete(op["operation_id"], "u")
    assert _count("SELECT COUNT(*) FROM monitoring_alerts") == 2                                  # deleting the operation keeps its history
    assert store.purge_results(op["operation_id"], "u")["alerts"] == 2 and _count("SELECT COUNT(*) FROM monitoring_alerts") == 0


def test_a_picture_that_a_remaining_result_uses_is_kept_with_its_files(ops, monkeypatch, tmp_path):
    (tmp_path / "border").mkdir(exist_ok=True)
    monkeypatch.setenv("FORTRESS_BORDER_IMAGE_ROOT", str(tmp_path / "border"))
    op, run_id = _sikkim_run()
    first = host.ops_read(lambda c: c.execute("SELECT location_id FROM fortress_operation_targets WHERE operation_id = ? ORDER BY seq LIMIT 1", [op["operation_id"]]).fetchone())[0]
    folder = tmp_path / "border" / "zoom_15" / "Block A" / "2026-11-05"
    folder.mkdir(parents=True)
    (folder / "tile.png").write_bytes(b"x")
    img = _imagery(first, run_id, folder, "2026-11-05")
    host.ops_write(lambda c: c.execute(              # a result of ANOTHER scan that reused this picture as its before picture
        """INSERT INTO monitoring_change_runs (change_run_id, scan_item_id, location_id, aoi_id, before_imagery_run_id, after_imagery_run_id, before_date, after_date, status, model)
           VALUES ('other', NULL, ?, 'aoi', ?, 'other-after', '2026-11-05', '2026-11-06', 'completed', 'mccanet')""", [first, img]))
    _finish(run_id)
    result = store.purge_results(op["operation_id"], "u")
    assert result["imagery"] == 0 and result["kept_imagery"] == 1 and (folder / "tile.png").exists()
    assert _count("SELECT COUNT(*) FROM monitoring_imagery_runs WHERE imagery_run_id = ?", img) == 1 and _count("SELECT COUNT(*) FROM monitoring_change_runs WHERE change_run_id = 'other'") == 1


def test_results_are_not_deleted_while_a_scan_is_queued_or_running(ops):
    op, run_id = _sikkim_run()                                                                  # queued
    with pytest.raises(store.OperationError) as caught:
        store.purge_results(op["operation_id"], "u")
    assert caught.value.status == 409 and _count("SELECT COUNT(*) FROM monitoring_scan_runs") == 1


def test_all_tile_records_of_a_picture_are_saved_in_one_batch(ops, monkeypatch, tmp_path):
    op, run_id = _sikkim_run()
    location_id = host.ops_read(lambda c: c.execute("SELECT location_id FROM fortress_operation_targets WHERE operation_id = ? ORDER BY seq LIMIT 1", [op["operation_id"]]).fetchone())[0]
    item = {"item_id": host.ops_read(lambda c: c.execute("SELECT item_id FROM monitoring_scan_items WHERE run_id = ? AND location_id = ?", [run_id, location_id]).fetchone())[0], "run_id": run_id, "location_id": location_id}
    aoi = host.ops_read(lambda c: c.execute("SELECT aoi_id, center_lat, center_lon, radius_m FROM monitoring_location_aois WHERE location_id = ?", [location_id]).fetchone())
    location = {"location_id": location_id, "location_key": f"k{location_id}", "location_name": "Border BTN B6 x", "aoi_id": aoi[0], "center_lat": aoi[1], "center_lon": aoi[2], "radius_m": aoi[3]}
    monkeypatch.setenv("FORTRESS_PLANET_API_KEY", "key")
    (tmp_path / "border").mkdir(exist_ok=True)
    monkeypatch.setenv("FORTRESS_BORDER_IMAGE_ROOT", str(tmp_path / "border"))
    tiles = [{"z": 15, "x": 100 + n, "y": 200, "scene_id": "s", "acquired": None, "cloud_percent": 1.0, "coverage_percent": 100.0, "status": "downloaded", "file": f"/f/{n}.png", "sha256": "h", "http_status": 200} for n in range(40)]
    monkeypatch.setattr(pipeline, "download_scene", lambda **kw: {"acquisition_date": "2026-11-06", "selected_scene_ids": ["s"], "tile_count": 40, "completed_tile_count": 40, "failed_tile_count": 0, "cloud_percent": 1.0,
                                                                  "coverage_percent": 100.0, "artifact_root": str(tmp_path), "manifest_path": "", "tile_results": tiles})
    got = pipeline._acquire_requested_imagery(item, {"planet_zoom_level": 15, "max_scene_cloud_percent": 100, "min_tile_coverage_percent": 0}, location, date(2026, 11, 6), "after")
    assert got is not None and _count("SELECT COUNT(*) FROM monitoring_imagery_tiles WHERE imagery_run_id = ?", got["imagery_run_id"]) == 40


def _cloud_output(tmp_path, sizes=(40, 40)):
    """An output folder as the model writes it: cloud outlines (geojson) and masks (png, transparent where there is no picture)."""
    import numpy as np
    from PIL import Image

    root = tmp_path / "out"
    (root / "geojson").mkdir(parents=True)
    (root / "cloud").mkdir()
    ring = [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]
    features = [{"type": "Feature", "geometry": {"type": "Polygon", "coordinates": ring}, "properties": {"cloud_side": side, "feature": f"cloud_{side}"}} for side in ("before", "after", "after")]
    (root / "geojson" / "loc_2026-11-10_2026-11-11_mccanet_cloud.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": features}))
    h, w = sizes
    for side, cloud_cols in (("before", 5), ("after", 10), ("union", 12)):          # a 40 x 40 canvas, picture only in the left half (20 columns)
        img = np.zeros((h, w, 4), np.uint8)
        img[:, :20, 3] = 255                                                          # footprint: 20 of 40 columns
        img[:, :cloud_cols, :3] = (0, 170, 255)                                       # cloud: the first columns of the picture
        Image.fromarray(img, "RGBA").save(root / "cloud" / f"loc_2026-11-10_2026-11-11_mccanet_cloud_{side}.png")
    return root


def test_cloud_percentages_are_measured_on_the_picture_not_the_empty_canvas(tmp_path):
    from geoint.modules.imagery.cloud_store import nas as cloud_store

    root = _cloud_output(tmp_path)
    # the picture is half of the canvas: 5 of its 20 columns are cloud = 25 %, not 5/40 = 12.5 %
    assert cloud_store.percentages_from_masks(root) == {"before": 25.0, "after": 50.0, "union": 60.0}
    assert cloud_store.percentages_from_masks(tmp_path / "nothing") is None


def test_the_model_counts_cloud_against_the_area_that_has_a_picture():
    import numpy as np

    pytest.importorskip("torch")
    from geoint.modules.medium_resolution.change_detection.gpu.runner import _within_valid

    mask = np.zeros((10, 10), np.uint8); mask[:, :4] = 255                                  # cloud in 4 columns
    valid = np.zeros((10, 10), bool); valid[:, :5] = True                                    # picture in 5 columns
    result = _within_valid({"mask": mask, "cloud_pixels": 40, "total_pixels": 100, "cloud_pct": 40.0}, valid)
    assert (result["cloud_pixels"], result["total_pixels"], result["cloud_pct"]) == (40, 50, 80.0)
    mask[:, 7:] = 255                                                                        # cloud where there is no picture does not count
    assert _within_valid({"mask": mask, "cloud_pixels": 70, "total_pixels": 100, "cloud_pct": 70.0}, valid)["cloud_pixels"] == 40
    untouched = {"mask": mask, "cloud_pixels": 70, "total_pixels": 100, "cloud_pct": 70.0}
    assert _within_valid(untouched, None) is untouched                                       # no mask of the picture: as before


def test_a_border_result_keeps_its_cloud_outlines_and_the_review_draws_them(ops, tmp_path):
    from geoint.modules.imagery.cloud_store import nas as cloud_store
    from fortress.modules.medium_resolution.change_detection.review import workflow as review

    op, run_id = _sikkim_run()
    _fake_alerts(op["operation_id"], run_id, 1)
    root = _cloud_output(tmp_path)
    host.ops_write(lambda c: c.execute("UPDATE monitoring_change_runs SET output_root = ?, cloud_before_percent = 5.0, cloud_after_percent = 10.0 WHERE change_run_id = 'chg-0'", [str(root)]))
    manifest = host.ops_read(lambda c: review._run_manifest(c, "chg-0"))
    assert manifest["cloud"]["state"] == "not_stored"                                         # the symptom: a percentage but no outline
    assert cloud_store.store_for_run("chg-0", str(root), scenario="one_cloudy", quality="good") is True
    manifest = host.ops_read(lambda c: review._run_manifest(c, "chg-0"))
    cloud = manifest["cloud"]
    assert cloud["state"] == "found" and len(cloud["before"]["features"]) == 1 and len(cloud["after"]["features"]) == 2 and cloud["scenario"] == "one_cloudy"
    import shutil

    shutil.rmtree(root)                                                                        # the temporary output folder is removed after 48 hours
    assert host.ops_read(lambda c: review._run_manifest(c, "chg-0"))["cloud"]["state"] == "found"        # the outlines are in the database


def test_results_made_before_get_their_outlines_and_corrected_percentages_once(ops, tmp_path):
    from geoint.modules.imagery.cloud_store import nas as cloud_store

    op, run_id = _sikkim_run()
    _fake_alerts(op["operation_id"], run_id, 2)
    root = _cloud_output(tmp_path)
    host.ops_write(lambda c: (c.execute("UPDATE monitoring_change_runs SET output_root = ?, cloud_before_percent = 12.5, cloud_after_percent = 25.0 WHERE change_run_id = 'chg-0'", [str(root)]),
                              c.execute("UPDATE monitoring_change_runs SET output_root = ? WHERE change_run_id = 'chg-1'", [str(tmp_path / "gone")])))
    assert cloud_store.backfill_border_clouds() == {"stored": 1, "missing_files": 1}          # the second one's folder no longer exists
    row = host.ops_read(lambda c: c.execute("SELECT cloud_before_percent, cloud_after_percent, cloud_union_percent FROM monitoring_change_runs WHERE change_run_id = 'chg-0'").fetchone())
    assert tuple(row) == (25.0, 50.0, 60.0)                                                    # was 12.5 / 25.0: measured on the whole canvas
    assert cloud_store.backfill_border_clouds() == {"stored": 0, "missing_files": 1}          # done once; nothing is redone


def test_deleting_a_daily_scan_run_also_removes_its_copies_in_the_catalog_and_main_results_tables(ops, monkeypatch, tmp_path):
    (tmp_path / "border").mkdir(exist_ok=True)
    monkeypatch.setenv("FORTRESS_BORDER_IMAGE_ROOT", str(tmp_path / "border"))
    _seed_location(1, "Alpha")
    _seed_location(2, "Bravo")
    host.ops_write(lambda c: [c.execute(s) for s in (
        "CREATE TABLE IF NOT EXISTS catalog_mosaics (mosaic_id BIGINT PRIMARY KEY, location_id INTEGER, imagery_run_id VARCHAR)",
        "CREATE TABLE IF NOT EXISTS catalog_changes (change_id VARCHAR PRIMARY KEY, location_id INTEGER)",
        "CREATE TABLE IF NOT EXISTS change_runs (change_id VARCHAR PRIMARY KEY, location_id INTEGER)",
        "CREATE TABLE IF NOT EXISTS change_features (feature_id VARCHAR PRIMARY KEY, change_id VARCHAR)")])
    today = pipeline.create_scan_run(date(2026, 11, 12), force=True)
    yesterday = pipeline.create_scan_run(date(2026, 11, 11), force=True)
    items = {r[0]: r[1] for r in host.ops_read(lambda c: c.execute("SELECT location_id, item_id FROM monitoring_scan_items WHERE run_id = ?", [today]).fetchall())}
    old_items = {r[0]: r[1] for r in host.ops_read(lambda c: c.execute("SELECT location_id, item_id FROM monitoring_scan_items WHERE run_id = ?", [yesterday]).fetchall())}
    folder = tmp_path / "border" / "zoom_15" / "Alpha" / "2026-11-12"
    (folder.parent / "mosaics").mkdir(parents=True)
    folder.mkdir()
    (folder / "t.png").write_bytes(b"x")
    (folder.parent / "mosaics" / "mosaic_2026-11-12_zoom15.png").write_bytes(b"x")
    host.ops_write(lambda c: (
        c.execute("""INSERT INTO monitoring_imagery_runs (imagery_run_id, scan_item_id, location_id, aoi_id, provider, requested_date, acquisition_date, status, zoom_level, artifact_root, manifest_path, mosaic_id, created_at)
                     VALUES ('img-today', ?, 1, 'aoi', 'planet', '2026-11-12', '2026-11-12', 'completed', 15, ?, '', -7, now()),
                            ('img-yday', ?, 2, 'aoi', 'planet', '2026-11-11', '2026-11-11', 'completed', 15, '', '', -8, now())""", [items[1], str(folder), old_items[2]]),
        c.execute("INSERT INTO catalog_mosaics VALUES (-7, 1, 'img-today'), (-8, 2, 'img-yday')"),
        c.execute("""INSERT INTO monitoring_change_runs (change_run_id, scan_item_id, location_id, aoi_id, before_imagery_run_id, after_imagery_run_id, before_date, after_date, status, model)
                     VALUES ('chg-today', ?, 1, 'aoi', 'img-yday', 'img-today', '2026-11-11', '2026-11-12', 'completed', 'mccanet'),
                            ('chg-old', ?, 2, 'aoi', 'x', 'img-yday', '2026-11-10', '2026-11-11', 'completed', 'mccanet')""", [items[1], old_items[2]]),
        c.execute("UPDATE monitoring_scan_items SET change_run_id = 'chg-today' WHERE item_id = ?", [items[1]]),
        c.execute("UPDATE monitoring_scan_items SET change_run_id = 'chg-old' WHERE item_id = ?", [old_items[2]]),
        c.execute("INSERT INTO monitoring_alerts (alert_id, change_run_id, location_id, severity, rule_version, deep_link, email_to, created_at) VALUES ('al-today', 'chg-today', 1, 'minor', 'v1', '/', '', now()), ('al-old', 'chg-old', 2, 'minor', 'v1', '/', '', now())"),
        c.execute("INSERT INTO catalog_changes VALUES ('chg-today', 1), ('chg-old', 2)"),
        c.execute("INSERT INTO change_runs VALUES ('chg-today', 1), ('chg-old', 2)"),
        c.execute("INSERT INTO change_features VALUES ('f1', 'chg-today'), ('f2', 'chg-old')")))
    _finish(today)
    _finish(yesterday)
    result = store.purge_scan_run(today, "u")
    assert (result["runs"], result["change_results"], result["alerts"], result["imagery"]) == (1, 1, 1, 1) and result["files_removed"] == 2
    assert _count("SELECT COUNT(*) FROM monitoring_scan_runs WHERE run_id = ?", today) == 0 and _count("SELECT COUNT(*) FROM monitoring_scan_items WHERE run_id = ?", today) == 0
    for table, key in (("catalog_mosaics", "mosaic_id = -7"), ("catalog_changes", "change_id = 'chg-today'"), ("change_runs", "change_id = 'chg-today'"), ("change_features", "change_id = 'chg-today'"),
                       ("monitoring_alerts", "alert_id = 'al-today'"), ("monitoring_change_runs", "change_run_id = 'chg-today'"), ("monitoring_imagery_runs", "imagery_run_id = 'img-today'")):
        assert _count(f"SELECT COUNT(*) FROM {table} WHERE {key}") == 0, table
    # yesterday's scan is not touched in any table, even though today's result used its picture as the before picture
    for table, key in (("catalog_mosaics", "mosaic_id = -8"), ("catalog_changes", "change_id = 'chg-old'"), ("change_runs", "change_id = 'chg-old'"), ("change_features", "change_id = 'chg-old'"),
                       ("monitoring_alerts", "alert_id = 'al-old'"), ("monitoring_change_runs", "change_run_id = 'chg-old'"), ("monitoring_imagery_runs", "imagery_run_id = 'img-yday'"), ("monitoring_scan_runs", f"run_id = '{yesterday}'")):
        assert _count(f"SELECT COUNT(*) FROM {table} WHERE {key}") == 1, table
    assert not folder.exists() and not (folder.parent / "mosaics" / "mosaic_2026-11-12_zoom15.png").exists()
    with pytest.raises(store.OperationError) as caught:
        store.purge_scan_run("no-such-run", "u")
    assert caught.value.status == 404


def test_a_place_added_on_screen_stays_visible_in_the_timeline_after_its_only_picture_is_deleted(ops):
    from fortress.modules.imagery.retention.application import purge

    host.ops_write(lambda c: [c.execute(s) for s in (
        "CREATE TABLE IF NOT EXISTS catalog_locations (location_id INTEGER PRIMARY KEY, location_name VARCHAR, source VARCHAR)",
        "CREATE TABLE IF NOT EXISTS catalog_mosaics (mosaic_id BIGINT PRIMARY KEY, location_id INTEGER, imagery_run_id VARCHAR)",
        "CREATE TABLE IF NOT EXISTS catalog_changes (change_id VARCHAR PRIMARY KEY, location_id INTEGER)")])
    host.ops_write(lambda c: services.upsert_scan_location(c, 7, "Screen place", 30.0, 78.0, 3000.0, "ui"))
    host.ops_write(lambda c: services.upsert_scan_location(c, 8, "Imported place", 31.0, 78.0, 3000.0, "core"))
    host.ops_write(lambda c: services.upsert_scan_location(c, 9, "Screen place with a picture", 32.0, 78.0, 3000.0, "ui"))
    host.ops_write(lambda c: (
        c.execute("INSERT INTO catalog_locations VALUES (7, 'Screen place', 'mixed'), (8, 'Imported place', 'mixed'), (9, 'Screen place with a picture', 'mixed')"),
        c.execute("INSERT INTO catalog_mosaics VALUES (-1, 9, 'x')")))
    host.ops_write(purge.restore_ui_places)
    rows = dict(host.ops_read(lambda c: c.execute("SELECT location_id, source FROM catalog_locations").fetchall()))
    assert rows == {7: "ui", 8: "mixed", 9: "mixed"}            # only the screen-added place without a picture goes back to "ui"
    host.ops_write(purge.restore_ui_places)                       # idempotent
    assert dict(host.ops_read(lambda c: c.execute("SELECT location_id, source FROM catalog_locations").fetchall())) == rows
