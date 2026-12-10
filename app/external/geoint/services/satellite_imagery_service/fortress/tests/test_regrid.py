"""Regrid: one day's pictures of the monitored places go from the centred square to the tight grid, with a backup, new mosaics and fixed records."""
from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

import pytest
from PIL import Image

from geoint.modules.imagery.infrastructure import planet_adapter as pa
from fortress.modules.imagery.maintenance.application import regrid
from geoint.modules.medium_resolution.store import schema

LAT, LON, RADIUS = 40.401402, 99.789398, 3000.0
CREATED = datetime(2026, 11, 12, 16, 0, 0)


def _png(path: Path, shade: int) -> None:
    Image.new("RGBA", (256, 256), (shade % 255, 40, 80, 255)).save(path)


class World:
    def __init__(self, tmp: Path, monkeypatch) -> None:
        self.live = tmp / "live"; self.live.mkdir()
        self.border = tmp / "border"; self.border.mkdir()
        monkeypatch.setenv("FORTRESS_LIVE_IMAGE_ROOT", str(self.live))
        monkeypatch.setenv("FORTRESS_BORDER_IMAGE_ROOT", str(self.border))
        self.db = tmp / "ops.duckdb"
        self.backup = tmp / "backup"
        schema.ensure_schema(self.db)
        now = datetime(2026, 11, 1)
        schema.with_ops_write(lambda c: c.execute("INSERT INTO monitoring_locations (location_id, location_key, location_name, active, timezone, source, created_at, updated_at) VALUES (94, 'dingxin', 'Dingxin Air Base', TRUE, 'Asia/Shanghai', 'ui', ?, ?)", [now, now]), self.db)
        schema.with_ops_write(lambda c: c.execute(
            "INSERT INTO monitoring_location_aois (aoi_id, location_id, version, center_lat, center_lon, radius_m, geometry_type, circle_geojson, square_geojson, aoi_geojson, square_mode, source, effective_from_utc, active, created_at) "
            "VALUES ('aoi94', 94, 1, ?, ?, ?, 'circle', '{}', '{}', '{}', 'bounding', 'ui', ?, TRUE, ?)", [LAT, LON, RADIUS, now, now]), self.db)

    def picture(self, run_id: str, day: str, location_id: int = 94, created: datetime = CREATED, grid: str = "square", drop: tuple[int, int] | None = None) -> list[tuple[int, int]]:
        tiles = pa.aoi_tiles_around_circle(LAT, LON, RADIUS, 15, mode=grid)[2]
        folder = self.live / "zoom_15" / "Dingxin Air Base" / day
        folder.mkdir(parents=True, exist_ok=True)
        files = {}
        for x, y in tiles:
            f = folder / f"Dingxin_Air_Base_15_{x}_{y}.png"
            if (x, y) != drop:
                _png(f, x + y)
            files[(x, y)] = f
        mosaics = folder.parent / "mosaics"; mosaics.mkdir(exist_ok=True)
        present = {t: f for t, f in files.items() if f.exists()}
        pa._build_mosaic(present, tiles, mosaics, 15, day)

        def write(c):
            c.execute("""INSERT INTO monitoring_imagery_runs (imagery_run_id, location_id, aoi_id, requested_date, acquisition_date, status, zoom_level, tile_count, completed_tile_count,
                         failed_tile_count, coverage_percent, artifact_root, manifest_path, created_at) VALUES (?, ?, 'aoi94', ?, ?, 'completed', 15, ?, ?, 0, 100, ?, '', ?)""",
                      [run_id, location_id, day, day, len(tiles), len(present), str(folder), created])
            for (x, y), f in files.items():
                c.execute("INSERT INTO monitoring_imagery_tiles (imagery_tile_id, imagery_run_id, z, x, y, status, file_path) VALUES (?, ?, 15, ?, ?, 'downloaded', ?)", [f"{run_id}-{x}-{y}", run_id, x, y, str(f)])
        schema.with_ops_write(write, self.db)
        return tiles

    def one(self, sql: str, params=None):
        return schema.with_ops_read(lambda c: c.execute(sql, params or []).fetchall(), self.db)


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def test_plan_trim_backup_mosaic_and_records(world):
    world.picture("img-a", "2026-11-12")
    [p] = regrid.plan(date(2026, 11, 12), world.db)
    assert (p.action, p.old_grid, p.new_grid, len(p.excess)) == ("trim", "9x9", "8x7", 25)
    out = regrid.apply_trim(p, world.backup, world.db)
    assert out["moved"] == 25
    folder = world.live / "zoom_15" / "Dingxin Air Base" / "2026-11-12"
    assert len(list(folder.glob("*.png"))) == 56                                            # only the tight tiles stay
    assert len(list((world.backup / "img-a" / "tiles").glob("*.png"))) == 25                # nothing was deleted: the 25 are in the backup
    old_mosaic = Image.open(world.backup / "img-a" / "mosaic_2026-11-12_zoom15.png")
    assert old_mosaic.size == (9 * 256, 9 * 256)                                            # ... and so is the old mosaic
    mosaic = Image.open(folder.parent / "mosaics" / "mosaic_2026-11-12_zoom15.png")
    assert mosaic.size == (8 * 256, 7 * 256)
    pgw = [float(v) for v in (folder.parent / "mosaics" / "mosaic_2026-11-12_zoom15.pgw").read_text().split()]
    tiles = pa.aoi_tiles_around_circle(LAT, LON, RADIUS, 15, mode="tight")[2]
    west, _, _, north = pa.tile_bbox(min(x for x, _ in tiles), min(y for _, y in tiles), 15)
    assert abs(pgw[4] - pgw[0] / 2 - west) < 1e-9 and abs(pgw[5] + abs(pgw[3]) / 2 - north) < 1e-9      # top-left of the world file = top-left of the tight grid
    assert world.one("SELECT count(*) FROM monitoring_imagery_tiles WHERE imagery_run_id = 'img-a'")[0][0] == 56
    assert world.one("SELECT tile_count, completed_tile_count, failed_tile_count, coverage_percent FROM monitoring_imagery_runs WHERE imagery_run_id = 'img-a'")[0] == (56, 56, 0, 100.0)
    [again] = regrid.plan(date(2026, 11, 12), world.db)
    assert again.action == "already_tight"                                                 # a second look finds nothing left to do
    assert regrid.apply_trim(again, world.backup, world.db) == {"imagery_run_id": "img-a", "skipped": again.reason}


def test_a_record_that_points_at_the_mosaic_file_still_finds_the_picture_folder(world):
    world.picture("img-m", "2026-11-12")
    mosaic = world.live / "zoom_15" / "Dingxin Air Base" / "mosaics" / "mosaic_2026-11-12_zoom15.png"
    schema.with_ops_write(lambda c: c.execute("UPDATE monitoring_imagery_runs SET artifact_root = ? WHERE imagery_run_id = 'img-m'", [str(mosaic)]), world.db)   # what the catalog sync writes
    [p] = regrid.plan(date(2026, 11, 12), world.db)
    assert p.action == "trim" and p.folder == str(world.live / "zoom_15" / "Dingxin Air Base" / "2026-11-12")


def test_a_run_that_stopped_half_way_is_finished_by_the_next(world):
    world.picture("img-b", "2026-11-12")
    [p] = regrid.plan(date(2026, 11, 12), world.db)
    for _x, _y, f in p.excess[:10]:
        Path(f).unlink()                                                                   # as if the files had moved and the records had not been fixed
    [p2] = regrid.plan(date(2026, 11, 12), world.db)
    assert p2.action == "trim"
    regrid.apply_trim(p2, world.backup, world.db)
    assert world.one("SELECT count(*) FROM monitoring_imagery_tiles WHERE imagery_run_id = 'img-b'")[0][0] == 56
    assert Image.open(world.live / "zoom_15" / "Dingxin Air Base" / "mosaics" / "mosaic_2026-11-12_zoom15.png").size == (8 * 256, 7 * 256)


def test_a_cell_planet_had_no_scene_for_stays_transparent_and_is_not_a_reason_to_skip(world):
    tiles = pa.aoi_tiles_around_circle(LAT, LON, RADIUS, 15, mode="tight")[2]
    world.picture("img-n", "2026-11-12")
    gap = tiles[5]
    schema.with_ops_write(lambda c: c.execute("DELETE FROM monitoring_imagery_tiles WHERE imagery_run_id = 'img-n' AND x = ? AND y = ?", list(gap)), world.db)     # no record = no scene
    folder = world.live / "zoom_15" / "Dingxin Air Base" / "2026-11-12"
    (folder / f"Dingxin_Air_Base_15_{gap[0]}_{gap[1]}.png").unlink()
    [p] = regrid.plan(date(2026, 11, 12), world.db)
    assert p.action == "trim" and len(p.keep) == 55
    regrid.apply_trim(p, world.backup, world.db)
    assert world.one("SELECT tile_count, completed_tile_count, round(coverage_percent, 2) FROM monitoring_imagery_runs WHERE imagery_run_id = 'img-n'")[0] == (56, 55, round(55 * 100 / 56, 2))
    mosaic = Image.open(folder.parent / "mosaics" / "mosaic_2026-11-12_zoom15.png").convert("RGBA")
    minx = min(x for x, _ in tiles); miny = min(y for _, y in tiles)
    assert mosaic.getpixel(((gap[0] - minx) * 256 + 100, (gap[1] - miny) * 256 + 100))[3] == 0         # the gap is transparent


def test_a_recorded_tile_that_is_gone_or_a_day_outside_or_a_border_block_is_not_touched(world):
    tiles = pa.aoi_tiles_around_circle(LAT, LON, RADIUS, 15, mode="tight")[2]
    world.picture("img-c", "2026-11-12", drop=tiles[5])                                       # a recorded tile the tight grid needs is not on disk
    world.picture("img-d", "2026-11-11", created=datetime(2026, 11, 11, 9, 0, 0))             # created on another day
    world.picture("img-e", "2026-11-10", location_id=1_000_000_001)                           # a border block, never a place
    plans = regrid.plan(date(2026, 11, 12), world.db)
    assert [(p.imagery_run_id, p.action) for p in plans] == [("img-c", "skip")]
    assert "not on disk" in plans[0].reason


def test_changes_are_redone_and_the_old_result_goes_only_after_the_new_one_exists(world, monkeypatch):
    world.picture("img-f", "2026-11-12")
    now = datetime(2026, 11, 12, 17, 0, 0)
    schema.with_ops_write(lambda c: c.execute(
        """INSERT INTO monitoring_change_runs (change_run_id, location_id, aoi_id, before_imagery_run_id, after_imagery_run_id, before_date, after_date, status, model, threshold, started_at_utc)
           VALUES ('old-1', 94, 'aoi94', 'img-before', 'img-f', DATE '2026-11-11', DATE '2026-11-12', 'completed', 'mccanet', 0.5, ?)""", [now]), world.db)
    schema.with_ops_write(lambda c: c.execute("INSERT INTO monitoring_alerts (alert_id, change_run_id, location_id, severity, rule_version, deep_link, created_at) VALUES ('al-1', 'old-1', 94, 'high', 'v1', '/x', ?)", [now]), world.db)
    from fortress.modules.medium_resolution.daily_scan.application import pipeline

    queued: list[dict] = []

    def fake_create_scan_run(logical_date, scheduled, **kw):
        queued.append(kw)
        # the real run: the old row must already be invisible to the "this pair is done" check, so the new row can use the same pair and model
        assert world.one("SELECT model FROM monitoring_change_runs WHERE change_run_id = 'old-1'")[0][0].startswith("mccanet#regrid-")
        schema.with_ops_write(lambda c: (
            c.execute("INSERT INTO monitoring_scan_runs (run_id, config_id, logical_local_date, status) VALUES ('run-1', ?, ?, 'completed')", [kw["config_id"], logical_date]),
            c.execute("INSERT INTO monitoring_scan_items (item_id, run_id, location_id, status, change_run_id) VALUES ('it-1', 'run-1', 94, 'completed', 'new-1')"),
            c.execute("""INSERT INTO monitoring_change_runs (change_run_id, location_id, aoi_id, before_imagery_run_id, after_imagery_run_id, before_date, after_date, status, model, threshold)
                         VALUES ('new-1', 94, 'aoi94', 'img-before', 'img-f', DATE '2026-11-11', DATE '2026-11-12', 'completed', 'mccanet', 0.5)""")), world.db)
        return "run-1"

    monkeypatch.setattr(pipeline, "create_scan_run", fake_create_scan_run)
    monkeypatch.setattr(regrid, "_wait_for_change_service", lambda timeout_s=0: True)
    monkeypatch.setattr(regrid, "_wait_for_run", lambda run_id, timeout_s, path=None: "completed")
    report = {"_report": str(world.db.parent / "r.json")}
    regrid.rerun_changes(["img-f"], "S1", report, world.db)
    assert queued[0]["email_alerts"] is False and queued[0]["compare_two_dates"] is True and queued[0]["location_ids"] == [94]      # no e-mail, the same two dates
    assert [r[0] for r in world.one("SELECT change_run_id FROM monitoring_change_runs")] == ["new-1"]                                # the old result is gone
    assert world.one("SELECT count(*) FROM monitoring_alerts WHERE change_run_id = 'old-1'")[0][0] == 0                               # ... with its alert
    assert report["changes"][0]["outcome"] == "replaced"


def test_if_the_new_result_does_not_complete_the_old_one_is_put_back(world, monkeypatch):
    world.picture("img-g", "2026-11-12")
    schema.with_ops_write(lambda c: c.execute(
        """INSERT INTO monitoring_change_runs (change_run_id, location_id, aoi_id, before_imagery_run_id, after_imagery_run_id, before_date, after_date, status, model, threshold)
           VALUES ('old-2', 94, 'aoi94', 'img-before', 'img-g', DATE '2026-11-11', DATE '2026-11-12', 'completed', 'mccanet', 0.5)"""), world.db)
    from fortress.modules.medium_resolution.daily_scan.application import pipeline

    def failing_run(logical_date, scheduled, **kw):
        schema.with_ops_write(lambda c: c.execute("INSERT INTO monitoring_scan_runs (run_id, config_id, logical_local_date, status) VALUES ('run-2', ?, ?, 'failed')", [kw["config_id"], logical_date]), world.db)
        return "run-2"

    monkeypatch.setattr(pipeline, "create_scan_run", failing_run)
    monkeypatch.setattr(regrid, "_wait_for_change_service", lambda timeout_s=0: True)
    monkeypatch.setattr(regrid, "_wait_for_run", lambda run_id, timeout_s, path=None: "failed")
    report = {"_report": str(world.db.parent / "r.json")}
    regrid.rerun_changes(["img-g"], "S2", report, world.db)
    assert world.one("SELECT change_run_id, model FROM monitoring_change_runs")[0] == ("old-2", "mccanet")                           # untouched, model name restored
    assert "kept" in report["changes"][0]["outcome"]


def test_run_writes_a_report_and_a_dry_run_changes_nothing(world, monkeypatch):
    world.picture("img-h", "2026-11-12")
    monkeypatch.setenv("GEOINT_BACKUP_DIR", str(world.backup))
    dry = regrid.run(date(2026, 11, 12), dry_run=True, path=world.db)
    assert dry["pictures"][0]["action"] == "trim" and dry["pictures"][0]["new_grid"] == "8x7"
    assert len(list((world.live / "zoom_15" / "Dingxin Air Base" / "2026-11-12").glob("*.png"))) == 81         # a dry run touches nothing
    done = regrid.run(date(2026, 11, 12), path=world.db, backup_root=world.backup / "manual", with_changes=False)
    assert done["trimmed"][0]["moved"] == 25
    saved = json.loads((world.db.parent / "regrid_2026-11-12.json").read_text())
    assert saved["trimmed"][0]["grid"] == "8x7" and saved["backup_dir"].startswith(str(world.backup))


def test_the_start_up_hook_does_nothing_without_the_setting(monkeypatch):
    monkeypatch.delenv("FORTRESS_REGRID_DATE", raising=False)
    assert regrid.start_in_background() is None
