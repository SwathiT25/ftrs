#!/usr/bin/env python3
"""Merge the OSM history kept inside an older geoint_master.duckdb into the dedicated osm.duckdb.

Only rows that the target does not have are added (idempotent, safe to run twice). The source is opened READ-ONLY and never changed.
Copied: monitoring_osm_edits, monitoring_osm_edit_areas, monitoring_osm_runs, monitoring_osm_shapes.
Not copied on purpose: areas (the target's list wins), demo rows and test state keys.
Usage (inside the backend image, both folders mounted):  merge_osm_store.py SOURCE_MASTER.duckdb TARGET_OSM.duckdb
"""
import sys

import duckdb

PLAN = [
    ("monitoring_osm_edits", "edit_key", "1=1"),
    ("monitoring_osm_runs", "run_id", "1=1"),
    ("monitoring_osm_shapes", "shape_key", "1=1"),
]


def main(src: str, dst: str) -> int:
    con = duckdb.connect(dst)
    con.execute(f"ATTACH '{src}' AS s (READ_ONLY)")
    for table, key, where in PLAN:
        before = con.execute(f"SELECT count(*) FROM main.{table}").fetchone()[0]
        con.execute(f"INSERT INTO main.{table} SELECT * FROM s.main.{table} WHERE {where} AND {key} NOT IN (SELECT {key} FROM main.{table})")
        after = con.execute(f"SELECT count(*) FROM main.{table}").fetchone()[0]
        print(f"{table}: {before} -> {after} (+{after - before})")
    before = con.execute("SELECT count(*) FROM main.monitoring_osm_edit_areas").fetchone()[0]
    con.execute(
        "INSERT INTO main.monitoring_osm_edit_areas SELECT * FROM s.main.monitoring_osm_edit_areas x "
        "WHERE x.area_id IN (SELECT area_id FROM main.monitoring_osm_areas) AND x.edit_key IN (SELECT edit_key FROM main.monitoring_osm_edits) "
        "AND NOT EXISTS (SELECT 1 FROM main.monitoring_osm_edit_areas y WHERE y.edit_key = x.edit_key AND y.area_id = x.area_id)"
    )
    after = con.execute("SELECT count(*) FROM main.monitoring_osm_edit_areas").fetchone()[0]
    print(f"monitoring_osm_edit_areas: {before} -> {after} (+{after - before})")
    con.execute("CHECKPOINT")
    con.close()
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1], sys.argv[2]))
