"""Make a K-times larger change_features export (more scan history, same kind of polygons): every polygon is copied K-1 more times, shifted by a fixed offset of a degree or two,
with its run key suffixed so the keys stay unique. Written by DuckDB so every engine loads the identical CSV.   usage: make_scaled.py <export dir> <out export dir> <K>"""
import os
import sys

import duckdb

src, out, k = sys.argv[1], sys.argv[2], int(sys.argv[3])
os.makedirs(out, exist_ok=True)
for name in os.listdir(src):
    if name != "change_features.csv" and not os.path.exists(f"{out}/{name}"):
        os.symlink(f"{src}/{name}", f"{out}/{name}")
c = duckdb.connect()
c.execute("INSTALL spatial; LOAD spatial;")
c.execute(f"""COPY (
  SELECT src, CASE WHEN i = 0 THEN run_key ELSE run_key || '~' || i END AS run_key, location_id, feature_index, feature_class, area_sq_m, after_date,
         ST_AsText(CASE WHEN i = 0 THEN g ELSE ST_Affine(g, 1, 0, 0, 1, dx, dy) END) AS geometry_wkt
  FROM (SELECT *, ST_GeomFromText(geometry_wkt) AS g FROM read_csv('{src}/change_features.csv', header=true, quote='"', escape='"', sample_size=100000, max_line_size=10000000, strict_mode=false))
  CROSS JOIN (SELECT i, ((i * 0.731) % 4.0 - 2.0) AS dx, ((i * 0.419) % 3.0 - 1.5) AS dy FROM range({k}) t(i))
) TO '{out}/change_features.csv' (HEADER, DELIMITER ',')""")
print(c.execute(f"SELECT count(*) FROM read_csv('{out}/change_features.csv', header=true, quote='\"', escape='\"', max_line_size=10000000, strict_mode=false)").fetchone()[0], "polygons")
