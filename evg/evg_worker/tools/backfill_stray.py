"""One-off: record which surviving items carried a passage that unrelated pages shared, then flag the events made only of such items.

    python tools/backfill_stray.py bak_dedupe_20261126_1053_            # dry run
    python tools/backfill_stray.py bak_dedupe_20261126_1053_ --apply

The cleanup (dedupe_existing.py) removed the copies but did not keep a record on the item they were copies of. The snapshot it took holds the copies, so the same
rules are re-run over the snapshot to find, for each removed copy, the item it was a copy of. From then on the live tick records this itself (items.shared_passage).
"""
import argparse
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "tools"))
import db  # noqa: E402
import dedupe_existing as DE  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("prefix")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    conn = db.evg_conn()
    cur = conn.cursor()
    c = DE.classify(cur, a.prefix)
    shared = Counter(kept for reason, kept in c["items"].values() if reason == "duplicate_text_shared_passage")
    cur.execute("select item_uid from items where item_uid = any(%s)", (list(shared),))
    live = {r[0] for r in cur.fetchall()}
    shared = {u: n for u, n in shared.items() if u in live}
    cur.execute("select m.event_id, count(*), count(*) filter (where i.item_uid = any(%s)) from event_members m join items i using (item_uid) "
                "join events e on e.event_id = m.event_id where e.status='open' group by 1", (list(shared),))
    stray = [(e, n) for e, n, k in cur.fetchall() if n == k]
    print(f"items that carried a shared passage: {len(shared)} (copies removed: {sum(shared.values())}); open events made only of such items: {len(stray)} ({sum(1 for _, n in stray if n > 1)} with more than one item)")
    if not a.apply:
        print("dry run: nothing written")
        return 0
    cur.execute("update items set shared_passage = 0")
    cur.execute("update items i set shared_passage = v.n from (values " + ",".join(["(%s,%s)"] * len(shared)) + ") as v(uid, n) where i.item_uid = v.uid",
                [x for kv in shared.items() for x in kv]) if shared else None
    cur.execute("update events e set stray = (exists (select 1 from event_members m where m.event_id = e.event_id) and not exists "
                "(select 1 from event_members m join items i using (item_uid) where m.event_id = e.event_id and i.shared_passage = 0)) where e.status = 'open'")
    cur.execute("select count(*) from events where status='open' and stray")
    print("events flagged stray:", cur.fetchone()[0])
    conn.commit()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
