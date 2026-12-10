"""Link events that are really the same event coming back (continuation.py), on the events that are already stored.

    python tools/link_events.py                          # dry run: how many events would be linked, and examples with their scores
    python tools/link_events.py --samples 25             # more examples
    python tools/link_events.py --cos 0.9 --score 0.6    # try other thresholds (dry run)
    python tools/link_events.py --apply                  # snapshot, link, re-score, persist (see apply())

The dry run reads the saved window files and the database and writes nothing.

--apply (own schema only, under the tick lock so no tick runs meanwhile):
  1. snapshot events / event_members / event_timeline / event_locations / stories / story_events / items into bak_link_<stamp>_* and copy the working set
  2. fold the linked events together in the working set (win_events.parquet, win_events_emb.npy, win_stories_events.parquet)
  3. severity -> dynamics -> persist, exactly as a tick does: the folded events become 'merged' with an event_id_remap row (reason 'continuation'), every event gets its centroid,
     each link is recorded in event_alias
  4. place fallbacks and translations, as in a tick, then the invariants are checked
"""
from __future__ import annotations

import argparse
import datetime as dt
import shutil
import sys
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import db  # noqa: E402
import window as Wn  # noqa: E402
import continuation as C  # noqa: E402

UTC = dt.timezone.utc


def describe(plan, applied, limit):
    by = {r["event_id"]: r for r in plan["recs"]}
    rows = {r["event_id"]: x for r, x in zip(plan["recs"], plan["rows"])}
    cur = db.evg_conn().cursor()
    for L in applied[:limit]:
        n, root = by.get(L["n_id"]), by.get(L["root_id"])
        if root is None:
            cur.execute("select headline from events where event_id=%s", (L["root_id"],))
            h = cur.fetchone()
            root = {"headline": h[0] if h else "?", "first_seen": "?", "last_seen": "?"}
        gap = (rows[L["n_id"]]["first"] - (rows.get(L["root_id"]) or {"last": None})["last"]).days if rows.get(L["root_id"]) else "?"
        print(f"  {L['score']:.2f} [{L['kind']}] gap {gap} d")
        print(f"      older : {str(root['headline'])[:95]}  ({root['first_seen']} → {root['last_seen']})")
        print(f"      newer : {str(n['headline'])[:95]}  ({n['first_seen']} → {n['last_seen']})")


def snapshot(tx, stamp: str) -> list[str]:
    names = []
    for t in ("items", "events", "event_members", "event_timeline", "event_locations", "stories", "story_events"):
        n = f"bak_link_{stamp}_{t}"
        tx.ex(f"create table {n} as select * from {t}")
        names.append(n)
    return names


def invariants(cur) -> dict:
    q = {
        "open events": "select count(*) from events where status='open'",
        "open events without members": "select count(*) from events e where status='open' and not exists (select 1 from event_members m where m.event_id=e.event_id)",
        "n_items differs from member rows (open)": "select count(*) from events e where status='open' and n_items <> (select count(*) from event_members m where m.event_id=e.event_id)",
        "items in two open events": "select count(*) from (select m.item_uid from event_members m join events e using (event_id) where e.status='open' group by 1 having count(*) > 1) x",
        "items whose event_id is not their open event": "select count(*) from items i where event_id is not null and not exists (select 1 from events e where e.event_id=i.event_id and e.status='open')",
        "events with a centroid": "select count(*) from event_centroid c join events e using (event_id) where e.status='open'",
        "links recorded": "select count(*) from event_alias",
    }
    out = {}
    for k, sql in q.items():
        cur.execute(sql)
        out[k] = cur.fetchone()[0]
    return out


def apply(a) -> int:
    import migrate
    import store_pg as S
    import tick
    import gdelt_geo
    import text_geo
    import translate

    lock = tick.locked()                                   # exits when a tick is running; held until this process ends
    t0 = time.time()
    stamp = time.strftime("%Y%m%d_%H%M")
    migrate.main()
    if a.skip_disk_guard:
        tick.wait_gpu = lambda *_a, **_k: None
    if a.reuse_snapshot:
        print("snapshot: reusing bak_link_%s_*" % a.reuse_snapshot)
    else:
        tx = S.Tx()
        names = snapshot(tx, stamp)
        work_bak = HERE / "state" / f"work_bak_link_{stamp}"
        shutil.copytree(Wn.WORK, work_bak)
        tx.commit()
        tx.close()
        print("snapshot:", ", ".join(names), "+", work_bak.name)

    conn = db.evg_conn()
    cont = Wn.run_continuation(conn, mode="retro", cos_min=a.cos, score_min=a.score)
    conn.rollback(); conn.close()
    links = cont["applied"]
    print(f"linked: {len(links)} events folded into earlier ones ({cont['n_new']} events considered)")
    if not links:
        print("nothing to link")
        return 0

    rc = db.evg_conn()
    cur = rc.cursor()
    cur.execute("select run_id, slice_to from pipeline_run where status='ok' order by run_id desc limit 1")
    run_id, t1 = cur.fetchone()
    rc.close()
    tick.wait_gpu(0.0)
    sv = Wn.run_severity()
    dy = Wn.run_dynamics()
    print(f"severity {sv['secs']}s, dynamics {dy['secs']}s")
    W, _E = Wn.load_working_set()
    events = pd.read_parquet(Wn.WORK / "win_events_fixed.parquet")
    severity = pd.read_parquet(Wn.WORK / "severity.parquet")
    stories = pd.read_parquet(Wn.WORK / "win_stories.parquet")
    story_events = pd.read_parquet(Wn.WORK / "win_stories_events.parquet")
    md = pd.read_parquet(Wn.WORK / "dyn" / "metrics_daily.parquet")
    tm = pd.read_parquet(Wn.WORK / "dyn" / "top_movers.parquet")
    hourly = S.hourly_metrics(W)
    ev0 = pd.read_parquet(Wn.WORK / "win_events.parquet", columns=["event_id"])
    pos = {e: i for i, e in enumerate(ev0.event_id)}
    vecs = np.load(Wn.WORK / "win_events_emb.npy", mmap_mode="r")[[pos[e] for e in events.event_id]]
    tx = S.Tx()
    summary = S._events(tx, run_id, W, events, severity, slice_to=t1, links=links, vecs=vecs)
    S._stories(tx, run_id, stories, story_events)
    tx.ex("delete from metrics_hourly where entity_kind in ('global', 'domain')")
    S._metrics(tx, run_id, md, tm, hourly)
    tx.commit()
    print("persisted:", summary)
    tx.ex("update event_timeline t set sev_s = e.sev_s from events e where e.event_id = t.event_id and e.run_id = t.run_id and e.status='open'")
    tx.commit()
    tx.close()

    for name, fn in (("geo_fallback", lambda: gdelt_geo.relocate_events(db.evg_conn(), db.src_conn())), ("geo_refine", lambda: text_geo.refine_events(db.evg_conn())),
                     ("text_geo", lambda: text_geo.relocate_events(db.evg_conn())), ("translate", lambda: translate.translate_pending(db.evg_conn(), limit=400))):
        try:
            print(name, fn())
        except Exception as e:  # noqa: BLE001
            print(name, "failed:", str(e)[:200])
    c = db.evg_conn().cursor()
    print("invariants:", invariants(c))
    print(f"done in {time.time() - t0:.0f}s")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--reuse-snapshot", metavar="STAMP", help="with --apply: a snapshot with this stamp (bak_link_<STAMP>_*) already exists; do not take another")
    ap.add_argument("--skip-disk-guard", action="store_true", help="with --apply: do not wait for the shared-server disk_low flag (this run only; it writes under 100 MB)")
    ap.add_argument("--samples", type=int, default=12)
    ap.add_argument("--cos", type=float, default=C.COS_MIN)
    ap.add_argument("--score", type=float, default=C.SCORE_MIN)
    a = ap.parse_args()
    conn = db.evg_conn()
    plan = Wn.plan_continuation(conn, mode="retro", cos_min=a.cos, score_min=a.score)
    import numpy as np
    recs, emb, id_map, applied = C.apply_links(plan["recs"], plan["emb"], plan["links"], plan["archived"])
    n_ev = len(plan["recs"])
    print(f"events in the window files: {n_ev}; links found: {len(plan['links'])}; events left after folding: {len(recs)}")
    sizes = Counter(Counter(L["root_id"] for L in applied).values())
    print("how many events each older event takes back:", dict(sorted(sizes.items())))
    gaps = Counter()
    rows = {r["event_id"]: x for r, x in zip(plan["recs"], plan["rows"])}
    for L in applied:
        if L["root_id"] in rows:
            gaps[min(30, (rows[L["n_id"]]["first"] - rows[L["root_id"]]["last"]).days)] += 1
    print("gap in days between the older event's end and the newer one's start:", dict(sorted(gaps.items())))
    print("scores:", [round(L["score"], 2) for L in applied[:20]], "...")
    describe(plan, applied, a.samples)
    conn.rollback(); conn.close()
    if a.apply:
        return apply(a)
    print("dry run: nothing written (use --apply)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
