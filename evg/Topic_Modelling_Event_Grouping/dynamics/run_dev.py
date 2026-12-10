"""Build metrics_daily / entity summary / outlook from the dev store (items as observations) joined with severity.parquet.
Kinds: domain, location (country), actor (canonical id); event + story when store/events.parquet / story_events.parquet exist (output of group/ and story/)."""
import os
for _v in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ.setdefault(_v, "4")
import sys, json, pathlib, time
import numpy as np, pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from dynamics import metrics as DM
from severity import factors as FA, score as SC

S = config.STORE
I = pd.read_parquet(S / "items.parquet"); Z = pd.read_parquet(S / "severity.parquet")
I = I[I.published_date.notna()].set_index("item_uid")
Z = Z[Z.event_id.isin(I.index)]
g, A = FA.geo(), FA.actors()
rows_dom, rows_loc, rows_act, rows_ev = [], [], [], []
prim = Z[Z.is_primary].set_index("event_id")
for r in Z.itertuples():
    it = I.loc[r.event_id]
    base = {"item_uid": r.event_id, "date": str(it.published_date)[:10], "source": it.source or it.source_table, "tier": r.tier, "severity": r.S, "killed": r.killed, "mode": r.mode, "domains": [r.domain]}
    rows_dom.append({**base, "entity_id": r.domain})
for uid, r in prim.iterrows():
    it = I.loc[uid]
    fr = it.frame if isinstance(it.frame, str) else None
    fr = json.loads(fr) if fr else {}
    acts = (fr.get("initiators") or []) + (fr.get("targets") or [])
    country = admin1 = lat = lon = None
    for a in acts:
        loc = a.get("location")
        loc = loc.get("name") if isinstance(loc, dict) else loc
        if loc:
            gg = g.geocode(loc)
            if gg and gg.get("country_name"):
                country, admin1, lat, lon = gg["country_name"], gg.get("admin1") or None, gg.get("lat"), gg.get("lon"); break
    base = {"item_uid": uid, "date": str(it.published_date)[:10], "source": it.source or it.source_table, "tier": r.tier, "severity": r.S, "killed": r.killed, "mode": r.mode, "domains": [r.domain]}
    if country:
        rows_loc.append({**base, "entity_id": country, "country": [country], "admin1": [admin1] if admin1 else [], "lat": lat, "lon": lon})
    ids = set()
    for a in acts:
        cid, typ, iso = A.canonical(a.get("name"), a.get("location") if isinstance(a.get("location"), str) else None)
        if cid and cid not in ids:
            ids.add(cid); rows_act.append({**base, "entity_id": cid, "country": [country] if country else []})
WINDOW_DAYS = int(os.environ.get("DYN_WINDOW_DAYS", "180"))           # operating window: daily dynamics only make sense on the dense recent stream
cut = (pd.to_datetime(I.published_date.astype(str).str[:10]).max() - pd.Timedelta(days=WINDOW_DAYS)).date().isoformat()
print("window start", cut, "(items before it are history, not part of the daily stream)")
out = {}
for kind, rows, key_min in (("domain", rows_dom, 1), ("location", rows_loc, 3), ("actor", rows_act, 3)):
    rows = [r for r in rows if r["date"] >= cut]
    if not rows:
        continue
    t = time.time(); daily = DM.aggregate_obs(pd.DataFrame(rows))
    md, sm, ol = DM.metrics_for_all(daily, kind, min_days=key_min, casualty="cumsum" if kind != "event" else "cummax")
    out[kind] = (md, sm, ol); print(kind, "entities", sm.shape[0], "daily rows", len(md), "outlook rows", len(ol), round(time.time() - t, 1), "s", flush=True)
# events / stories from the group/ and story/ forks, when available
ev_p = S / "events.parquet"
if ev_p.exists():
    E = pd.read_parquet(ev_p)
    items_all = pd.read_parquet(S / "items.parquet").set_index("item_uid")
    rows = []
    for r in E.itertuples():
        for u in json.loads(r.member_item_uids):
            if u in items_all.index and pd.notna(items_all.loc[u, "published_date"]) and str(items_all.loc[u, "published_date"])[:10] >= cut:
                it = items_all.loc[u]
                s_ = Z[(Z.event_id == u) & Z.is_primary]
                rows.append({"entity_id": r.event_id, "item_uid": u, "date": str(it.published_date)[:10], "source": it.source or it.source_table, "tier": SC.source_tier(it.source),
                             "severity": float(s_.S.iloc[0]) if len(s_) else np.nan, "killed": float(s_.killed.iloc[0]) if len(s_) else 0.0, "mode": s_["mode"].iloc[0] if len(s_) else "factual"})
    if rows:
        daily = DM.aggregate_obs(pd.DataFrame(rows)); out["event"] = DM.metrics_for_all(daily, "event", casualty="cummax"); print("event entities", out["event"][1].shape[0])
else:
    print("events.parquet not present yet: event/story kinds skipped (the same functions apply once it exists)")
md = pd.concat([v[0] for v in out.values()], ignore_index=True); sm = pd.concat([v[1] for v in out.values()], ignore_index=True)
ol = pd.concat([v[2] for v in out.values() if len(v[2])], ignore_index=True)
md.to_parquet(S / "metrics_daily.parquet", index=False); sm.to_parquet(S / "metrics_entity_summary.parquet", index=False); ol.to_parquet(S / "metrics_outlook.parquet", index=False)
print("metrics_daily", md.shape, "| columns:", list(md.columns))
print(sm.groupby("entity_kind").agg(entities=("entity_id", "size"), median_days_active=("days_active", "median"), max_peak=("peak_items", "max")).to_string())
