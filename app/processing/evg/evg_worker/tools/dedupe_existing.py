"""Remove duplicate reports from data that is already stored, then rebuild everything that counted them.

    python tools/dedupe_existing.py              # dry run: what would be removed, which events change (writes nothing)
    python tools/dedupe_existing.py --apply      # snapshot, remove, regroup, re-score, persist, correct the per-run history

The rules are the ones the live tick now applies to new arrivals (dedupe.py): the same page again, the same passage from the same outlet, a passage
shared by unrelated pages. A different outlet carrying the same story stays. Earliest arrival wins.

--apply (own schema only, under the tick lock so no tick runs meanwhile):
  1. snapshot articles / items / events / event_members / event_timeline / stories into bak_dedupe_<stamp>_* tables and copy the working set
  2. add the key columns (migration 004), fill them for every stored row, mark duplicate articles as dropped, delete duplicate items
  3. take the same items out of the working set, then grouping -> severity -> dynamics -> persist, exactly as a tick does (ids persist)
  4. event_timeline: each run's item count is recomputed from the items that exist (past severity values are kept as they were scored)
  5. place fallbacks and translations, as in a tick
"""
from __future__ import annotations

import argparse
import datetime as dt
import shutil
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import db  # noqa: E402
import dedupe  # noqa: E402

UTC = dt.timezone.utc


def classify(cur, prefix: str = "") -> dict:
    """Decide what to drop from the stored data. Returns articles to drop, items to drop and the per-reason counts."""
    cur.execute(f"select article_id, lane, url, title, ingested_at, status from {prefix}articles order by ingested_at, article_id")
    arts = cur.fetchall()
    kept_rows = [dict(article_id=a, lane=l, url=u, title=t, ingested_at=i) for a, l, u, t, i, st in arts if st != "dropped"]
    kept, adrops = dedupe.dedupe_articles(kept_rows, {})
    drop_art = {d["article_id"]: d for d in adrops}
    meta = {a: dict(host=dedupe.host_key(dedupe.url_key(u, l)), tk=dedupe.title_key(t), ing=i, uk=dedupe.url_key(u, l)) for a, l, u, t, i, st in arts}
    cur.execute(f"select item_uid, article_id, text from {prefix}items")
    items = cur.fetchall()
    in_dropped = [u for u, a, t in items if a in drop_art]
    rows = [dict(item_uid=u, text_hash=dedupe.text_hash(t), host=meta[a]["host"], title_key=meta[a]["tk"], order=meta[a]["ing"]) for u, a, t in items if a not in drop_art]
    idrops = dedupe.dedupe_items(rows, {})
    reasons = Counter(d["drop_reason"] for d in adrops) + Counter(r for r, _ in idrops.values())
    return dict(articles=drop_art, items_of_dropped_articles=set(in_dropped), items=idrops, reasons=reasons, meta=meta,
                item_hash={r["item_uid"]: r["text_hash"] for r in rows}, n_items=len(items))


def report(cur, c: dict) -> set:
    drop_items = set(c["items_of_dropped_articles"]) | set(c["items"])
    print(f"stored: {c['n_items']} items; to remove: {len(drop_items)} items ({len(c['items_of_dropped_articles'])} belong to {len(c['articles'])} duplicate/non-article pages, "
          f"{len(c['items'])} are repeated passages)")
    print("reasons:", dict(c["reasons"]))
    cur.execute("select e.event_id, e.n_items, e.n_sources, e.sev_s, e.headline, array_agg(m.item_uid) from events e join event_members m using (event_id) "
                "where e.status='open' group by 1,2,3,4,5")
    changed, gone, rows = 0, 0, []
    for eid, n, ns, s, h, members in cur.fetchall():
        left = [u for u in members if u not in drop_items]
        if len(left) != len(members):
            changed += 1
            gone += (not left)
            rows.append((len(members), len(left), eid, (h or "")[:70]))
    print(f"open events changed: {changed}, events left with no items: {gone}")
    for r in sorted(rows, reverse=True)[:10]:
        print("  ", r)
    return drop_items


def snapshot(tx, stamp: str) -> list[str]:
    names = []
    for t in ("articles", "items", "events", "event_members", "event_timeline", "event_locations", "stories", "story_events"):
        n = f"bak_dedupe_{stamp}_{t}"
        tx.ex(f"create table {n} as select * from {t}")
        names.append(n)
    return names


def apply(drop_art: dict, drop_items: set, c: dict) -> None:
    import migrate
    import store_pg as S
    import tick
    import window as Wn
    import gdelt_geo
    import text_geo
    import translate

    lock = tick.locked()                                   # exits when a tick is running; held until this process ends
    t0 = time.time()
    stamp = time.strftime("%Y%m%d_%H%M")
    migrate.main()
    tx = S.Tx()
    names = snapshot(tx, stamp)
    work_bak = HERE / "state" / f"work_bak_dedupe_{stamp}"
    shutil.copytree(Wn.WORK, work_bak)
    tx.commit()
    print("snapshot:", ", ".join(names), "+", work_bak.name)

    # keys for every stored row, duplicate pages marked dropped, duplicate items deleted
    meta = c["meta"]
    tx.ex("select 1")
    S.execute_values(tx.cur, "update articles a set url_key = v.uk, title_key = v.tk from (values %s) as v(aid, uk, tk) where a.article_id = v.aid",
                     [(a, m["uk"], m["tk"]) for a, m in meta.items()], page_size=1000)
    S.execute_values(tx.cur, "update items i set text_hash = v.h from (values %s) as v(uid, h) where i.item_uid = v.uid", list(c["item_hash"].items()), page_size=1000)
    for aid, d in drop_art.items():
        tx.ex("update articles set status='dropped', drop_reason=%s, dup_of=%s where article_id=%s", (d["drop_reason"], d["dup_of"], aid))
    di = sorted(drop_items)
    for i in range(0, len(di), 1000):
        tx.ex("delete from items where item_uid = any(%s)", (di[i:i + 1000],))        # item_embedding / item_actors / event_members cascade
    tx.commit()
    tx.close()
    print(f"removed {len(di)} items, marked {len(drop_art)} articles dropped")

    # the same items out of the working set
    W, E = Wn.load_working_set()
    keep = ~W.item_uid.isin(drop_items)
    rows = W.emb_row.values[keep.values]
    W2 = W[keep].reset_index(drop=True)
    E2 = E[rows]
    W2["emb_row"] = np.arange(len(W2))
    Wn._atomic_parquet(W2, Wn.WORK / "items_window.parquet")
    Wn._atomic_npy(E2, Wn.WORK / "emb_window.npy")
    print(f"working set: {len(W)} -> {len(W2)} items")

    rc = db.evg_conn()
    cur = rc.cursor()
    cur.execute("select run_id, slice_to from pipeline_run where status='ok' order by run_id desc limit 1")
    run_id, t1 = cur.fetchone()
    rc.close()
    as_of = (t1 - dt.timedelta(seconds=1)).replace(tzinfo=UTC).astimezone(S.IST).date()
    tick.wait_gpu(0.0)
    g = Wn.run_group(as_of)
    sv = Wn.run_severity()
    dy = Wn.run_dynamics()
    print(f"group {g['secs']}s, severity {sv['secs']}s, dynamics {dy['secs']}s")
    events = pd.read_parquet(Wn.WORK / "win_events_fixed.parquet")
    severity = pd.read_parquet(Wn.WORK / "severity.parquet")
    stories = pd.read_parquet(Wn.WORK / "win_stories.parquet")
    story_events = pd.read_parquet(Wn.WORK / "win_stories_events.parquet")
    md = pd.read_parquet(Wn.WORK / "dyn" / "metrics_daily.parquet")
    tm = pd.read_parquet(Wn.WORK / "dyn" / "top_movers.parquet")
    hourly = S.hourly_metrics(W2)
    tx = S.Tx()
    summary = S._events(tx, run_id, W2, events, severity)
    S._stories(tx, run_id, stories, story_events)
    # the hourly series is rebuilt from the whole working set every time: replace it, so hours that lost all their items do not keep old counts
    tx.ex("delete from metrics_hourly where entity_kind in ('global', 'domain')")
    S._metrics(tx, run_id, md, tm, hourly)
    tx.commit()
    print("persisted:", summary)

    # events outside the window that lost members: recount from what is left
    tx.ex("update events e set n_items = x.n, n_articles = x.a from (select m.event_id, count(*) n, count(distinct i.article_id) a from event_members m "
          "join items i using (item_uid) group by 1) x where e.event_id = x.event_id and e.status='open' and (e.n_items <> x.n or e.n_articles <> x.a)")
    # per-run history: the item count of each run is what existed up to that run
    tx.ex("""update event_timeline t set n_items = x.n, n_sources = x.s
             from (select r.event_id, r.run_id, (select count(*) from items i join event_members m using (item_uid) where m.event_id = r.event_id and i.run_id <= r.run_id) n,
                          (select count(distinct i.text_hash) from items i join event_members m using (item_uid) where m.event_id = r.event_id and i.run_id <= r.run_id) s
                   from event_timeline r) x
             where t.event_id = x.event_id and t.run_id = x.run_id""")
    tx.ex("delete from event_timeline where n_items = 0")
    tx.ex("update event_timeline t set sev_s = e.sev_s from events e where e.event_id = t.event_id and e.run_id = t.run_id and e.status='open'")
    tx.commit()
    tx.close()

    for name, fn in (("geo_fallback", lambda: gdelt_geo.relocate_events(db.evg_conn(), db.src_conn())), ("geo_refine", lambda: text_geo.refine_events(db.evg_conn())),
                     ("text_geo", lambda: text_geo.relocate_events(db.evg_conn())), ("translate", lambda: translate.translate_pending(db.evg_conn(), limit=400))):
        try:
            print(name, fn())
        except Exception as e:  # noqa: BLE001
            print(name, "failed:", str(e)[:200])
    print(f"done in {time.time() - t0:.0f}s")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    conn = db.evg_conn()
    cur = conn.cursor()
    c = classify(cur)
    drop_items = report(cur, c)
    conn.rollback()
    conn.close()                  # a read transaction left open here would block the migration's ALTER TABLE (it waits on its own process)
    if a.apply:
        apply(c["articles"], drop_items, c)
    else:
        print("dry run: nothing written (use --apply)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
