"""Integration check of the continuation persist, run inside ONE transaction that is rolled back (nothing is written).

    python tools/check_persist_continuation.py

Takes a real stored event with several members and persists a fake window in which only one of them is still present, with the event linked as the
archived target of a new window id. It then checks what a long-running event needs: the older members stay, the counts equal the member rows, the headline and
casualty figures are kept, the link and the centroid are recorded, one row per id; and an empty slice retires nothing.
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import db  # noqa: E402,F401  (puts the vendored psycopg2 on the path)
import store_pg as S  # noqa: E402


def main() -> int:
    tx = S.Tx()
    try:
        row = tx.ex("select e.event_id, e.headline, e.killed, e.injured, e.n_items, e.status from events e join event_members m using (event_id) "
                    "where e.status='open' group by 1,2,3,4,5,6 having count(*) >= 3 order by count(*) desc limit 1").fetchone()
        if not row:
            print("no stored event with 3+ members: nothing to check")
            return 1
        eid, head, killed, injured, n0, _st = row
        members = [r[0] for r in tx.ex("select item_uid from event_members where event_id=%s order by item_uid", (eid,)).fetchall()]
        keep = members[0]
        m = tx.ex("select i.item_uid, a.lane, i.event_time, i.time_basis, i.article_id, a.source from items i join articles a using (article_id) where i.item_uid=%s", (keep,)).fetchone()
        W = pd.DataFrame([dict(item_uid=m[0], lane=m[1], event_time=pd.Timestamp(m[2]), time_basis=m[3] or "published", article_id=m[4], source=m[5])])
        ev = pd.DataFrame([dict(event_id=eid, member_item_uids=[keep], headline="A NEW HEADLINE", summary="", primary_domain="D02", topic_id=1, category_id=1, n_unique_sources=1,
                                locations="[]", casualties="{}", initiators="[]", targets="[]", n_items=1)])
        run_id = tx.ex("insert into pipeline_run(kind, slice_from, slice_to, params) values ('replay', now(), now(), '{}') returning run_id").fetchone()[0]
        links = [dict(n_id="evt_check_window_id", root_id=eid, score=0.91, kind="archived")]
        vec = np.random.default_rng(1).normal(size=(1, 1024)).astype(np.float32)
        vec /= np.linalg.norm(vec)
        out = S._events(tx, run_id, W, ev, pd.DataFrame(), slice_to=dt.datetime.now(dt.timezone.utc), links=links, vecs=vec)
        print("persist:", out)
        after = tx.ex("select headline, killed, injured, n_items, n_articles, first_seen, last_seen, status from events where event_id=%s", (eid,)).fetchone()
        n_mem = tx.ex("select count(*) from event_members where event_id=%s", (eid,)).fetchone()[0]
        n_ev = tx.ex("select count(*) from events where event_id=%s", (eid,)).fetchone()[0]
        checks = {
            "older members kept": n_mem == len(members),
            "n_items = member rows": after[3] == n_mem,
            "headline kept": after[0] == head,
            "killed not lowered": (killed or 0) <= (after[1] or 0),
            "injured not lowered": (injured or 0) <= (after[2] or 0),
            "one row per id": n_ev == 1,
            "still open": after[7] == "open",
            "centroid stored": tx.ex("select count(*) from event_centroid where event_id=%s", (eid,)).fetchone()[0] == 1,
            "alias recorded": tx.ex("select count(*) from event_alias where window_id='evt_check_window_id' and event_id=%s", (eid,)).fetchone()[0] == 1,
            "remap recorded": tx.ex("select count(*) from event_id_remap where old_id='evt_check_window_id' and new_id=%s and reason='continuation'", (eid,)).fetchone()[0] == 1,
            "long event counted": out["long_running"] >= 1,
        }
        # an empty slice (no grouping) retires nothing
        open0 = tx.ex("select count(*) from events where status='open'").fetchone()[0]
        S._events(tx, run_id, W.iloc[:0], ev.iloc[:0], pd.DataFrame(), slice_to=dt.datetime.now(dt.timezone.utc))
        checks["empty slice retires nothing"] = tx.ex("select count(*) from events where status='open'").fetchone()[0] == open0
        # a slice far in the past does not retire what is later (the slice clock, not today's)
        for k, v in checks.items():
            print(f"  {'ok  ' if v else 'FAIL'} {k}")
        ok = all(checks.values())
        print("event", eid, "| members", len(members), "->", n_mem, "| n_items", n0, "->", after[3])
        return 0 if ok else 2
    finally:
        tx.rollback()
        tx.close()
        print("rolled back: nothing written")


if __name__ == "__main__":
    raise SystemExit(main())
