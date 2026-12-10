"""Severity for real events (store/events.parquet from group/): one row per (event_id, domain) -> store/severity.parquet.
Attention uses the true mention counts (n_items, n_unique_sources). EVENTS_FILE env overrides the input (used for testing)."""
import os
for _v in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ.setdefault(_v, "4")
import sys, json, pathlib
import numpy as np, pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from severity import score as SC

ev_p = pathlib.Path(os.environ.get("EVENTS_FILE", config.STORE / "events.parquet"))
out_p = pathlib.Path(os.environ.get("SEVERITY_OUT", config.STORE / "severity.parquet"))
E = pd.read_parquet(ev_p)
items = pd.read_parquet(os.environ.get("ITEMS_FILE", config.STORE / "items.parquet")).set_index("item_uid")
bw = None
rows = []
for r in E.to_dict("records"):
    mem = [u for u in json.loads(r["member_item_uids"]) if u in items.index]
    if not mem:
        continue
    top = items.loc[mem].sort_values("text", key=lambda s: -s.str.len()).head(3)
    doms = r.get("domains"); doms = json.loads(doms) if isinstance(doms, str) else doms
    srcs = r.get("sources"); srcs = json.loads(srcs) if isinstance(srcs, str) else (srcs or [])
    x = {"item_uid": r["event_id"], "headline": r.get("headline") or top.iloc[0].headline, "event_summary": r.get("summary") or "", "text": "\n".join(top.text.str[:3000]),
         "primary_domain": r["primary_domain"], "topic_id": r.get("topic_id"), "domains": [{"domain": d["domain"], "role": "primary" if d["domain"] == r["primary_domain"] else "secondary"} for d in (doms or [])],
         "frame": top.iloc[0].frame, "casualties": r.get("casualties"), "published_date": r.get("date"), "n_items": int(r.get("n_items") or len(mem)),
         "n_unique_sources": int(r.get("n_unique_sources") or max(len(set(srcs)), 1)), "src_tier": float(np.mean([SC.source_tier(s) for s in srcs])) if srcs else 0.5, "source": None}
    rows.append(x)
X = pd.DataFrame(rows)
Z = SC.score_items(X)
Z["A"] = SC.attention(Z); Z["P"] = SC.priority(Z.S, Z.A, Z.is_primary)
Z["S_domain_pct"] = (Z.groupby("domain").S.rank(pct=True) * 100).round(1)
Z.to_parquet(out_p, index=False)
print("events scored:", Z.event_id.nunique(), "rows:", len(Z), "->", out_p)
print(pd.crosstab(Z[Z.is_primary].domain, Z[Z.is_primary].level))
