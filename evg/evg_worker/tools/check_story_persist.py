"""Rolled-back check of the storyline persist: an event belongs to one storyline (the latest build's); the older one is recounted and removed when it has fewer than two events."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db  # noqa: F401,E402
import pandas as pd  # noqa: E402
import store_pg as S  # noqa: E402

tx = S.Tx()
try:
    ids = [r[0] for r in tx.ex("select event_id from events where status='open' and n_items >= 1 order by event_id limit 6").fetchall()]
    run_id = tx.ex("select max(run_id) from pipeline_run").fetchone()[0]
    cols = dict(title="t", summary=None, primary_domain="D01", phase="onset", first_date="2026-10-25", last_date="2026-10-26", n_items=1, n_unique_sources=1, mean_link=0.5, top_actors="[]")

    def build(story_events):
        Sd = pd.DataFrame([dict(story_id=sid, n_events=len(evs), **cols) for sid, evs in story_events.items()])
        SEd = pd.DataFrame([dict(story_id=sid, event_id=e, link_to_story=0.5) for sid, evs in story_events.items() for e in evs])
        return Sd, SEd

    S._stories(tx, run_id, *build({"ST-CHK-A": ids[:4]}))
    S._stories(tx, run_id, *build({"ST-CHK-B": [ids[3], ids[4], ids[5]]}))           # event 3 moves from A to B
    n = lambda sid: tx.ex("select count(*) from story_events where story_id=%s", (sid,)).fetchone()[0]
    ok = {"A keeps 3 events": n("ST-CHK-A") == 3, "A recounted": tx.ex("select n_events from stories where story_id='ST-CHK-A'").fetchone()[0] == 3,
          "B has 3": n("ST-CHK-B") == 3, "each event in one storyline": tx.ex("select count(*) from (select event_id from story_events where story_id like 'ST-CHK-%%' group by 1 having count(*) > 1) x").fetchone()[0] == 0}
    S._stories(tx, run_id, *build({"ST-CHK-C": [ids[0], ids[1]], "ST-CHK-D": [ids[2], ids[5]]}))      # A is left with no event of its own
    ok["A removed when it has fewer than two events"] = tx.ex("select count(*) from stories where story_id='ST-CHK-A'").fetchone()[0] == 0 and n("ST-CHK-A") == 0
    ok["B recounted to its 2 remaining events and kept"] = tx.ex("select n_events from stories where story_id='ST-CHK-B'").fetchone()[0] == 2 and n("ST-CHK-B") == 2
    for k, v in ok.items():
        print("  ", "ok  " if v else "FAIL", k)
    sys.exit(0 if all(ok.values()) else 2)
finally:
    tx.rollback(); tx.close(); print("rolled back")
