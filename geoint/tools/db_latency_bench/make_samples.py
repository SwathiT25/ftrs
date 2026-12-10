"""Draw the request sets ONCE from the data (fixed seed), so every engine answers exactly the same requests. Usage: make_samples.py <pg host> <pg user> <out.json>"""
import json
import os
import random
import sys

import psycopg

host, user, out = sys.argv[1:4]
rnd = random.Random(20261115)
conn = psycopg.connect(host=host, user=user, password=os.environ["BENCH_PG_PASSWORD"], dbname="bench", autocommit=True)
q = lambda sql, *a: conn.execute(sql, a).fetchall()

runs = [((k, src), n) for k, src, n in q("SELECT run_key, src, count(*) n FROM change_features GROUP BY run_key, src")]
small = [r for r in runs if r[1] <= 5]
medium = [r for r in runs if 6 <= r[1] <= 50]
large = [r for r in runs if r[1] > 50]
pick = lambda rows, k: [list(r[0]) for r in rnd.sample(rows, min(k, len(rows)))]   # [run_key, src]
samples = {
    "runs_small": pick(small, 80), "runs_medium": pick(medium, 80), "runs_large": pick(large, 40),
    "run_buckets": {"small(1-5)": len(small), "medium(6-50)": len(medium), "large(>50)": len(large), "total": len(runs)},
}
cent = q("SELECT ST_X(ST_Centroid(geom)), ST_Y(ST_Centroid(geom)) FROM change_features WHERE id %% 37 = 0")
rnd.shuffle(cent)
def boxes(half, k):
    return [[x - half, y - half, x + half, y + half] for x, y in cent[:k]]
samples["viewports"] = {"small_0.02deg(~4km)": boxes(0.01, 80), "medium_0.2deg(~40km)": boxes(0.1, 80), "large_2deg(~400km)": boxes(1.0, 40)}
pl = q("SELECT ST_X(ST_Centroid(geom)), ST_Y(ST_Centroid(geom)), location_id FROM places")
rnd.shuffle(pl)
samples["points_on_places"] = [[x, y] for x, y, _ in pl[:100]]
lo, hi = q("SELECT min(ST_X(ST_Centroid(geom))), max(ST_X(ST_Centroid(geom))) FROM places")[0], None
samples["points_random"] = [[rnd.uniform(72.5, 103.4), rnd.uniform(27.1, 43.9)] for _ in range(100)]
samples["places"] = [r[0] for r in q("SELECT location_id FROM places ORDER BY random() LIMIT 150")]
samples["place_sets"] = [rnd.sample(samples["places"], 5) for _ in range(20)]
samples["cutoff_date"] = str(q("SELECT max(after_date) - 90 FROM change_runs")[0][0])
json.dump(samples, open(out, "w"))
print({k: (len(v) if hasattr(v, "__len__") else v) for k, v in samples.items()})
