#!/usr/bin/env python3
"""Fix locations and rebuild chains IN PLACE (no copies, no new tables, no extra storage beyond what PostgreSQL itself reuses).

  python scripts/news_inplace.py geo   --since 2026-10-12     re-derive article_geo from the GDELT fields (OpenSearch, READ-ONLY) and update the rows that change
  python scripts/news_inplace.py build --start 2026-10-13     rebuild window clusters -> chains -> episodes with the new locations + blob control
  python scripts/news_inplace.py check                        numbers about the result
  python scripts/news_inplace.py unhold                       clear the dashboard hold (normally cleared by `build` itself)
  python scripts/news_inplace.py article [--batch N]          ONE-TIME: fold the six per-article tables into the single `article` table, in place
                                                              (engine stopped; resumable; verified row by row before the old tables are dropped)

Safety: the dashboard keeps serving the data it has already loaded while `build` runs (state key `v2_rebuild`; it also expires by itself after 3 h).
`geo` writes a rollback file (old values of every row it changes). Only our own `news_engine` tables are written; sources and OpenSearch are only read.
Switching the blob control off (to get the previous clustering back): news_config v2_template_ratio=0, v2_template_ratio_few=0, v2_chain_max_days=9999.
"""
import os

_threads = os.environ.get("NEWS_V2_THREADS", "8")
for _k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_k, _threads)
os.environ.setdefault("NEWS_CLUSTER_DEVICE", "cpu")
try:
    os.nice(19)
except OSError:
    pass

import argparse  # noqa: E402
import sys  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import news_chains as CH  # noqa: E402
from lib import news_config as C  # noqa: E402
from lib import news_geo as G  # noqa: E402
from lib import news_ingest as I  # noqa: E402
from lib import news_relevance as NR  # noqa: E402
from lib import news_sources as NS  # noqa: E402
from lib import news_v2 as V2  # noqa: E402
from lib.news_store import Store  # noqa: E402

GEO_COLS = ["ev_country_iso", "ev_adm1_code", "ev_place", "ev_lat", "ev_lon", "ev_precision", "geo_source", "geo_inconsistent", "geo_snapped",
            "loc_status", "country_code_unmapped", "mention_countries_iso", "geo_scores"]


def say(m):
    print(f"[inplace {time.strftime('%H:%M:%S')}] {m}", flush=True)


def _same(old, new) -> bool:
    """Did the article's location (what the product uses) stay the same?"""
    def n(v):
        return None if v is None or (isinstance(v, float) and np.isnan(v)) else v
    for k in ("ev_country_iso", "ev_place", "loc_status"):
        if n(old.get(k)) != n(new.get(k)):
            return False
    return sorted(old.get("mention_countries_iso") or []) == sorted(new.get("mention_countries_iso") or [])


def geo(a):
    st = Store()                                             # (runs the additive DDL once: article_geo.geo_scores)
    osc, geo_ = NS.ReadOnlyOpenSearch(), G.GeoIndex()
    df = st.df("SELECT f.source_table, f.article_id, f.os_id, g.ev_country_iso, g.ev_place, g.loc_status, g.mention_countries_iso "
               "FROM article_fact f JOIN article_geo g USING (source_table, article_id) "
               "WHERE f.published_at >= ? AND NOT COALESCE(f.is_duplicate, false) AND f.os_id IS NOT NULL ORDER BY f.published_at, f.source_table, f.article_id", [a.since])
    n, B, t0, miss, changed = len(df), a.batch, time.time(), 0, 0
    ck = Path(os.environ.get("NEWS_STATE_DIR", "/state")) / "inplace_geo.ckpt"
    start = int(ck.read_text()) if (ck.exists() and a.resume) else 0
    rb = Path(os.environ.get("NEWS_ROLLBACK_DIR", "/state")) / f"geo_rollback_{time.strftime('%Y%m%d')}.csv"
    say(f"{n:,} articles since {a.since}; resume at {start:,}; rollback file {rb}")
    for i in range(start, n, B):
        part = df.iloc[i:i + B]
        hits = osc.fetch_by_ids(part["os_id"].tolist(), include_embedding=False)
        new_rows, old_rows = [], []
        for r in part.itertuples():
            h = hits.get(r.os_id)
            if h is None:
                miss += 1
                continue
            loc = geo_.article_location({**NS.normalise_hit(h), **I._geo_extra(h)})
            old = {"ev_country_iso": r.ev_country_iso, "ev_place": r.ev_place, "loc_status": r.loc_status, "mention_countries_iso": list(r.mention_countries_iso or [])}
            if not _same(old, loc):
                new_rows.append({"source_table": r.source_table, "article_id": r.article_id, **loc})
                old_rows.append({"source_table": r.source_table, "article_id": r.article_id, **old})
        if new_rows:
            g = pd.DataFrame(new_rows)
            g["mention_countries_iso"] = g["mention_countries_iso"].map(list)
            with st.tx():
                st.upsert("article_geo", g[[x for x in st.columns("article_geo") if x in g.columns]], replace_all=False)
            pd.DataFrame(old_rows).to_csv(rb, mode="a", header=not rb.exists(), index=False)
            changed += len(new_rows)
        ck.write_text(str(i + B))
        if (i // B) % 20 == 0:
            say(f"{min(i + B, n):,}/{n:,} ({100 * min(i + B, n) / n:.0f}%)  {(time.time() - t0) / 60:.1f} min  changed so far {changed:,}  not in OpenSearch {miss}")
    say(f"done: {changed:,} of {n:,} articles got a different location; {miss} not found in OpenSearch (left as they were)")
    return 0


def build(a):
    st = Store()
    newest = pd.Timestamp(st.scalar("SELECT max(published_at) FROM article_fact"))
    t1 = newest + pd.Timedelta(seconds=1)
    t0 = CH.window_start(pd.Timestamp(a.start, tz="UTC"), C.PARAMS["v2_window_hours"])
    if not st.try_lock("news_engine.v2"):
        say("another v2 build holds the lock"); return 3
    try:
        st.set_kv("v2_rebuild", str(time.time()))            # the dashboard keeps serving what it has loaded
        b = V2.Builder(st, NS.ReadOnlyPG(), NS.ReadOnlyOpenSearch(), ref=NR.load_reference())
        if not a.resume:
            say(f"marking the windows from {t0} for a rebuild (the dashboard is holding its loaded data meanwhile)")
            with st.tx():
                V2._del(st, "v2_window_done", "window_start >= ?", [t0.to_pydatetime()])
        say(f"building windows {t0} .. {t1}")
        say(f"summary: {b.run(t0, t1)}")
        with st.tx():                                        # chains that no longer exist (the new clustering has other ids)
            for t in ("chain_window_metrics", "episode", "chain"):
                V2._del(st, t, "chain_id NOT IN (SELECT chain_id FROM window_cluster WHERE chain_id IS NOT NULL)")
    finally:
        if not a.keep_hold:
            st.set_kv("v2_rebuild", "")
        st.unlock("news_engine.v2")
    return 0


def check(a):
    st = Store(read_only=True)
    q = lambda s: st.df(s)
    print(q("SELECT count(*) chains, count(*) FILTER (WHERE COALESCE(is_event,true)) events, count(*) FILTER (WHERE COALESCE(is_event,true) AND n_articles>=200) big200, "
            "count(*) FILTER (WHERE COALESCE(is_event,true) AND last_seen-first_seen > interval '8 days' AND n_articles>=50) long50, "
            "count(*) FILTER (WHERE COALESCE(is_event,true) AND country_iso IS NULL) no_country FROM chain").T)
    print(q("SELECT country_iso, count(*) n FROM chain WHERE COALESCE(is_event,true) AND country_iso IN ('CN','CH','DE','GM','RU','RS','IL','IS','NG','NI','AU','AS','IN','US','GB') GROUP BY 1 ORDER BY 2 DESC").T)
    print(q("SELECT n_articles, n_publishers, to_char(first_seen,'MM-DD') f, to_char(last_seen,'MM-DD') l, country_iso c, left(name,80) name FROM chain WHERE COALESCE(is_event,true) ORDER BY n_articles DESC LIMIT 8"))
    return 0


def article(a):
    from lib import news_article as ART
    st = Store(ensure=False)
    try:
        if not ART.needs_migration(st):
            say("the six per-article tables are already one `article` table; nothing to do")
            return
        out = ART.migrate(st, Path(os.environ.get("NEWS_STATE_DIR", "/state")), batch=a.batch, max_growth_mb=a.max_growth_mb, log=say)
        say(f"result: {out}")
    finally:
        st.close()
    Store().close()                                        # normal start-up path: the DDL, the version stamp


def unhold(a):
    Store().set_kv("v2_rebuild", "")
    say("hold cleared")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("geo"); p.add_argument("--since", default="2026-10-12"); p.add_argument("--batch", type=int, default=400); p.add_argument("--resume", action="store_true")
    p = sp.add_parser("build"); p.add_argument("--start", default="2026-10-13"); p.add_argument("--resume", action="store_true"); p.add_argument("--keep-hold", action="store_true")
    sp.add_parser("check"); sp.add_parser("unhold")
    ar = sp.add_parser("article")
    ar.add_argument("--batch", type=int, default=50000)
    ar.add_argument("--max-growth-mb", type=int, default=2500)
    a = ap.parse_args()
    return {"geo": geo, "build": build, "check": check, "unhold": unhold, "article": article}[a.cmd](a)


if __name__ == "__main__":
    raise SystemExit(main())
