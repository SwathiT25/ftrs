"""Build the "DuckDB as GeoInt is today" copy from the SAME export as every other engine: polygons stay WKT text with no spatial index, in the tables and columns
GeoInt's own code reads (monitoring_change_features / legacy change_features / monitoring_location_aois ...), so bench.py's DuckAsIs queries them the way GeoInt does.
Usage: build_duck_asis.py <export dir> <out.duckdb>"""
import json
import os
import sys
import time

import duckdb

exp, out = sys.argv[1:3]
if os.path.exists(out):
    os.remove(out)
c = duckdb.connect(out)
c.execute("INSTALL spatial; LOAD spatial;")   # only for ST_* in the query text; nothing is indexed and no column is GEOMETRY
steps = {}
csv = lambda n: f"read_csv('{exp}/{n}.csv', header=true, delim=',', quote='\"', escape='\"', sample_size=100000, max_line_size=10000000, strict_mode=false)"


def step(name, sql):
    t = time.perf_counter()
    c.execute(sql)
    steps[name] = round(time.perf_counter() - t, 3)


step("monitoring_locations", f"CREATE TABLE monitoring_locations AS SELECT location_id, location_name, active FROM {csv('places')}")
step("monitoring_location_aois", f"CREATE TABLE monitoring_location_aois AS SELECT location_id, TRUE AS active, "
     f"json_object('type','Feature','geometry', ST_AsGeoJSON(ST_GeomFromText(aoi_wkt)))::VARCHAR AS aoi_geojson FROM {csv('places')}")
step("monitoring_change_runs", f"CREATE TABLE monitoring_change_runs AS SELECT * FROM {csv('change_runs')}")
step("monitoring_change_features", f"CREATE TABLE monitoring_change_features AS SELECT run_key AS change_run_id, row_number() OVER () AS feature_id, feature_index, feature_class, area_sq_m, "
     f"geometry_wkt, CAST(NULL AS VARCHAR) AS properties_json FROM {csv('change_features')} WHERE src = 'fortress'")
step("change_features (legacy)", f"CREATE TABLE change_features AS SELECT run_key AS change_id, 'l' || CAST(row_number() OVER () AS VARCHAR) AS feature_id, location_id, feature_index, feature_class, area_sq_m, "
     f"geometry_wkt, CAST(NULL AS VARCHAR) AS properties_json FROM {csv('change_features')} WHERE src <> 'fortress'")
# the fortress rows must carry their place through the run (v_cf joins monitoring_change_runs): runs missing from the export would drop out, so check
step("monitoring_scan_items", f"CREATE TABLE monitoring_scan_items AS SELECT * FROM {csv('scan_items')}")
step("monitoring_imagery_runs", f"CREATE TABLE monitoring_imagery_runs AS SELECT * FROM {csv('imagery_runs')}")
step("monitoring_imagery_tiles", f"CREATE TABLE monitoring_imagery_tiles AS SELECT * FROM {csv('imagery_tiles')}")
step("monitoring_alerts", f"CREATE TABLE monitoring_alerts AS SELECT alert_id, change_run_id, location_id, severity, is_read, created_at FROM {csv('alerts')}")
missing = c.execute("SELECT count(*) FROM monitoring_change_features f LEFT JOIN monitoring_change_runs r USING (change_run_id) WHERE r.change_run_id IS NULL").fetchone()[0]
steps["_fortress_features_without_run"] = missing
steps["_rows_fortress"] = c.execute("SELECT count(*) FROM monitoring_change_features").fetchone()[0]
steps["_rows_legacy"] = c.execute("SELECT count(*) FROM change_features").fetchone()[0]
c.execute("CHECKPOINT")
c.close()
steps["_file_mb"] = round(os.path.getsize(out) / 1e6, 1)
print(json.dumps(steps, indent=1))
