"""A border block is downloaded as exactly its own tiles, saved in a writable folder, stitched with a PGW that registers it to the block."""
from __future__ import annotations

import os
import stat

import numpy as np
import pytest
from PIL import Image

from geoint.modules.medium_resolution.change_detection.engine import alignment as geo_alignment; from geoint.modules.medium_resolution.change_detection.postprocessing import polygonize as postprocessing
from geoint.modules.imagery.infrastructure import planet_adapter, roots
from fortress.modules.medium_resolution.daily_scan.application import pipeline
from geoint.modules.medium_resolution.store import schema
from geoint.sdk import host

from fortress.modules.medium_resolution.border_blocks.application import planner
from fortress.modules.medium_resolution.border_blocks.infrastructure import reference, store
from fortress.modules.medium_resolution.border_blocks.domain import tiles

TILE = planet_adapter.TILE_SIZE


# ------------------------------------------------------------------------------------------------ where downloads are written
def test_downloads_go_to_locations_or_regions_and_never_a_read_only_or_missing_folder(tmp_path, monkeypatch):
    live, regions = tmp_path / "locations", tmp_path / "regions"
    live.mkdir(); regions.mkdir()
    monkeypatch.setenv("FORTRESS_LIVE_IMAGE_ROOT", str(live))
    monkeypatch.setenv("FORTRESS_BORDER_IMAGE_ROOT", str(regions))
    assert roots.download_root(5) == live.resolve()                                                    # a monitored place: the locations folder
    assert roots.download_root(roots.BORDER_ID_BASE + 7, "sikkim_btn") == regions.resolve() / "sikkim_btn"   # a border block: its region folder
    live.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        if os.geteuid() != 0:                                                                          # (root can write anywhere)
            with pytest.raises(OSError):
                roots.download_root(5)                                                                 # read-only: stop, never write somewhere else
    finally:
        live.chmod(stat.S_IRWXU)
    assert roots.within_allowed(regions / "sikkim_btn" / "zoom_15" / "x" / "2026-11-10") and roots.within_allowed(live / "zoom_15")
    assert not roots.within_allowed(tmp_path / "elsewhere")


def test_a_block_that_already_has_pictures_keeps_saving_into_the_same_region_folder(ops, tmp_path, monkeypatch):
    border = tmp_path / "regions"
    border.mkdir()
    monkeypatch.setenv("FORTRESS_BORDER_IMAGE_ROOT", str(border))
    op = store.create_border("Sikkim Bhutan", None, 3, 3, 6, "user:admin", states=["Sikkim:BTN"])
    ids = [r[0] for r in host.ops_read(lambda c: c.execute("SELECT location_id FROM fortress_border_blocks ORDER BY location_id").fetchall())]
    first, second = ids[0], ids[1]
    assert pipeline._border_group(first) == "sikkim_btn"                             # a border chosen by state + country: that region's folder
    assert pipeline._border_group(12) is None                                       # a monitored place has no region
    host.ops_write(lambda c: c.execute(
        """INSERT INTO monitoring_imagery_runs (imagery_run_id, location_id, aoi_id, requested_date, status, zoom_level, artifact_root, manifest_path, created_at)
           VALUES ('r1', ?, 'a', DATE '2026-11-08', 'completed', 15, ?, '', now())""", [first, str(border.resolve() / "drawn-by-hand_1234abcd" / "zoom_15" / "B" / "2026-11-08")]))
    assert pipeline._border_group(first) == "drawn-by-hand_1234abcd"                 # already scanned into this folder: the same border is never split in two
    assert pipeline._border_group(second) == "sikkim_btn"


def test_a_failed_download_never_leaves_the_picture_record_searching(ops):
    insert = """INSERT INTO monitoring_imagery_runs (imagery_run_id, location_id, aoi_id, requested_date, status, zoom_level, artifact_root, manifest_path, created_at)
                VALUES (?, 94, 'a', DATE '2026-11-11', 'searching', 15, '', '', now())"""
    host.ops_write(lambda c: [c.execute(insert, ["r1"]), c.execute(insert, ["r2"])])
    pipeline._mark_imagery_failed("r1", OSError(116, "Stale file handle"))
    rows = dict(host.ops_read(lambda c: c.execute("SELECT imagery_run_id, status || '|' || coalesce(error_code, '') FROM monitoring_imagery_runs").fetchall()))
    assert rows["r1"] == "failed|OSError" and rows["r2"] == "searching|"
    pipeline._recover_orphaned_runs(force=True)                                      # a start-up finds r2 never finished
    rows = dict(host.ops_read(lambda c: c.execute("SELECT imagery_run_id, status || '|' || coalesce(error_code, '') FROM monitoring_imagery_runs").fetchall()))
    assert rows["r2"] == "failed|interrupted"


# ------------------------------------------------------------------------------------------------ exactly the block's tiles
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


def test_a_border_block_downloads_exactly_its_own_tiles(ops):
    op = store.create_border("Sikkim Bhutan", None, 3, 3, 6, "user:admin", states=["Sikkim:BTN"])
    rows = host.ops_read(lambda c: c.execute("SELECT b.location_id, b.blk_t, b.blk_x, b.blk_y FROM fortress_operation_targets t JOIN fortress_border_blocks b USING (location_id) WHERE t.operation_id = ?", [op["operation_id"]]).fetchall())
    assert len(rows) == 16
    for location_id, size, bx, by in rows:
        got = pipeline._border_block_tiles(location_id)
        assert len(got) == 36 and len(set(got)) == 36                               # a 6 x 6 square: no extra row or column
        assert {x for x, _ in got} == set(range(bx * 6, bx * 6 + 6)) and {y for _, y in got} == set(range(by * 6, by * 6 + 6))
    assert pipeline._border_block_tiles(12) is None                                 # an ordinary monitored place keeps the circle-based grid


def test_neighbouring_blocks_share_no_tile(ops):
    store.create_border("Sikkim Bhutan", None, 3, 3, 6, "user:admin", states=["Sikkim:BTN"])
    ids = [r[0] for r in host.ops_read(lambda c: c.execute("SELECT location_id FROM fortress_border_blocks").fetchall())]
    seen: set = set()
    for location_id in ids:
        block = set(pipeline._border_block_tiles(location_id))
        assert not (seen & block)                                                   # so a change is never reported twice
        seen |= block


# ------------------------------------------------------------------------------------------------ the picture is registered to the block
def _synthetic_mosaic(tmp_path, bx, by, size=6, zoom=15):
    tile_list = [(x, y) for y in range(by * size, (by + 1) * size) for x in range(bx * size, (bx + 1) * size)]
    files = {}
    for x, y in tile_list:
        colour = ((x * 7) % 251, (y * 13) % 251, ((x + y) * 3) % 251)
        path = tmp_path / f"t_{x}_{y}.png"
        Image.new("RGB", (TILE, TILE), colour).save(path)
        files[(x, y)] = path
    preview, world, _, bounds = planet_adapter._build_mosaic(files, tile_list, tmp_path / "mosaics", zoom, "2026-11-10") if (tmp_path / "mosaics").mkdir(exist_ok=True) is None else (None,) * 4
    return tile_list, preview, world, bounds


def test_the_mosaic_and_its_pgw_register_exactly_to_the_corridor_block(tmp_path):
    bx, by = 4079, 2298
    tile_list, preview, world, bounds = _synthetic_mosaic(tmp_path, bx, by)
    west, north = planner.block_polygon(bx, by, 6)[0][0]
    east, south = planner.block_polygon(bx, by, 6)[0][2]
    assert bounds == pytest.approx((west, south, east, north), abs=1e-12)           # the picture covers exactly the block drawn on the map
    pgw = [float(v) for v in world.read_text().split()]
    with Image.open(preview) as image:
        assert image.size == (6 * TILE, 6 * TILE)
        width, height = image.size
        rgb = np.asarray(image.convert("RGB"))
    a, d, b, e, c, f = pgw
    assert d == 0 and b == 0 and a > 0 and e < 0                                    # north-up, no rotation
    assert geo_alignment.bbox_of(pgw, width, height) == pytest.approx((west, south, east, north), abs=1e-12)
    corner = postprocessing.world_file_transform(pgw)                               # the change-detection side reads the same PGW
    assert (corner * (0, 0)) == pytest.approx((west, north), abs=1e-12) and (corner * (width, height)) == pytest.approx((east, south), abs=1e-12)
    for x, y in tile_list:                                                          # every tile's pixels sit inside that tile's own geographic box
        px, py = (x - bx * 6) * TILE + TILE // 2, (y - by * 6) * TILE + TILE // 2
        lon, lat = geo_alignment._world_from_pixel(pgw, px, py)
        t_west, t_south, t_east, t_north = tiles.tile_bounds(x, y)
        assert t_west < lon < t_east and t_south < lat < t_north
        assert tuple(rgb[py, px]) == ((x * 7) % 251, (y * 13) % 251, ((x + y) * 3) % 251)       # and holds that tile's picture


def test_two_dates_of_a_block_align_to_the_identical_grid(tmp_path):
    (tmp_path / "a").mkdir(); (tmp_path / "b").mkdir()
    _, before, bw, _ = _synthetic_mosaic(tmp_path / "a", 4079, 2298)
    _, after, aw, _ = _synthetic_mosaic(tmp_path / "b", 4079, 2298)
    pre_pgw, post_pgw = geo_alignment.read_pgw(str(bw)), geo_alignment.read_pgw(str(aw))
    assert pre_pgw == post_pgw                                                      # same block, same tiles: nothing to resample
    pre, post, common, meta = geo_alignment.align_pair(Image.open(before), pre_pgw, Image.open(after), post_pgw)
    assert pre.size == post.size == (6 * TILE, 6 * TILE) and common == pytest.approx(pre_pgw)
    assert np.asarray(meta["valid_mask"]).all()                                     # the whole block is valid (no cropped or shifted edge)


def test_a_recent_place_alert_missing_from_the_bell_is_repaired_without_email(ops, monkeypatch):
    calls = {"bell": [], "sync": [], "ensure": 0}
    insert = """INSERT INTO monitoring_locations (location_id, location_key, location_name, active, source, created_at, updated_at) VALUES (94, 'dingxin', 'Dingxin Air Base', TRUE, 'ui', now(), now())"""
    host.ops_write(lambda c: c.execute(insert))
    host.ops_write(lambda c: c.execute(
        """INSERT INTO monitoring_change_runs (change_run_id, location_id, aoi_id, after_imagery_run_id, status, model, before_date, after_date, total_area_sq_m, changed_area_sq_m, changed_area_percent, started_at_utc)
           VALUES ('cr1', 94, 'a', 'im2', 'completed', 'mcca', DATE '2026-11-10', DATE '2026-11-11', 1000000, 7200, 0.72, now())"""))
    host.ops_write(lambda c: c.execute(
        """INSERT INTO monitoring_alerts (alert_id, change_run_id, location_id, severity, rule_version, deep_link, email_to, created_at)
           VALUES ('a1', 'cr1', 94, 'minor', 'v1', '/?changeRun=cr1', '', now())"""))
    import geoint.platform.master_db as master_db
    monkeypatch.setattr(master_db, "ensure_canonical_locations", lambda conn: calls.__setitem__("ensure", calls["ensure"] + 1) or 0)
    monkeypatch.setattr(master_db, "sync_canonical_change_run", lambda run_id: calls["sync"].append(run_id) or True)
    monkeypatch.setattr(pipeline, "create_fortress_alert_record", lambda **kw: calls["bell"].append(kw["change_run_id"]) or ("b1", True))
    monkeypatch.setattr(pipeline, "update_fortress_alert_delivery", lambda *a, **k: None)
    monkeypatch.setattr(pipeline, "_place_alerts_repaired", False)
    assert pipeline._repair_place_alerts() == 1
    assert calls == {"bell": ["cr1"], "sync": ["cr1"], "ensure": 1}
    assert pipeline._repair_place_alerts() == 0                                      # once per start
