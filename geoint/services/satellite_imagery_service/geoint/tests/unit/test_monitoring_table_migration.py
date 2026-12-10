"""The operations store's tables were called fortress_<x>; they are monitoring_<x> now. An older database is migrated by copy, verified, once."""
import re

import duckdb
import pytest

from geoint.platform import master_db
from geoint.platform.master_db import _fortress_ddl, ensure_master_schema, migrate_monitoring_tables

NEW = list(dict.fromkeys(re.findall(r"CREATE TABLE IF NOT EXISTS (monitoring_\w+)", _fortress_ddl())))


def _legacy_database(path):
    """A database as an older build left it: fortress_* tables (no constraints, optional columns), no monitoring_* tables."""
    ensure_master_schema(path)
    conn = duckdb.connect(str(path))
    for n in NEW:
        conn.execute(f"CREATE TABLE fortress_{n[len('monitoring_'):]} AS SELECT * FROM {n} WHERE false")
    for n in reversed(NEW):
        conn.execute(f"DROP TABLE {n}")
    return conn


def test_the_new_definition_has_the_expected_tables():
    assert len(NEW) == 38 and "monitoring_nightlight_runs" not in NEW and "monitoring_flight_runs" in NEW and "monitoring_locations" in NEW and "monitoring_change_runs" in NEW
    assert {"monitoring_change_items", "monitoring_download_quota_config", "monitoring_download_usage"} <= set(NEW)
    assert not any(n.startswith("monitoring_monitoring") for n in NEW)


def test_an_old_database_is_copied_verified_and_the_old_tables_dropped(tmp_path):
    db = tmp_path / "m.duckdb"
    conn = _legacy_database(db)
    conn.execute("INSERT INTO fortress_locations (location_id, location_key, location_name, active, created_at, updated_at) VALUES (7, 'k7', 'Sector Seven', true, now(), now())")
    conn.close()
    ensure_master_schema(db)                                         # the normal start-up path runs the migration
    conn = duckdb.connect(str(db), read_only=True)
    names = {r[0] for r in conn.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='main'").fetchall()}
    assert all(n in names for n in NEW)
    assert not [t for t in names if t.startswith("fortress_") and "monitoring_" + t[len("fortress_"):] in NEW], "old tables must be gone"
    assert conn.execute("SELECT location_name FROM monitoring_locations WHERE location_id = 7").fetchone() == ("Sector Seven",)


def test_it_is_idempotent_and_does_nothing_on_a_current_database(tmp_path):
    db = tmp_path / "m.duckdb"
    ensure_master_schema(db)
    conn = duckdb.connect(str(db))
    assert migrate_monitoring_tables(conn) == {}
    conn.close()
    ensure_master_schema(db)                                         # a second start changes nothing


def test_an_optional_old_column_becomes_the_new_default(tmp_path):
    """An older build added some columns as optional; the new definition says NOT NULL DEFAULT: the copy must fill the default, not fail."""
    db = tmp_path / "m.duckdb"
    conn = _legacy_database(db)
    cols = [r[1] for r in conn.execute("PRAGMA table_info('fortress_scan_runs')").fetchall()]
    assert "compare_two_dates" in cols
    conn.execute("INSERT INTO fortress_scan_runs (run_id, config_id, logical_local_date, status) VALUES ('r1', 'default', DATE '2026-11-20', 'completed')")
    conn.close()
    ensure_master_schema(db)
    conn = duckdb.connect(str(db), read_only=True)
    row = conn.execute("SELECT run_id, compare_two_dates FROM monitoring_scan_runs").fetchone()
    assert row[0] == "r1" and row[1] is not None


def test_both_old_and_new_holding_data_stops_without_changing_anything(tmp_path):
    db = tmp_path / "m.duckdb"
    ensure_master_schema(db)
    conn = duckdb.connect(str(db))
    conn.execute("CREATE TABLE fortress_locations AS SELECT * FROM monitoring_locations WHERE false")
    conn.execute("INSERT INTO fortress_locations (location_id, location_key, location_name, active, created_at, updated_at) VALUES (1, 'k1', 'old', true, now(), now())")
    conn.execute("INSERT INTO monitoring_locations (location_id, location_key, location_name, active, created_at, updated_at) VALUES (2, 'k2', 'new', true, now(), now())")
    with pytest.raises(RuntimeError, match="hold data"):
        migrate_monitoring_tables(conn)
    assert conn.execute("SELECT COUNT(*) FROM fortress_locations").fetchone()[0] == 1          # rolled back: nothing lost
    assert conn.execute("SELECT COUNT(*) FROM monitoring_locations").fetchone()[0] == 1
