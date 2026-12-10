"""Rebuild the storylines of the data already stored, day by day, with the current builder (storysplit.py: big storylines split, titles from the most central event).

    python tools/rebuild_stories.py                # dry run: builds every day in memory and prints what the storylines would look like (writes nothing)
    python tools/rebuild_stories.py --apply        # snapshot, replace stories / story_events, drop the daily metrics of storylines that no longer exist

The events, their members and everything else stay as they are; only `stories`, `story_events` (and the orphaned story rows of `metrics_daily`) change. It replays what a daily
tick does: for each IST day from the first to the last day of data, link the open events of the last 7 days (centroids from `event_centroid`), keep the storyline ids of the day
before where the events carry over, and persist. --apply takes the tick lock, so the backfill / live tick must not be running (stop it first: touch state/backfill.stop).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import db  # noqa: E402
import continuation as C  # noqa: E402
import storysplit  # noqa: E402

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
WINDOW_DAYS = 7


def load_events(cur) -> tuple[pd.DataFrame, np.ndarray]:
    """The open events in the shape TME's storyline builder reads, and their centroids (rows aligned)."""
    cur.execute("select e.event_id, e.event_date, e.first_seen, e.last_seen, e.headline, e.summary, e.primary_domain, e.topic_id, e.n_items, e.n_sources, e.initiators, e.targets, c.vec "
                "from events e join event_centroid c using (event_id) where e.status = 'open' and not e.stray order by e.first_seen, e.event_id")
    rows = cur.fetchall()
    cur.execute("select event_id, rank, name, level, country, admin1 from event_locations order by event_id, rank")
    locs: dict = {}
    for eid, _rank, name, level, country, admin1 in cur.fetchall():
        locs.setdefault(eid, []).append({"name": name, "level": level, "country": country, "admin1": admin1})
    recs, vecs = [], []
    for eid, edate, first, last, head, summ, dom, topic, n_items, n_src, ini, tgt, vec in rows:
        recs.append(dict(event_id=eid, date=(edate.isoformat() if edate else None), first_seen=first.astimezone(IST).replace(tzinfo=None).isoformat(), last_seen=last, headline=head, summary=summ,
                         primary_domain=dom, topic_id=topic, n_items=n_items, n_unique_sources=n_src, initiators=json.dumps(ini or []), targets=json.dumps(tgt or []),
                         locations=json.dumps(locs.get(eid, [])[:3])))
        vecs.append(np.frombuffer(bytes(vec), dtype=np.float16).astype(np.float32))
    return pd.DataFrame(recs), np.vstack(vecs) if vecs else np.zeros((0, 1024), np.float32)


def rebuild(ev: pd.DataFrame, emb: np.ndarray, first_day: dt.date, last_day: dt.date, log=print):
    """-> [(day, stories DataFrame, story_events DataFrame)] for each day, ids carried over from the day before."""
    out, prev_se = [], None
    day = first_day
    while day <= last_day:
        t = time.time()
        S, SE, _L = storysplit.build_stories(ev, emb, as_of=day, window_days=WINDOW_DAYS, prev_story_events=prev_se)
        if len(S):
            rs, rse, n = C.dedupe_story_ids(S.to_dict("records"), SE.to_dict("records"))
            if n:
                S, SE = pd.DataFrame(rs, columns=list(S.columns)), pd.DataFrame(rse, columns=list(SE.columns))
        out.append((day, S, SE))
        prev_se = SE if len(SE) else prev_se
        mx = int(S.n_events.max()) if len(S) else 0
        log(f"  {day}  stories {len(S):4d}  events in stories {len(SE):5d}  biggest {mx:3d}  ({time.time() - t:.0f}s)")
        day += dt.timedelta(days=1)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    conn = db.evg_conn()
    cur = conn.cursor()
    ev, emb = load_events(cur)
    cur.execute("select min(first_seen), max(last_seen) from events where status='open'")
    lo, hi = cur.fetchone()
    cur.execute("select count(*), max(n_events), count(*) filter (where n_events > 60) from stories")
    before = cur.fetchone()
    conn.rollback()
    first_day, last_day = lo.astimezone(IST).date() + dt.timedelta(days=1), hi.astimezone(IST).date()
    print(f"{len(ev)} open events with centroids, {first_day} .. {last_day}; stored storylines now: {before[0]} (biggest {before[1]} events, {before[2]} above 60)")
    days = rebuild(ev, emb, first_day, last_day)
    S_all = pd.concat([s for _d, s, _se in days if len(s)], ignore_index=True).drop_duplicates("story_id", keep="last")
    print(f"after the rebuild: {len(S_all)} storylines in all, biggest {int(S_all.n_events.max())} events, {int((S_all.n_events > 60).sum())} above 60")
    if not a.apply:
        print("dry run: nothing written (use --apply)")
        return 0
    import store_pg as S
    import tick
    lock = tick.locked()  # noqa: F841  (held until this process ends)
    stamp = time.strftime("%Y%m%d_%H%M")
    tx = S.Tx()
    for t in ("stories", "story_events"):
        tx.ex(f"create table bak_stories_{stamp}_{t} as select * from {t}")
    tx.commit()
    run_id = tx.ex("select max(run_id) from pipeline_run where status='ok'").fetchone()[0]
    tx.ex("truncate story_events")
    tx.ex("delete from stories")
    tx.commit()
    for day, Sd, SEd in days:
        if len(Sd):
            S._stories(tx, run_id, Sd, SEd)
    tx.ex("delete from metrics_daily where entity_kind = 'story' and entity_id not in (select story_id from stories)")
    tx.commit()
    cur2 = tx.ex("select count(*), max(n_events) from stories")
    print("stored now:", cur2.fetchone(), "| snapshot bak_stories_%s_*" % stamp)
    tx.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
