"""Places added on the screen must reach the canonical ``locations`` table (the chatbot reads it; results have a foreign key to it)."""
from __future__ import annotations

import duckdb

from geoint.platform import master_db


def _db():
    c = duckdb.connect(":memory:")
    c.execute("""CREATE TABLE locations (location_id INTEGER PRIMARY KEY, location_name VARCHAR NOT NULL, center_lat DOUBLE, center_lon DOUBLE, radius_m DOUBLE,
                 geom GEOMETRY, location_key VARCHAR, region_group VARCHAR, active BOOLEAN DEFAULT TRUE, timezone VARCHAR, source VARCHAR, created_at TIMESTAMP, updated_at TIMESTAMP)"""
              ) if _has_spatial(c) else c.execute("""CREATE TABLE locations (location_id INTEGER PRIMARY KEY, location_name VARCHAR NOT NULL, center_lat DOUBLE,
                 center_lon DOUBLE, radius_m DOUBLE, location_key VARCHAR, region_group VARCHAR, active BOOLEAN DEFAULT TRUE, timezone VARCHAR, source VARCHAR, created_at TIMESTAMP, updated_at TIMESTAMP)""")
    c.execute("CREATE TABLE monitoring_locations (location_id INTEGER, location_key VARCHAR, location_name VARCHAR, active BOOLEAN, timezone VARCHAR, source VARCHAR)")
    c.execute("CREATE TABLE monitoring_location_aois (location_id INTEGER, version INTEGER, center_lat DOUBLE, center_lon DOUBLE, radius_m DOUBLE)")
    return c


def _has_spatial(c) -> bool:
    try:
        c.execute("SELECT ST_Point(1, 2)")
        return True
    except Exception:  # noqa: BLE001
        return False


def test_screen_added_places_are_copied_once_and_borders_never(monkeypatch):
    c = _db()
    c.execute("INSERT INTO locations (location_id, location_name, center_lat, center_lon, radius_m) VALUES (1, 'Asaphila', 28.0, 94.0, 3000)")
    c.execute("""INSERT INTO monitoring_locations VALUES (1, 'asaphila', 'Asaphila', TRUE, NULL, 'preingested'), (94, 'dingxinairbase', 'Dingxin Air Base', TRUE, 'Asia/Shanghai', 'ui'),
                 (95, 'asaphila2', 'Asa-Phila', TRUE, NULL, 'ui'), (1000000001, 'borderx', 'Border CHN B6 1', TRUE, NULL, 'border')""")
    c.execute("INSERT INTO monitoring_location_aois VALUES (94, 1, 40.0, 99.0, 3000), (94, 2, 40.401402, 99.789398, 3000), (95, 1, 28.0, 94.0, 3000), (1000000001, 1, 28.0, 94.0, 3000)")
    assert master_db.ensure_canonical_locations(c) == 1                               # Dingxin only: the same-named place and the border block are left out
    row = c.execute("SELECT location_name, center_lat, center_lon, source, timezone FROM locations WHERE location_id = 94").fetchone()
    assert row == ("Dingxin Air Base", 40.401402, 99.789398, "ui", "Asia/Shanghai")       # the newest AOI version
    assert c.execute("SELECT count(*) FROM locations").fetchone()[0] == 2
    assert master_db.ensure_canonical_locations(c) == 0                               # a second call changes nothing


def test_live_catalog_pictures_show_up_in_the_coverage_view_without_duplicates(tmp_path):
    path = tmp_path / "master.duckdb"
    master_db.ensure_master_runtime(path)
    c = duckdb.connect(str(path))
    c.execute("INSERT INTO locations (location_id, location_name, center_lat, center_lon, radius_m, source) VALUES (7, 'Old place', 28, 94, 1000, 'preingested'), (94, 'Dingxin Air Base', 40.4, 99.8, 3000, 'ui')")
    c.execute("""INSERT INTO mosaics (mosaic_id, location_id, mosaic_no, acquisition_date, zoom_level, mosaic_filename, mosaic_path)
                 VALUES (1, 7, 1, DATE '2026-11-10', 15, 'mosaic_2026-11-10.png', '/x/old/mosaic_2026-11-10.png')""")
    live = ("INSERT INTO catalog_mosaics (mosaic_id, location_id, mosaic_no, acquisition_date, zoom_level, mosaic_filename, mosaic_path, provider, source, created_at) "
            "VALUES (?, ?, 1, CAST(? AS DATE), 15, 'm.png', ?, 'planet', 'live', now())")
    c.execute(live, [-5, 94, "2026-11-11", "/mnt/fortress-live-images/zoom_15/Dingxin Air Base/mosaics/mosaic_2026-11-11_zoom15.png"])
    c.execute(live, [-6, 7, "2026-11-10", "/mnt/fortress-live-images/zoom_15/Old place/mosaics/mosaic_2026-11-10_zoom15.png"])      # same day as a historical one
    c.execute(live, [-7, 1_000_000_001, "2026-11-10", "/mnt/fortress-border-images/r/zoom_15/b/mosaics/m.png"])                       # a border block
    master_db.ensure_master_views(c)
    rows = c.execute("SELECT location_id, acquisition_date, source, round(total_area_sq_m) FROM geoint_mosaics ORDER BY location_id, acquisition_date").fetchall()
    assert [(r[0], str(r[1]), r[2]) for r in rows] == [(7, "2026-11-10", "historical"), (94, "2026-11-11", "live")]   # the live picture is there; no duplicate day; no border block
    assert rows[1][3] == round(3.141592653589793 * 3000 ** 2)
