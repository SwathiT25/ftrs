#!/usr/bin/env python3
"""Build / update the v2 window clusters, chains and episodes (lib/news_v2.py).

  python scripts/news_v2_build.py --dry-run                  # which windows, how many articles - writes nothing
  python scripts/news_v2_build.py --days 15                  # the 15 days up to the newest article in article_fact
  python scripts/news_v2_build.py --from 2026-10-13 --to 2026-10-28 [--max-windows 4]
  python scripts/news_v2_build.py --incremental              # only what is missing/open up to now (what the hourly service does)

Read-only on every source (PostgreSQL raw/tmc/news_media tables, OpenSearch) and on the existing `news_engine` tables; writes only the
v2 tables (additive). Resumable: finished windows are skipped. Polite to the host: low CPU priority and a thread cap (override with
NEWS_V2_THREADS); the GPU is not used unless NEWS_CLUSTER_DEVICE=cuda and torch is installed (the similarity step is only seconds
per window on CPU - the embedding fetch dominates).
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
from pathlib import Path  # noqa: E402

import pandas as pd  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import news_chains as CH  # noqa: E402
from lib import news_config as C  # noqa: E402
from lib import news_relevance as NR  # noqa: E402
from lib import news_sources as NS  # noqa: E402
from lib import news_v2 as V2  # noqa: E402
from lib.news_store import Store, now_utc  # noqa: E402

LOCK = "news_engine.v2"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=15)
    ap.add_argument("--from", dest="d0")
    ap.add_argument("--to", dest="d1")
    ap.add_argument("--incremental", action="store_true")
    ap.add_argument("--max-windows", type=int, default=None, help="stop after this many windows (trial runs)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--reassemble", action="store_true", help="only recompute chains/episodes from the stored window clusters")
    a = ap.parse_args()

    st = Store(read_only=a.dry_run)
    newest = pd.Timestamp(st.scalar("SELECT max(published_at) FROM article_fact"))
    if a.d0 or a.d1:
        t0 = pd.Timestamp(a.d0 or (newest - pd.Timedelta(days=a.days)).date().isoformat(), tz="UTC")
        t1 = pd.Timestamp(a.d1, tz="UTC") + pd.Timedelta(days=1) if a.d1 else newest + pd.Timedelta(seconds=1)
    elif a.incremental:
        t0 = CH.window_start(now_utc() - pd.Timedelta(days=C.PARAMS["v2_link_lookback_windows"] / 2 + 1), C.PARAMS["v2_window_hours"])
        t0, t1 = min(t0, CH.window_start(newest, 12)), now_utc()
    else:
        t1 = newest + pd.Timedelta(seconds=1)
        t0 = CH.window_start(t1 - pd.Timedelta(days=a.days), C.PARAMS["v2_window_hours"])
    wins = CH.windows_between(t0, t1, C.PARAMS["v2_window_hours"])
    if a.max_windows:
        wins = wins[:a.max_windows]
        t1 = wins[-1] + pd.Timedelta(hours=C.PARAMS["v2_window_hours"])
    print(f"[v2] schema {st.schema}; windows {wins[0]} .. {wins[-1]} ({len(wins)} x {C.PARAMS['v2_window_hours']} h); newest article {newest}", flush=True)
    if a.dry_run:
        df = st.df("SELECT date_trunc('hour', published_at) h, count(*) n FROM article_fact WHERE NOT COALESCE(is_duplicate, false) "
                   "AND published_at >= ? AND published_at < ? GROUP BY 1", [t0.to_pydatetime(), t1.to_pydatetime()])
        print(f"[v2] DRY RUN: {int(df['n'].sum()):,} non-duplicate articles in the range; nothing written", flush=True)
        return 0
    if not st.try_lock(LOCK):
        print("[v2] another v2 build holds the lock - exiting", flush=True)
        return 3
    try:
        ref = NR.load_reference()
        if ref is None:
            print("[v2] WARNING: no relevance reference file - ref_sim stays empty (unscored clusters are never filtered)", flush=True)
        pg = NS.ReadOnlyPG()
        osc = NS.ReadOnlyOpenSearch()
        b = V2.Builder(st, pg, osc, ref=ref)
        res = b.reassemble() if a.reassemble else b.run(t0, t1)
        print(f"[v2] summary: {res}", flush=True)
    finally:
        st.unlock(LOCK)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
