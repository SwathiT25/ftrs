"""Backfill months of history, oldest first, in resumable chunks.

    python tools/backfill_months.py --from 2026-08-25 --to 2026-11-23 --estimate        # read-only: articles per day and how long it would take
    python tools/backfill_months.py --from 2026-08-25 --to 2026-11-23 --cap gdelt=400,trusted=1500    # run (resumes where it stopped)

Runbook
  * ONE process (it takes the tick lock; the live tick must not run meanwhile). Always oldest to newest: event continuation links an article to an EARLIER event, and the
    "gone" logic uses each slice's own clock, so a backfill in time order gives the same events as if the data had arrived live.
  * Resumable: it continues after the end of the last finished backfill slice inside --from..--to, so a stop or a failed slice loses at most one chunk.
  * It stops at the first failed slice (the run is recorded as failed) and never runs slices in parallel. The slice itself waits on the shared-server flags (RAM, GPU,
    disk, Gemma) as a tick does, and Gemma stays at the worker's own limit (at most 4 concurrent).
  * Progress is written to state/backfill_progress.json after every chunk.
  * Times are UTC, the same clock as raw.*.scraped_at. Run --estimate first: the measured cost is about 2.1 s per article (nine runs, 23-24 Nov 2026).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import db  # noqa: E402

SECS_PER_ARTICLE = 2.1
PROGRESS = HERE / "state" / "backfill_progress.json"
STOP_FILES = (HERE / "state" / "backfill.stop", HERE / "state" / "pipeline.stop")      # `touch` either to make the backfill stop cleanly before the next slice
EXIT_WEEK_DONE = 10                                      # one --pause-after-days step finished and more is left (run_backfill.sh then continues)


def day(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s)


def per_day_counts(t0: dt.datetime, t1: dt.datetime) -> dict:
    """Source articles scraped per UTC day for each lane (read-only)."""
    import lanes as L
    conn = db.src_conn()
    cur = conn.cursor()
    out: dict[str, dict] = {}
    for lane, table in (("gdelt", "raw.scraped_articles"), ("trusted", "raw.scraped_articles_trusted")):
        cur.execute(f"select scraped_at::date, count(*) from {table} where scraped_at >= %s and scraped_at < %s group by 1 order by 1", (t0, t1))
        out[lane] = {str(d): n for d, n in cur.fetchall()}
    sat: dict[str, int] = {}
    for name, *_rest in L.SATP_TABLES:
        cur.execute(f"select scraped_at::date, count(*) from raw.{name} where scraped_at >= %s and scraped_at < %s group by 1", (t0, t1))
        for d, n in cur.fetchall():
            sat[str(d)] = sat.get(str(d), 0) + n
    out["satp"] = sat
    conn.close()
    return out


def estimate(t0, t1, cap_arg: str, chunk_h: float) -> None:
    import tick
    cap = tick.parse_cap(cap_arg)
    counts = per_day_counts(t0, t1)
    per_chunk_cap = (lambda lane: cap.get(lane, 0) if isinstance(cap, dict) else cap)
    chunks_per_day = max(1, round(24 / chunk_h))
    total = 0
    rows = []
    d = t0.date()
    while d < t1.date():
        key = str(d)
        n = 0
        for lane in ("gdelt", "trusted", "satp"):
            c = counts[lane].get(key, 0)
            lim = per_chunk_cap(lane) * chunks_per_day
            n += min(c, lim) if lim else c
        rows.append((key, {lane: counts[lane].get(key, 0) for lane in counts}, n))
        total += n
        d += dt.timedelta(days=1)
    for key, raw, n in rows[:3] + [("...", {}, 0)] + rows[-3:]:
        print(f"  {key}  source {raw}  -> processed {n}")
    days = max(1, len(rows))
    secs = total * SECS_PER_ARTICLE
    print(f"{days} days, about {total} articles to process ({total // days}/day) with cap '{cap_arg or 'none'}', chunks of {chunk_h:g} h")
    print(f"estimated {secs / 3600:.1f} h ({secs / 86400:.1f} days) at {SECS_PER_ARTICLE} s per article; the shared-server waits come on top")


def resume_point(t0, t1) -> dt.datetime:
    conn = db.evg_conn()
    cur = conn.cursor()
    cur.execute("select max(slice_to) from pipeline_run where status='ok' and kind='backfill' and slice_from >= %s and slice_to <= %s", (t0, t1))
    last = cur.fetchone()[0]
    conn.rollback(); conn.close()
    if last is None:
        return t0
    last = last.replace(tzinfo=None)
    return max(t0, last)


KEEP_TABLES = ("translations", "schema_version")        # translations are keyed by the text itself, so they stay valid for a rebuilt event


def rebuild_reset() -> None:
    """Snapshot the live EVG tables (bak_rebuild_<stamp>_*), empty them (the bak_* snapshots and the translations stay) and clear the worker's working state."""
    import store_pg as S
    stamp = time.strftime("%Y%m%d_%H%M")
    tx = S.Tx()
    names = [r[0] for r in tx.ex("select table_name from information_schema.tables where table_schema=%s and table_type='BASE TABLE' order by 1", (db.EVG_SCHEMA,)).fetchall()]
    live = [n for n in names if not n.startswith("bak_") and n not in KEEP_TABLES]
    for n in live:
        tx.ex(f"create table bak_rebuild_{stamp}_{n} as select * from {n}")
    tx.commit()
    sql = "TRUNCATE " + ", ".join(live) + " RESTART IDENTITY CASCADE"
    db.assert_evg_sql(sql)
    tx.ex(sql)
    tx.commit()
    tx.close()
    st = HERE / "state"
    for d in ("work", "cache", "ticks"):
        shutil.rmtree(st / d, ignore_errors=True)
    for f in ("progress.json", "last_dynamics.log", "last_group.log"):
        (st / f).unlink(missing_ok=True)
    print(f"snapshot bak_rebuild_{stamp}_* of {len(live)} tables; live tables emptied ({', '.join(KEEP_TABLES)} kept); working state cleared")


def grid_now(t0: dt.datetime, step: dt.timedelta) -> dt.datetime:
    """The latest slice boundary (t0 + k * step) that lies 15 minutes or more behind the newest source row: the end of the newest slice whose data is complete.
    The sources' scraped_at is naive local (IST) time, so the clock comes from the data (tick.source_now), not from the machine's UTC clock."""
    import tick
    newest = tick.source_now()
    if newest is None:
        return t0
    n = newest - dt.timedelta(minutes=15)
    return t0 + ((n - t0) // step) * step


def week_counts() -> str:
    conn = db.evg_conn()
    cur = conn.cursor()
    cur.execute("select (select count(*) from events where status='open'), (select count(*) from items), (select count(*) from articles where status<>'dropped'), (select count(*) from pipeline_run where status='ok')")
    ev, it, ar, runs = cur.fetchone()
    conn.rollback(); conn.close()
    return f"{runs} slices done, {ar} articles, {it} items, {ev} open events"


def write_progress(**kw) -> None:
    PROGRESS.parent.mkdir(exist_ok=True)
    PROGRESS.write_text(json.dumps({"t": dt.datetime.utcnow().isoformat(timespec="seconds"), **kw}, default=str))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="t0", required=True, help="UTC, e.g. 2026-08-25")
    ap.add_argument("--to", dest="t1", required=True, help="UTC, exclusive, e.g. 2026-11-23, or `now`: the newest finished slice boundary, re-read after every slice so the backfill catches up with the clock")
    ap.add_argument("--chunk-h", type=float, default=6)
    ap.add_argument("--cap", default="", help="max articles per lane per slice: N, or gdelt=N,trusted=N")
    ap.add_argument("--lanes", default="gdelt,trusted,satp")
    ap.add_argument("--no-gemma", action="store_true")
    ap.add_argument("--no-hybrid", action="store_true")
    ap.add_argument("--gemma-conc", type=int, default=4, help="review-band concurrency: it keeps 2 x this many Gemma calls in flight (default 4 -> 8; at most 13 -> 26, under the shared limit of about 28)")
    ap.add_argument("--skip-disk-guard", action="store_true", help="do not wait for the shared-server disk_low flag (the data goes to the database, not the local disk); RAM/GPU waits stay")
    ap.add_argument("--min-free-gb", type=float, default=5.0, help="with --skip-disk-guard: stop cleanly when /home has less than this free")
    ap.add_argument("--rebuild", action="store_true", help="first snapshot and empty the live EVG tables and the working state, then process --from..--to from the start")
    ap.add_argument("--stories-daily", action="store_true", help="build storylines only on the slice that ends the IST day (19:00 UTC) and on the last slice, not every slice: the storyline stage is about 25 minutes of single-core work once the window is full")
    ap.add_argument("--pause-after-days", type=float, default=0, help="stop cleanly after this many days of data (e.g. 7: one week at a time); run the same command again to continue with the next week")
    ap.add_argument("--estimate", action="store_true", help="read-only: print the articles per day and the time estimate, run nothing")
    a = ap.parse_args()
    t0 = day(a.t0)
    until_now = a.t1.strip().lower() == "now"
    t1 = grid_now(t0, dt.timedelta(hours=a.chunk_h)) if until_now else day(a.t1)
    if t1 <= t0:
        print("--to must be after --from")
        return 2
    if a.estimate:
        estimate(t0, t1, a.cap, a.chunk_h)
        return 0
    import tick
    lock = tick.locked()  # noqa: F841  (held for the life of the process)
    if not 1 <= a.gemma_conc <= 13:
        print("--gemma-conc must be 1..13 (2 x that many Gemma calls in flight; the shared server is kept to about 28)")
        return 2
    os.environ["EVG_TEACHER_CONC"] = str(a.gemma_conc)
    if a.skip_disk_guard:
        os.environ["EVG_SKIP_DISK_GUARD"] = "1"
    if a.rebuild:
        rebuild_reset()
    lanes = tuple(x for x in a.lanes.split(",") if x)
    cap = tick.parse_cap(a.cap)
    cur = resume_point(t0, t1)
    step = dt.timedelta(hours=a.chunk_h)
    print(f"backfill {t0} .. {t1}, resuming at {cur}")
    done = 0
    stop_at = cur + dt.timedelta(days=a.pause_after_days) if a.pause_after_days else None
    if stop_at and stop_at < t1:
        print(f"this run covers {cur} .. {stop_at} (one {a.pause_after_days:g}-day step)")
    while True:
        if until_now:
            t1 = grid_now(t0, step)                       # the clock moved while the last slice ran
        if cur >= t1:
            break
        stop = next((f for f in STOP_FILES if f.exists()), None)
        if stop:
            print(f"stopping at {cur}: {stop.name} exists (delete it and run again to continue)")
            return 4
        if stop_at and cur >= stop_at:
            print(f"paused after {a.pause_after_days:g} days at {cur}; {week_counts()}; run the same command to continue")
            return EXIT_WEEK_DONE
        nxt = min(cur + step, t1)
        free_gb = shutil.disk_usage("/home").free / 1e9
        if a.skip_disk_guard and free_gb < a.min_free_gb:
            print(f"stopping: only {free_gb:.1f} GB free on /home (below {a.min_free_gb:g}); resume later with the same command")
            return 3
        t_start = time.time()
        with_stories = not a.stories_daily or nxt >= t1 or (nxt.hour == 19 and nxt.minute == 0)      # slices end 01/07/13/19 UTC: 19:00 UTC = 00:30 IST, the end of the IST day
        r = tick.run_slice(cur, nxt, kind="backfill", lanes=lanes, cap=cap, gemma=not a.no_gemma, hybrid=not a.no_hybrid, build_stories=with_stories)
        write_progress(slice=[str(cur), str(nxt)], status=r["status"], run_id=r.get("run_id"), secs=round(time.time() - t_start, 1), done_chunks=done + 1, target=[str(t0), str(t1)])
        if r["status"] != "ok":
            print("backfill stopped at the failed slice", cur, nxt, r.get("error"))
            return 1
        done += 1
        cur = nxt
    print(("caught up with the clock, up to " if until_now else "backfill complete up to ") + str(t1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
