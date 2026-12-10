"""Dynamic entities (existing clean M2 GLiNER) for the in-scope + review items of a run directory."""
import sys, json, time, pathlib
import pandas as pd
ROOT = pathlib.Path(__file__).resolve().parent; sys.path.insert(0, str(ROOT))
from norm import dynamic as DY
out = pathlib.Path(sys.argv[1])
O = pd.read_parquet(out / "items_cls.parquet"); live = O[O.zone != "auto_d00"].reset_index(drop=True)
t = time.time()
ex = DY.extract(list(live.text), [[r.primary_domain] + [p["domain"] for p in json.loads(r.secondary)] for r in live.itertuples()])
pd.DataFrame({"item_uid": live.item_uid, "entities": [json.dumps(e) for e in ex]}).to_parquet(out / "entities.parquet", index=False)
n = sum(len(e) for e in ex)
print(f"{len(live)} items, {n} entities, {time.time()-t:.0f}s")
from collections import Counter
print(Counter(e["type"] for x in ex for e in x).most_common(12))
