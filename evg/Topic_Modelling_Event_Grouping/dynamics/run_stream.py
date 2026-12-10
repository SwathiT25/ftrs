"""Dynamics for the real stream run (store/run_stream/): kinds domain, location, actor, event, story -> metrics_daily / metrics_entity_summary / metrics_outlook / top_movers.
Short stream: expanding baseline (>= MIN_HIST days) and an insufficient_history flag. Items counted: zone == in_scope."""
import os
for _v in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ.setdefault(_v, "4")
import sys, json, pathlib, time
import numpy as np, pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from dynamics import metrics as DM
from severity import score as SC

D = pathlib.Path(os.environ.get("RUN_DIR", config.STORE / "run_stream")); MIN_HIST = 5       # RUN_DIR: the run directory (run_daily.py sets it)
I = pd.read_parquet(D / "items_enriched.parquet"); I = I[(I.zone == "in_scope") & I.published_date.notna()].copy()
I["date"] = I.published_date.astype(str).str[:10]
E = pd.read_parquet(D / "events.parquet"); SV = pd.read_parquet(D / "severity.parquet")
ST = pd.read_parquet(D / "stories.parquet"); SE = pd.read_parquet(D / "stories_events.parquet")
if "event_id" not in SE.columns:                       # a short run can have no multi-event story: the stories tables are then empty and carry no columns
    SE = pd.DataFrame({"event_id": pd.Series(dtype=str), "story_id": pd.Series(dtype=str)})
if "story_id" not in ST.columns:
    ST = pd.DataFrame({"story_id": pd.Series(dtype=str), "title": pd.Series(dtype=str)})
start, end = pd.Timestamp(I.date.min()), pd.Timestamp(I.date.max())
print("in-scope items", len(I), "| events", len(E), "| stories", len(ST), "| window", start.date(), end.date(), flush=True)
# item -> event, event severity (primary row, and per domain)
i2e = {}
for r in E.itertuples():
    for u in json.loads(r.member_item_uids):
        i2e[u] = r.event_id
svp = SV[SV.is_primary].set_index("event_id"); svd = SV.set_index(["event_id", "domain"])
def sev(eid, dom=None):
    try:
        r = svd.loc[(eid, dom)] if dom else svp.loc[eid]
        return float(r.S), float(r.killed), str(r["mode"]), float(r.tier)
    except KeyError:
        return np.nan, 0.0, "factual", SC.source_tier(None)
def frame_of(x):
    return json.loads(x) if isinstance(x, str) else {}
obs = {k: [] for k in ("domain", "location", "actor", "event", "story")}
e2s = SE.groupby("event_id").story_id.apply(list).to_dict()
for r in I.itertuples():
    eid = i2e.get(r.item_uid); fr = frame_of(r.frame); doms = json.loads(r.domains) if isinstance(r.domains, str) else []
    s0, k0, md0, t0 = sev(eid) if eid else (np.nan, 0.0, "factual", 0.5)
    base = {"item_uid": r.item_uid, "date": r.date, "source": r.source, "tier": t0, "severity": s0, "killed": k0, "mode": md0}
    for d in doms:
        s, k, md, t = sev(eid, d["domain"]) if eid else (s0, k0, md0, t0)
        obs["domain"].append({**base, "entity_id": d["domain"], "severity": s, "killed": k, "mode": md, "tier": t})
    acts = (fr.get("initiators") or []) + (fr.get("targets") or [])
    geo = next((a["geo"] for a in acts if a.get("geo") and a["geo"].get("country_name")), None)
    if geo:
        obs["location"].append({**base, "entity_id": geo["country_name"], "country": [geo["country_name"]], "admin1": [geo["admin1"]] if geo.get("admin1") else [], "lat": geo.get("lat"), "lon": geo.get("lon")})
    seen = set()
    for a in acts:
        cid = a.get("canonical_id")
        if cid and cid not in seen:
            seen.add(cid); obs["actor"].append({**base, "entity_id": cid, "country": [a["country"]] if a.get("country") else [], "domains": [x["domain"] for x in doms]})
    if eid:
        obs["event"].append({**base, "entity_id": eid})
        for sid in e2s.get(eid, []):
            obs["story"].append({**base, "entity_id": sid})
md, sm, ol = [], [], []
for kind, rows in obs.items():
    if not rows:                                       # e.g. no story in a short run
        print(f"{kind:9s} no observations, skipped", flush=True); continue
    t = time.time(); daily = DM.aggregate_obs(pd.DataFrame(rows))
    m_, s_, o_ = DM.metrics_for_all(daily, kind, min_days=(1 if kind in ("domain", "event", "story") else 3), casualty="cummax" if kind == "event" else "cumsum",
                                    expanding=True, min_hist=MIN_HIST, start=start, end=end)
    md.append(m_); sm.append(s_); ol.append(o_)
    print(f"{kind:9s} obs {len(rows):5d} entities {s_.shape[0]:4d} daily rows {len(m_):6d} outlook rows {len(o_):5d} {time.time()-t:.1f}s", flush=True)
md = pd.concat(md, ignore_index=True); sm = pd.concat(sm, ignore_index=True); ol = pd.concat([o for o in ol if len(o)], ignore_index=True)
md.to_parquet(D / "metrics_daily.parquet", index=False); sm.to_parquet(D / "metrics_entity_summary.parquet", index=False); ol.to_parquet(D / "metrics_outlook.parquet", index=False)
# ---- top movers on the last day
title = ST.set_index("story_id").title.str[:100].to_dict(); ev_head = E.set_index("event_id").headline.str[:100].to_dict()
last = md.date.max(); rows = []
for kind in ("domain", "location", "actor", "story"):
    m = md[md.entity_kind == kind]
    tot = m.groupby("entity_id")["items"].sum()
    L = m[(m.date == last) & m.entity_id.isin(tot[tot >= 2].index)]
    for metric in ("velocity", "acceleration"):
        for rk, r in enumerate(L.sort_values(metric, ascending=False).head(20).itertuples(), 1):
            ser = m[m.entity_id == r.entity_id].sort_values("date")
            rows.append({"entity_kind": kind, "entity_id": r.entity_id, "label": title.get(r.entity_id, r.entity_id) if kind == "story" else r.entity_id, "metric": metric, "rank": rk,
                         "value": float(getattr(r, metric)), "velocity": float(r.velocity), "acceleration": float(r.acceleration), "items_last_day": float(r.items), "total_items": float(tot[r.entity_id]),
                         "burst_z": None if pd.isna(r.burst_z) else float(r.burst_z), "insufficient_history": bool(r.insufficient_history), "severity_ewma": None if pd.isna(getattr(r, "severity_ewma", np.nan)) else float(r.severity_ewma),
                         "dates": json.dumps([str(d.date()) for d in ser.date]), "series_items": json.dumps([float(v) for v in ser["items"]]),
                         "series_severity": json.dumps([None if pd.isna(v) else round(float(v), 1) for v in ser["severity_ewma"]]) if "severity_ewma" in ser else None})
TM = pd.DataFrame(rows); TM.to_parquet(D / "top_movers.parquet", index=False)
print("metrics_daily", md.shape, "| summary", sm.shape, "| outlook", ol.shape, "| top_movers", TM.shape, "| last day", last.date())
print("rows flagged insufficient_history:", int(md.insufficient_history.sum()), "of", len(md), "| burst days:", int(md.burst.sum()))
print(TM.groupby(["entity_kind", "metric"]).size().unstack().to_string())
pd.set_option("display.width", 220); pd.set_option("display.max_colwidth", 60)
print(TM[(TM.metric == "velocity") & (TM["rank"] <= 2)][["entity_kind", "label", "value", "acceleration", "items_last_day", "total_items", "burst_z"]].round(2).to_string(index=False))
