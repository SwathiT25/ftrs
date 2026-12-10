"""Recompute event-level casualties from member items with the context-aware parser (severity/casualty.py).
Reads events + items (ENV: EVENTS_FILE, ITEMS_FILE), writes EVENTS_OUT (never overwrites the input) plus a change log CAS_LOG.
killed/injured per item = max current count in headline + summary + first sentences; per event killed = max over items (a toll rises across updates), median kept."""
import os, sys, json, pathlib
for _v in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ.setdefault(_v, "2")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import numpy as np, pandas as pd
import config
from severity import casualty as C

ev_p = pathlib.Path(os.environ["EVENTS_FILE"]); it_p = pathlib.Path(os.environ["ITEMS_FILE"]); out_p = pathlib.Path(os.environ["EVENTS_OUT"])
log_p = pathlib.Path(os.environ.get("CAS_LOG", str(out_p.with_suffix(".cas_changes.json"))))
E = pd.read_parquet(ev_p); I = pd.read_parquet(it_p).set_index("item_uid")
per_item = {}
for u, r in I.iterrows():
    c = C.item_counts(r.get("headline"), r.get("event_summary"), r.get("text"), r.get("published_date"))
    per_item[u] = {"killed": max(c["lead"]["killed"], c["all"]["killed"]), "injured": max(c["lead"]["injured"], c["all"]["injured"]), "killed_lead": c["lead"]["killed"], "injured_lead": c["lead"]["injured"], "dropped": c["dropped"]}
rows, changes = [], []
for r in E.to_dict("records"):
    mem = [u for u in json.loads(r["member_item_uids"]) if u in per_item]
    kill = [per_item[u]["killed"] for u in mem if per_item[u]["killed"] > 0]; hurt = [per_item[u]["injured"] for u in mem if per_item[u]["injured"] > 0]
    old = json.loads(r["casualties"]) if isinstance(r["casualties"], str) else (r["casualties"] or {})
    kl = [per_item[u]["killed_lead"] for u in mem if per_item[u]["killed_lead"] > 0]; hl = [per_item[u]["injured_lead"] for u in mem if per_item[u]["injured_lead"] > 0]
    new = {"killed_lead": max(kl) if kl else None, "injured_lead": max(hl) if hl else None, "killed": max(kill) if kill else None, "killed_median": float(np.median(kill)) if kill else None,
           "injured": max(hurt) if hurt else None, "injured_median": float(np.median(hurt)) if hurt else None}
    if (old.get("killed") or 0) != (new["killed"] or 0) or (old.get("injured") or 0) != (new["injured"] or 0):
        changes.append({"event_id": r["event_id"], "headline": str(r.get("headline"))[:100], "killed_old": old.get("killed"), "killed_new": new["killed"], "injured_old": old.get("injured"), "injured_new": new["injured"],
                        "dropped": [d for u in mem for d in per_item[u]["dropped"] if d["cat"] in ("killed", "injured")][:4]})
    r = dict(r); r["casualties"] = json.dumps(new); rows.append(r)
pd.DataFrame(rows).to_parquet(out_p, index=False)
json.dump(changes, open(log_p, "w"), indent=1, default=str)
print(f"events {len(E)}  casualty fields changed {len(changes)} -> {out_p}")
