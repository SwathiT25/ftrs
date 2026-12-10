"""Score every non-D00 item of the dev store as its own event: severity.parquet (event_id, domain, S, level, factors, A, P, S_domain_pct). Items are events until group/ produces events.parquet."""
import os
for _v in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ.setdefault(_v, "4")
import sys, json, pathlib, time
import numpy as np, pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from severity import score as SC

ev = config.STORE / "events.parquet"
I = pd.read_parquet(config.STORE / "items.parquet")
I = I[I.primary_domain.notna() & (I.primary_domain != "D00")].reset_index(drop=True)
ents = None
p = config.STORE / "severity_entities_sample.parquet"
if p.exists():
    ents = pd.read_parquet(p)
t = time.time(); infos = {}
Z = SC.score_items(I, cut=SC.DEFAULT_CUTS, infos=infos, with_entities=ents)
print("pass 1", len(I), "items ->", len(Z), "rows", round(time.time() - t), "s", flush=True)
if not SC.levels_path().exists():
    print("calibrated cuts", SC.calibrate_levels(Z[Z.is_primary].S.values))
Z = SC.score_items(I, cut=SC.cuts(), infos=infos, with_entities=ents)
Z["A"] = SC.attention(Z)
Z["P"] = SC.priority(Z.S, Z.A, Z.is_primary)
Z["S_domain_pct"] = (Z.groupby("domain").S.rank(pct=True) * 100).round(1)
Z.to_parquet(config.STORE / ("severity_items.parquet" if SC.weights_mode() == "bt" else "severity_items_default.parquet"), index=False)
if not ev.exists() and SC.weights_mode() == "bt":               # items are the events until group/ writes events.parquet
    Z.to_parquet(config.STORE / "severity.parquet", index=False)
P = Z[Z.is_primary]
print("cuts", SC.cuts())
print(pd.crosstab(P.domain, P.level))
print("floors applied:", P.floor.value_counts().to_dict())
print("modes:", P["mode"].value_counts().to_dict())
