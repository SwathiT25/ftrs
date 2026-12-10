"""Recompute casualties and severity for the stored events from the current working set, then persist them (use after a change to the severity code).

    python tools/rescore.py              # dry run: shows which events would change
    python tools/rescore.py --apply      # snapshot events/timeline, re-score, persist, redo the place fallbacks

No grouping is run: membership is untouched. Past runs' severity values in event_timeline are kept as they were scored; the latest run's row follows the event.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import pandas as pd  # noqa: E402

import db  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    import store_pg as S
    import tick
    import window as Wn
    import gdelt_geo
    import text_geo

    lock = tick.locked()
    t0 = time.time()
    sv = Wn.run_severity()
    events = pd.read_parquet(Wn.WORK / "win_events_fixed.parquet")
    severity = pd.read_parquet(Wn.WORK / "severity.parquet")
    W, _ = Wn.load_working_set()
    print(f"severity recomputed in {sv['secs']}s for {len(events)} events")
    conn = db.evg_conn()
    cur = conn.cursor()
    cur.execute("select event_id, killed, injured, sev_s, sev_level from events where status='open'")
    old = {r[0]: r[1:] for r in cur.fetchall()}
    sev = severity[severity.is_primary].set_index("event_id")
    changes = []
    for r in events.itertuples():
        cas = S._loads(r.casualties, {}) or {}
        o = old.get(r.event_id)
        s = sev.loc[r.event_id] if r.event_id in sev.index else None
        if o is None:
            continue
        nk, ni = S._nan(cas.get("killed")), S._nan(cas.get("injured"))
        ns, nl = (None if s is None else float(s.S)), (None if s is None else str(int(s.level)))
        if (o[0] or 0) != (nk or 0) or (o[1] or 0) != (ni or 0) or abs((o[2] or 0) - (ns or 0)) > 0.05 or o[3] != nl:
            changes.append((r.event_id, o[0], nk, o[1], ni, o[2], ns, o[3], nl, str(r.headline)[:55]))
    conn.rollback(); conn.close()
    print(f"events whose casualties or severity change: {len(changes)}")
    for c in changes[:15]:
        print("  ", c)
    if not a.apply:
        print("dry run: nothing written (use --apply)")
        return 0
    cur_run = db.evg_conn()
    c2 = cur_run.cursor()
    c2.execute("select max(run_id) from pipeline_run where status='ok'")
    run_id = c2.fetchone()[0]
    cur_run.close()
    tx = S.Tx()
    stamp = time.strftime("%Y%m%d_%H%M")
    for t in ("events", "event_timeline", "event_locations"):
        tx.ex(f"create table bak_rescore_{stamp}_{t} as select * from {t}")
    S._events(tx, run_id, W, events, severity)
    S.mark_stray(tx)
    print("events whose death figure is a running total:", S.mark_killed_total(tx, W, events))
    print("past events (refer to a date more than 60 days back):", S.mark_past(tx, W, events))
    print("events dated from their content (the rest use the publish date):", S.mark_event_dates(tx, W, events))
    tx.ex("update event_timeline t set sev_s = e.sev_s from events e where e.event_id = t.event_id and e.run_id = t.run_id and e.status='open' and t.run_id = %s", (run_id,))
    tx.commit()
    tx.close()
    print("persisted; snapshot bak_rescore_%s_*" % stamp)
    for name, fn in (("geo_fallback", lambda: gdelt_geo.relocate_events(db.evg_conn(), db.src_conn())), ("geo_refine", lambda: text_geo.refine_events(db.evg_conn())),
                     ("text_geo", lambda: text_geo.relocate_events(db.evg_conn()))):
        try:
            print(name, fn())
        except Exception as e:  # noqa: BLE001
            print(name, "failed:", str(e)[:200])
    print(f"done in {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
