"""Orchestration. Pilot, historical backfill and incremental runs differ ONLY in how articles are
discovered; they then go through exactly the same stages:

  discover -> ingest_docs -> resolve_pending -> cluster (half-day window clusters -> chains, lib/news_story_build.py; ONE clustering)
  -> recompute(AOI panels, aoi_day, event metrics, emerging tests, developments, alerts; an "event" is a chain)

Reliability
  * ingest is committed per published day together with its checkpoint (`checkpoint`)
  * clustering rebuilds only the half-day windows whose article count changed, one transaction per window
  * every write is an upsert on a natural key; a failed run is simply re-run
  * recompute is a pure function of the stored articles, so it is always safe to repeat
"""
from __future__ import annotations

import datetime as dt
import json
import os
import time
from typing import Iterable, Optional

import numpy as np
import pandas as pd

from . import news_aoi as A
from . import news_config as C
from . import news_events as EV
from . import news_geo as G
from . import news_ingest as I
from . import news_metrics as M
from . import news_relevance as NR
from . import news_story_build as V2
from .news_store import Store, now_utc


def legacy_clustering_requested() -> bool:
    """Return whether legacy cluster maintenance is explicitly enabled for a run."""
    value = os.environ.get("NEWS_LEGACY_CLUSTERING", "0").strip().lower()
    return value in {"1", "true", "yes", "on"}


def assert_live_clustering_is_v2_only() -> None:
    """Live orchestration is intentionally isolated from legacy batch clustering."""
    if legacy_clustering_requested():
        raise RuntimeError(
            "Legacy clustering is not part of the live News V2 pipeline. "
            "Use a separately controlled offline/compatibility job instead."
        )


def daterange(d0: dt.date, d1: dt.date) -> list[dt.date]:
    return [d0 + dt.timedelta(days=i) for i in range((d1 - d0).days + 1)]


def as_of_for_day(ctx: I.Ctx, day: dt.date) -> dt.datetime:
    """Evaluation time for a published day: its end, but never in the future."""
    _, e = I.day_bounds(day, ctx.P["day_tz"])
    return min(e, ctx.now)


def scope_aois(ctx: I.Ctx) -> list[tuple[G.AOI, Optional[str]]]:
    """Explicit country list -> that family (pilot). No list (scope 'all') -> every country that has data."""
    if ctx.scope.countries:
        return A.pilot_aois(ctx.geo, ctx.scope.countries)
    return A.live_aois(ctx.store, ctx.geo, ctx.P)


def recompute(ctx: I.Ctx, aois: list[tuple[G.AOI, Optional[str]]], as_of_list: list[dt.datetime],
              event_ids: Optional[set[str]] = None, run_developments: bool = True) -> dict:
    """Recompute every derived metric/alert for the given AOIs. Safe to repeat."""
    P, st = ctx.P, ctx.store
    out = {"aois": len(aois), "panels": [], "emerging": {"candidates": 0, "alerts": 0}, "developments": {},
           "event_metrics": 0}
    M.seed_metric_meta(st)
    for aoi, parent in aois:
        A.register_aoi(st, aoi, parent)
    ev_asof = as_of_list[-1] if as_of_list else ctx.now
    out["event_metrics"] = EV.compute_event_metrics(st, P, ev_asof, event_ids)
    for aoi, _ in aois:
        summ = M.compute_aoi_panel(st, aoi, P, ctx.run_id)
        ctx.recomputed.add(aoi.aoi_id)
        out["panels"].append(summ)
        events = A.aoi_events(st, aoi, P) if aoi.mode == "event" else None
        with st.tx():
            st.delete_where("aoi_day", "aoi_id = ?", [aoi.aoi_id])
            st.upsert("aoi_day", M.compute_aoi_day(st, aoi, P, events))
        if aoi.mode == "event" and as_of_list:
            r = EV.emerging_tests(st, aoi, P, as_of_list, ctx.run_id)
            out["emerging"]["candidates"] += r["candidates"]
            out["emerging"]["alerts"] += r["alerts"]
    if run_developments and as_of_list:
        out["developments"] = EV.detect_developments(ctx, [a for a, _ in aois], as_of_list)
    return out


_REF_CACHE: dict = {}


def get_reference():
    """The ground-truth reference matrix (loaded once per process, reloaded if the file changed). None when not built."""
    p = NR.REFERENCE_FILE
    if not p.exists():
        return None
    key = (str(p), p.stat().st_mtime)
    if _REF_CACHE.get("key") != key:
        _REF_CACHE.clear()
        _REF_CACHE.update(key=key, ref=NR.load_reference(p))
    return _REF_CACHE["ref"]


def build_chains(ctx: I.Ctx) -> dict:
    """The single clustering stage: bring the half-day window clusters, links, chains and episodes up to date (also scores each cluster's
    relevance). Only windows whose article count changed are rebuilt, so a cycle with nothing new reads nothing from OpenSearch."""
    st = ctx.store
    first = st.scalar("SELECT min(window_start) FROM v2_window_done")
    if first is None:                                       # fresh store: the whole stored history
        first = st.scalar("SELECT min(published_at) FROM article_fact")
    if first is None:
        return {"windows": 0, "note": "no articles", "touched": set()}
    b = V2.Builder(st, ctx.pg, ctx.osc, ref=get_reference(), run_id=f"v2_{ctx.run_id}")
    res = b.run(pd.Timestamp(first), ctx.now)
    for k in ("windows", "clusters", "chains", "events", "episodes", "no_vector"):
        if res.get(k):
            ctx.bump(f"chain_{k}", int(res[k]))
    res = {k: v for k, v in res.items() if isinstance(v, (int, float))}
    res["touched"] = set(b.touched_chains)
    return res


def process_new_articles(ctx: I.Ctx) -> dict:
    """Stages shared by every mode after docs have been ingested."""
    assert_live_clustering_is_v2_only()
    pend = I.resolve_pending(ctx)
    run_v2 = not ctx.scheduled_v2
    if ctx.scheduled_v2:
        hours = os.environ.get("NEWS_V2_CLUSTER_IST_HOURS", "0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23")      # hours of the day in IST (default: every hour)
        allowed = {int(v.strip()) for v in hours.split(",") if v.strip().isdigit()}
        now_hour = ctx.now.astimezone(dt.timezone(dt.timedelta(hours=5, minutes=30))).hour
        run_v2 = now_hour in allowed
    cl = build_chains(ctx) if run_v2 else {
        "windows": 0, "clusters": 0, "chains": 0, "events": 0,
        "episodes": 0, "no_vector": 0, "note": "not a scheduled V2 UTC boundary", "touched": set(),
    }
    ctx.touched.update(cl.get("touched", set()))
    return {"pending": {k: v for k, v in pend.items() if k != "new_keys"},
            "cluster": {k: v for k, v in cl.items() if k != "touched"}, "touched": cl.get("touched", set())}


def run_range(ctx: I.Ctx, d0: dt.date, d1: dt.date, force_days: bool = False,
              max_days: Optional[int] = None, run_developments: bool = True) -> dict:
    """Pilot / historical backfill: process published days d0..d1 (inclusive), resumably."""
    days = daterange(d0, d1)
    T = {"t0": time.monotonic()}
    done_days, skipped = [], 0
    for d in days:
        if max_days is not None and len(done_days) >= max_days:
            break
        r = I.ingest_day(ctx, d, force=force_days)
        if r.get("skipped"):
            skipped += 1
        else:
            done_days.append(d)
        I.measure_corpus_day(ctx, d)
    T["ingest"] = time.monotonic()
    proc = process_new_articles(ctx)
    T["cluster"] = time.monotonic()
    processed_days = [d for d in days if ctx.store.stage_done("ingest", ctx.scope.name, d)]
    as_of_list = [as_of_for_day(ctx, d) for d in processed_days]
    aois = scope_aois(ctx)
    rec = recompute(ctx, aois, as_of_list, event_ids=None, run_developments=run_developments)
    for d in processed_days:
        ctx.store.mark_stage("recompute", ctx.scope.name, d, "done", ctx.run_id)
    T["recompute"] = time.monotonic()
    timings = {"ingest_s": round(T["ingest"] - T["t0"], 1), "cluster_s": round(T["cluster"] - T["ingest"], 1),
               "recompute_s": round(T["recompute"] - T["cluster"], 1)}
    return {"timings": timings, "days_requested": len(days), "days_ingested": len(done_days), "days_skipped_done": skipped,
            "days_remaining": len(days) - len(processed_days), "process": {k: v for k, v in proc.items() if k != "touched"},
            "recompute": _slim(rec)}


def run_incremental(ctx: I.Ctx, since: Optional[dt.datetime] = None, run_developments: bool = True) -> dict:
    """Newly ingested articles only (OpenSearch `ingested_at` watermark with overlap). Not a
    streaming system: it processes whatever arrived since the last run, when invoked."""
    st = ctx.store
    key = f"ingest_wm:{ctx.scope.name}"
    wm_s = st.get_kv(key)
    if since is None:
        if wm_s is None:
            raise RuntimeError("no ingest watermark for this scope yet; pass --since <ISO time> for the first "
                               "incremental run (a bounded start, so nothing scans the whole corpus by accident)")
        since = dt.datetime.fromisoformat(wm_s) - dt.timedelta(hours=ctx.P["incremental_overlap_hours"])
    docs = I.discover_incremental(ctx, since)
    with st.tx():
        res = I.ingest_docs(ctx, docs)
    ctx.new_keys.update(map(tuple, res["new_keys"]))
    if docs:
        mx = max((d["ingested_at"] for d in docs if d.get("ingested_at")), default=None)
        if mx is not None:
            st.set_kv(key, mx.isoformat())
    proc = process_new_articles(ctx)
    # AOIs affected by the new articles (any AOI whose membership could change)
    new_keys = res["new_keys"]
    aois = scope_aois(ctx)
    affected = _affected_aois(st, aois, new_keys)
    if not new_keys and not proc["touched"] and not proc["pending"].get("resolved"):
        return {"new_articles": 0, "note": "nothing new", "process": proc["pending"]}
    rec = recompute(ctx, affected or [], [ctx.now], event_ids=proc["touched"] or None,
                    run_developments=run_developments) if affected else {"note": "no AOI affected"}
    return {"new_articles": len(new_keys), "affected_aois": len(affected), "since": since.isoformat(),
            "process": {"pending": proc["pending"], "cluster": proc["cluster"]}, "recompute": _slim(rec)}


def _affected_aois(st: Store, aois, new_keys) -> list:
    if not new_keys:
        return []
    k = pd.DataFrame(new_keys, columns=["source_table", "article_id"])
    st.con.register("_nk", k)
    try:
        g = st.df("""SELECT g.* FROM article_geo g JOIN _nk USING (source_table, article_id)""")
    finally:
        st.con.unregister("_nk")
    return [(a, p) for a, p in aois if len(g) and G.aoi_mask(a, g).any()]


def _slim(rec: dict) -> dict:
    d = dict(rec)
    if "panels" in d:
        d["panels"] = {"n": len(d["panels"]), "supported": sum(1 for p in d["panels"] if p["supported"]),
                       "alerts": sum(p["n_alerts"] for p in d["panels"]),
                       "tests": sum(p["n_tests"] for p in d["panels"])}
    return d


def export_alerts(st: Store, path, aoi_id: Optional[str] = None) -> int:
    """Write active alerts as JSON, same shape family as UI/data/geo_alerts.json so the reference
    notify_poller pattern can consume it."""
    q = "SELECT * FROM alert WHERE status = 'active'"
    args = []
    if aoi_id:
        q += " AND aoi_id = ?"
        args.append(aoi_id)
    df = st.df(q + " ORDER BY as_of DESC, q", args)
    for c in ("as_of", "first_seen_at", "last_seen_at", "retracted_at", "day"):
        if c in df:
            df[c] = df[c].astype(str)
    from pathlib import Path
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps({"generated_at": now_utc().isoformat(), "alerts": df.to_dict("records")},
                                     default=str, indent=1))
    return len(df)
