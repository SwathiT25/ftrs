import duckdb, json, time
s = json.load(open("/b/samples.json"))
b = s["viewports"][[k for k in s["viewports"] if k.startswith("medium")][0]][0]
c = duckdb.connect("/b/duck_spatial.duckdb", read_only=True); c.execute("INSTALL spatial; LOAD spatial;")
print("threads", c.execute("select current_setting('threads')").fetchone(), "memory", c.execute("select current_setting('memory_limit')").fetchone())
def t(label, sql, p=None):
    for _ in range(2): c.execute(sql, p or []).fetchall()
    t0 = time.perf_counter(); n = 5
    for _ in range(n): c.execute(sql, p or []).fetchall()
    print(f"{label:60s} {(time.perf_counter()-t0)/n*1000:8.1f} ms")
x0,y0,x1,y1 = b
t("W4 param envelope", "SELECT count(*), count(DISTINCT imagery_run_id) FROM imagery_tiles WHERE ST_Intersects(geom, ST_MakeEnvelope(?,?,?,?))", b)
t("W4 literal envelope", f"SELECT count(*), count(DISTINCT imagery_run_id) FROM imagery_tiles WHERE ST_Intersects(geom, ST_MakeEnvelope({x0},{y0},{x1},{y1}))")
t("W4 plain count(*) literal", f"SELECT count(*) FROM imagery_tiles WHERE ST_Intersects(geom, ST_MakeEnvelope({x0},{y0},{x1},{y1}))")
t("W4 bbox columns (no spatial fn)", f"SELECT count(*), count(DISTINCT imagery_run_id) FROM imagery_tiles WHERE ST_XMax(geom) >= {x0} AND ST_XMin(geom) <= {x1} AND ST_YMax(geom) >= {y0} AND ST_YMin(geom) <= {y1}")
for q in ("EXPLAIN SELECT count(*) FROM imagery_tiles WHERE ST_Intersects(geom, ST_MakeEnvelope(?,?,?,?))",):
    print(c.execute(q, b).fetchall()[0][1][:700])
print(c.execute(f"EXPLAIN SELECT count(*) FROM imagery_tiles WHERE ST_Intersects(geom, ST_MakeEnvelope({x0},{y0},{x1},{y1}))").fetchall()[0][1][:900])
ids = s["place_sets"][0]
print(c.execute("EXPLAIN SELECT p.location_id, count(*) FROM places p JOIN change_features f ON ST_Intersects(p.geom, f.geom) WHERE p.location_id = ANY(?) GROUP BY 1", [ids]).fetchall()[0][1][:1500])
t("W5c as benchmarked", "SELECT p.location_id, count(*) FROM places p JOIN change_features f ON ST_Intersects(p.geom, f.geom) WHERE p.location_id = ANY(?) GROUP BY 1", [ids])
t("W5c via bbox prefilter (&& style)", "SELECT p.location_id, count(*) FROM places p JOIN change_features f ON ST_Intersects(p.geom, f.geom) WHERE p.location_id = ANY(?) AND p.location_id IN (SELECT unnest(?)) GROUP BY 1", [ids, ids])
