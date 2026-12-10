"""Run the existing M2 GLiNER (norm/dynamic.py) on a domain-balanced item sample; used to cross-check the rule-based number parsing in severity/extract.py."""
import sys, json, pathlib
import pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from norm import dynamic as DY

I = pd.read_parquet(config.STORE / "items.parquet")
I = I[(I.primary_domain.isin(["D01", "D03", "D04", "D05", "D06", "D07", "D08", "D09"])) & (I.tier == "A")]
S = pd.concat([g.sample(min(len(g), 50), random_state=3) for _, g in I.groupby("primary_domain")])
out = []
for k in range(0, len(S), 32):
    ch = S.iloc[k:k + 32]
    res = DY.extract([t[:6000] for t in ch.text], [[d] for d in ch.primary_domain], batch=4)
    out += [json.dumps(r) for r in res]
    print("done", k + len(ch), "/", len(S), flush=True)
S = S.assign(entities=out)[["item_uid", "primary_domain", "entities"]]
S.to_parquet(config.STORE / "severity_entities_sample.parquet", index=False)
