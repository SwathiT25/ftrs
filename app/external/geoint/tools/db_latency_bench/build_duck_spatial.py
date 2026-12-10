"""Build the DuckDB-with-spatial-extension copy of the benchmark data (same tables and rows as the PostgreSQL engines): GEOMETRY columns, R-tree + ART indexes.
Usage: build_duck_spatial.py <export dir> <out.duckdb>   (prints the time of every step as JSON)"""
import json
import os
import sys
import time

import duckdb

exp, out = sys.argv[1:3]
if os.path.exists(out):
    os.remove(out)
c = duckdb.connect(out)
c.execute("INSTALL spatial; LOAD spatial;")
steps = {}


def step(name, sql):
    t = time.perf_counter()
    c.execute(sql)
    steps[name] = round(time.perf_counter() - t, 3)


csv = lambda n: f"""read_csv('{exp}/{n}.csv', header=true, delim=',', quote='"', escape='"', sample_size=100000, max_line_size=10000000, strict_mode=false)"""
step("load places", f"CREATE TABLE places AS SELECT * EXCLUDE (aoi_wkt), ST_GeomFromText(aoi_wkt) AS geom FROM {csv('places')}")
step("load change_runs", f"CREATE TABLE change_runs AS SELECT * FROM {csv('change_runs')}")
step("load change_features (parse WKT -> GEOMETRY)", f"CREATE TABLE change_features AS SELECT row_number() OVER () AS id, * EXCLUDE (geometry_wkt), ST_GeomFromText(geometry_wkt) AS geom FROM {csv('change_features')}")
step("load scan_items", f"CREATE TABLE scan_items AS SELECT * FROM {csv('scan_items')}")
step("load imagery_runs", f"CREATE TABLE imagery_runs AS SELECT * FROM {csv('imagery_runs')}")
step("load imagery_tiles", f"CREATE TABLE imagery_tiles AS SELECT * FROM {csv('imagery_tiles')}")
step("load alerts", f"CREATE TABLE alerts AS SELECT * FROM {csv('alerts')}")
step("tile envelopes", """ALTER TABLE imagery_tiles ADD COLUMN geom GEOMETRY;
  UPDATE imagery_tiles SET geom = ST_MakeEnvelope(x / power(2, z) * 360.0 - 180.0, degrees(atan(sinh(pi() * (1 - 2 * (y + 1) / power(2, z))))),
                                                   (x + 1) / power(2, z) * 360.0 - 180.0, degrees(atan(sinh(pi() * (1 - 2 * y / power(2, z))))))""")
step("index cf_geom (R-tree)", "CREATE INDEX cf_geom ON change_features USING RTREE (geom)")
step("index pl_geom (R-tree)", "CREATE INDEX pl_geom ON places USING RTREE (geom)")
step("index it_geom (R-tree)", "CREATE INDEX it_geom ON imagery_tiles USING RTREE (geom)")
for name, sql in [("cf_run", "CREATE INDEX cf_run ON change_features (run_key)"), ("cf_loc", "CREATE INDEX cf_loc ON change_features (location_id)"),
                  ("it_run", "CREATE INDEX it_run ON imagery_tiles (imagery_run_id)"), ("cr_loc", "CREATE INDEX cr_loc ON change_runs (location_id)"),
                  ("si_loc", "CREATE INDEX si_loc ON scan_items (location_id)"), ("ir_loc", "CREATE INDEX ir_loc ON imagery_runs (location_id)"),
                  ("al_loc", "CREATE INDEX al_loc ON alerts (location_id)")]:
    step(f"index {name} (ART)", sql)
t = time.perf_counter(); c.execute("CHECKPOINT"); steps["checkpoint"] = round(time.perf_counter() - t, 3)
t = time.perf_counter(); invalid = c.execute("SELECT count(*) FILTER (WHERE NOT ST_IsValid(geom)), count(*) FROM change_features").fetchone(); steps["ST_IsValid over all change polygons"] = round(time.perf_counter() - t, 3)
steps["_invalid_polygons"], steps["_rows"] = invalid
c.close()
steps["_file_mb"] = round(os.path.getsize(out) / 1e6, 1)
print(json.dumps(steps, indent=1))
