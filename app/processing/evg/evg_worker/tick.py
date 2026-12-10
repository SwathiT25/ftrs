"""EVG tick: one arrival slice [from, to) through lanes -> per-article stages -> window stages -> Postgres.

    python tick.py --from 2026-11-24T17:00 --to 2026-11-24T17:30 --cap 25 --no-gemma          # one slice (replay/smoke)
    python tick.py --backfill --from 2026-11-23T18:00 --to 2026-11-24T18:40 --chunk-h 6 --cap 1000
    python tick.py --live                                                                     # every :00/:30 + 3 min, idles when nothing arrives

Rules: single writer (file lock), at most 4 CPU threads, GPU only after the guard, Gemma <= 4 concurrent (flagged), nothing is written
to TME/store or to any schema other than evg_implementation_testing. The watermark advances in the same transaction as the data.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import os
import shutil
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import dedupe  # noqa: E402
import lanes as L  # noqa: E402
import stages  # noqa: E402
import store_pg as S  # noqa: E402
import gdelt_geo
import text_geo  # noqa: E402
import translate  # noqa: E402
import db  # noqa: E402
import window as Wn  # noqa: E402

STATE = HERE / "state"
LOCK = STATE / "tick.lock"
PROGRESS = STATE / "progress.json"
ALL_LANES = ("trusted", "gdelt", "satp")
UTC = dt.timezone.utc


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def progress(**kw):
    STATE.mkdir(exist_ok=True)
    kw["t"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    tmp = PROGRESS.with_suffix(".tmp")
    tmp.write_text(json.dumps(kw, default=str))
    tmp.replace(PROGRESS)


def wait_gpu(need_gb: float = 10.0):
    """The guard (tools/guard.sh wait_ok gpu N) in python: block while the shared GPU/RAM is stressed."""
    while True:
        s = stages.resmon()
        f = s.get("flags", {}) if s else {}
        free = s.get("gpu_total_gb", 32) - s.get("gpu_used_gb", 0) if s else 99
        bad = []
        if f.get("ram_low") or s.get("ram_avail_gb", 99) < float(os.environ.get("EVG_MIN_RAM_GB", "6")):   # chaisvr copy: floor is tunable
            bad.append("ram_low")
        if f.get("disk_low"):
            if not os.environ.get("EVG_SKIP_DISK_GUARD"):
                bad.append("disk_low")
            elif shutil.disk_usage("/home").free < 3e9:      # the flag is skipped (the data goes to the database), but never run the local disk completely full
                bad.append("disk_critical")
        if f.get("gpu_full") or free < need_gb:
            bad.append(f"gpu_free_{free:.0f}GB")
        if not bad:
            return
        log("[guard] waiting:", ",".join(bad))
        progress(state="waiting_guard", reason=",".join(bad))
        time.sleep(30)


def parse_cap(v: str):
    """'400' -> 400 for every lane; 'gdelt=400,trusted=1500' -> per lane (lanes not named are uncapped, e.g. satp)."""
    if v is None or v == "":
        return 0
    if "=" not in v:
        return int(v)
    return {k.strip(): int(n) for k, n in (x.split("=") for x in v.split(",") if x)}


def _drop_duplicate_items(X: pd.DataFrame, E: np.ndarray, A: pd.DataFrame) -> tuple[pd.DataFrame, np.ndarray, int]:
    """Items whose passage is a copy of one already stored (same outlet, or a passage shared by unrelated pages) are not new reports: removed before
    they reach the working set, so no count, severity or velocity ever sees them. A different outlet carrying the same story is kept.
    The item a shared passage was kept on remembers how many unrelated pages carried it (`shared_passage`), so an event built only on it can be flagged."""
    if not len(X):
        return X, E, 0
    meta = A.set_index("article_id")
    rows = []
    for r in X.itertuples():
        a = meta.loc[r.article_id]
        rows.append({"item_uid": r.item_uid, "text_hash": dedupe.text_hash(r.text), "host": dedupe.host_key(dedupe.url_key(a.url, a.lane)),
                     "title_key": dedupe.title_key(a.title), "order": a.ingested_at})
    drop = dedupe.dedupe_items(rows, S.known_texts([r["text_hash"] for r in rows]))
    shared: dict[str, int] = {}
    for reason, kept_uid in drop.values():
        if reason == "duplicate_text_shared_passage":
            shared[kept_uid] = shared.get(kept_uid, 0) + 1
    X = X.copy()
    X["shared_passage"] = X.item_uid.map(shared).fillna(0).astype(int)
    S.bump_shared({u: n for u, n in shared.items() if u not in set(X.item_uid)})        # kept item was stored by an earlier run
    if not drop:
        return X, E, 0
    keep = ~X.item_uid.isin(drop)
    X2 = X[keep].reset_index(drop=True)
    E2 = E[X[keep].emb_row.astype(int).values] if len(X2) else E[:0]
    X2["emb_row"] = np.arange(len(X2))
    return X2, E2, int(len(drop))


def run_slice(t0: dt.datetime, t1: dt.datetime, *, kind: str, lanes=ALL_LANES, cap=0, gemma: bool = True, hybrid: bool = True, build_stories: bool = True) -> dict:
    """One slice. t0/t1 naive UTC (same clock as raw.*.scraped_at)."""
    t_start = time.time()
    window_start = (t1 - dt.timedelta(days=Wn.WINDOW_DAYS)).replace(tzinfo=UTC)
    run_id = S.start_run(kind, t0, t1, {"lanes": list(lanes), "cap_per_lane": cap, "gemma": gemma, "hybrid": hybrid, "window_days": Wn.WINDOW_DAYS})
    log(f"run {run_id} [{kind}] slice {t0} .. {t1} lanes={','.join(lanes)} cap={cap}")
    progress(state="running", run_id=run_id, stage="fetch", slice=[str(t0), str(t1)])
    stage_rows: list[tuple] = []
    counts: dict = {}
    try:
        skip_ids, skip_urls = S.existing_article_ids(t0, t1)
        A, D, stats = L.fetch_slice(lanes, t0, t1, cap_per_lane=cap, skip_ids=skip_ids, skip_urls=skip_urls, window_start=window_start)
        # The same page fetched again (any earlier run or lane) is not a new report: dropped here, before it costs any model time.
        if len(A):
            kept_rows, dup_rows = dedupe.dedupe_articles(A.to_dict("records"), S.known_urls([dedupe.url_key(u, l) for u, l in zip(A.url, A.lane)]))
            if dup_rows:
                keep_ids = {r["article_id"] for r in kept_rows}
                A = A[A.article_id.isin(keep_ids)].reset_index(drop=True)
                D = pd.concat([D, pd.DataFrame(dup_rows)], ignore_index=True) if len(D) else pd.DataFrame(dup_rows)
                for lane in {r["lane"] for r in dup_rows}:
                    n = {}
                    for r in dup_rows:
                        if r["lane"] == lane:
                            n[r["drop_reason"]] = n.get(r["drop_reason"], 0) + 1
                    if lane in stats:
                        for k, v in n.items():
                            stats[lane]["dropped"][k] = stats[lane]["dropped"].get(k, 0) + v
                        stats[lane]["kept"] = max(0, stats[lane].get("kept", 0) - sum(n.values()))
        counts["lanes"] = stats
        counts["articles_kept"], counts["articles_dropped"] = len(A), len(D)
        stage_rows.append((run_id, "fetch", round(time.time() - t_start, 1), sum(s["candidates"] for s in stats.values()), len(A), 0, None, None))
        log(f"fetched: kept {len(A)} dropped {len(D)} | " + json.dumps({k: (v["kept"], v["dropped"]) for k, v in stats.items()}))

        X_new, E_new = pd.DataFrame(), np.zeros((0, 1024), np.float16)
        if len(A):
            wait_gpu(10.0)
            progress(state="running", run_id=run_id, stage="per_article", articles=len(A))
            out_dir = STATE / "ticks" / f"run_{run_id}"
            res = stages.process_articles(A, out_dir, use_gemma=gemma, use_hybrid=hybrid)
            X_new, E_new = res["X"], res["E"]
            counts["notes"] = res["notes"]
            X_new, E_new, n_dup = _drop_duplicate_items(X_new, E_new, A)
            counts["items_duplicate_dropped"] = n_dup
            for name, t in res["timing"].items():
                stage_rows.append((run_id, name, t.get("secs"), t.get("items_in"), t.get("items_out"), t.get("gemma_calls", 0), t.get("gpu_gb"), t.get("skipped")))
            counts["items_new"] = len(X_new)
            if len(X_new):
                counts["zones_new"] = X_new.zone.value_counts().to_dict()

        # window stages over the whole working set
        as_of = (t1 - dt.timedelta(seconds=1)).replace(tzinfo=UTC).astimezone(L.IST).date()
        extra = A[["article_id", "lane", "event_time", "time_basis"]].drop_duplicates("article_id") if len(A) else pd.DataFrame(columns=["article_id", "lane", "event_time", "time_basis"])
        try:
            ec = db.evg_conn()
            try:
                n_orphan = Wn.drop_unpersisted(ec)              # items left over from a slice that failed before its persist
            finally:
                ec.close()
            if n_orphan:
                counts["unpersisted_items_dropped"] = n_orphan
        except Exception as e:  # noqa: BLE001
            counts["unpersisted_check_error"] = str(e)[:200]
        W, _E = Wn.update_working_set(X_new, E_new, extra, as_of)
        events = severity = stories = story_events = metrics_daily = top_movers = None
        hourly = event_vecs = None
        links = []
        summary = {}
        n_live = int((W.zone.isin(["in_scope"])).sum()) if len(W) else 0
        counts["window_items"], counts["window_in_scope"] = len(W), n_live
        if len(W) and len(X_new):
            wait_gpu(0.0)          # grouping picks GPU/CPU itself (GPU only with >= 3 GiB free); only the RAM/disk/gpu_full flags block here
            progress(state="running", run_id=run_id, stage="grouping")
            g = Wn.run_group(as_of, stories=build_stories)          # stories=False only in a backfill's in-between slices: the storyline stage is the slow one
            stage_rows.append((run_id, "grouping", g["secs"], len(W), None, 0, stages.gpu_peak_gb(), None))
            try:
                n_dup = Wn.fix_duplicate_story_ids() if build_stories else 0            # one id per storyline (TME can give the same id to both halves of a split)
                if n_dup:
                    counts["story_ids_renamed"] = n_dup
            except Exception as e:  # noqa: BLE001
                counts["story_id_fix_error"] = str(e)[:200]
            links = []
            progress(state="running", run_id=run_id, stage="continuation")
            t_c = time.time()
            try:                                        # a returning event keeps its id; never fails the run (the slice simply goes without links)
                ec = db.evg_conn()
                try:
                    cont = Wn.run_continuation(ec, mode="live")
                finally:
                    ec.close()
                links = cont.get("applied", [])
                counts["continuation"] = {"new": cont.get("n_new"), "seeds": cont.get("n_seeds"), "links": len(links)}
            except Exception as e:  # noqa: BLE001
                counts["continuation_error"] = str(e)[:200]
            stage_rows.append((run_id, "continuation", round(time.time() - t_c, 1), None, None, 0, None, None))
            progress(state="running", run_id=run_id, stage="severity")
            sv = Wn.run_severity()
            stage_rows.append((run_id, "severity", sv["secs"], None, None, 0, None, None))
            progress(state="running", run_id=run_id, stage="dynamics")
            dy = Wn.run_dynamics()
            stage_rows.append((run_id, "dynamics", dy["secs"], None, None, 0, None, None))
            events = pd.read_parquet(Wn.WORK / "win_events_fixed.parquet")
            severity = pd.read_parquet(Wn.WORK / "severity.parquet")
            if build_stories:
                stories = pd.read_parquet(Wn.WORK / "win_stories.parquet")
                story_events = pd.read_parquet(Wn.WORK / "win_stories_events.parquet")
            else:                                                 # not rebuilt this slice: the stored storylines stay as they are until the next slice that builds them
                stories, story_events = pd.DataFrame(), pd.DataFrame()
            metrics_daily = pd.read_parquet(Wn.WORK / "dyn" / "metrics_daily.parquet")
            top_movers = pd.read_parquet(Wn.WORK / "dyn" / "top_movers.parquet")
            hourly = S.hourly_metrics(W)
            try:                                        # one centroid per event, matched to the final event rows by id
                ev0 = pd.read_parquet(Wn.WORK / "win_events.parquet", columns=["event_id"])
                pos = {e: i for i, e in enumerate(ev0.event_id)}
                event_vecs = np.load(Wn.WORK / "win_events_emb.npy", mmap_mode="r")[[pos[e] for e in events.event_id]]
            except Exception:  # noqa: BLE001
                event_vecs = None
            counts["events"], counts["stories"] = len(events), len(stories)
            counts["events_multi_item"] = int((events.n_items > 1).sum())
        progress(state="running", run_id=run_id, stage="persist")
        t = time.time()
        summary = S.persist_tick(run_id=run_id, lanes_in_slice=lanes, slice_to=t1, A=A, D=D, X_new=X_new, E_new=E_new, W=W,
                                 events=events if events is not None else pd.DataFrame(columns=["event_id"]),
                                 severity=severity if severity is not None else pd.DataFrame(), stories=stories if stories is not None else pd.DataFrame(),
                                 story_events=story_events if story_events is not None else pd.DataFrame(), metrics_daily=metrics_daily, top_movers=top_movers,
                                 hourly=hourly, counts=counts, links=links, event_vecs=event_vecs)
        stage_rows.append((run_id, "persist", round(time.time() - t, 1), None, None, 0, None, None))
        counts.update(summary)
        # Location fallback from the GDELT tables (mentions -> event place, GKG) for events without an exact place. Never fails the run.
        progress(state="running", run_id=run_id, stage="geo_fallback")
        t = time.time()
        try:
            gstats = gdelt_geo.relocate_events(db.evg_conn(), db.src_conn())
            counts["geo_fallback"] = gstats
        except Exception as e:  # noqa: BLE001
            counts["geo_fallback"] = {"error": str(e)[:200]}
            log(f"geo_fallback failed (run continues): {e}")
        stage_rows.append((run_id, "geo_fallback", round(time.time() - t, 1), None, counts.get("geo_fallback", {}).get("events_updated"), 0, None, None))
        # Events whose place came from a generic or ambiguous place string ('Centre', 'Punjab', 'Victoria'): decide again with the event's own context. Never fails the run.
        progress(state="running", run_id=run_id, stage="geo_refine")
        t = time.time()
        try:
            counts["geo_refine"] = text_geo.refine_events(db.evg_conn())
        except Exception as e:  # noqa: BLE001
            counts["geo_refine"] = {"error": str(e)[:200]}
            log(f"geo_refine failed (run continues): {e}")
        stage_rows.append((run_id, "geo_refine", round(time.time() - t, 1), None, counts.get("geo_refine", {}).get("country_changed"), 0, None, None))
        # Then the text step for events that still have no place at all: places named in the headline / body / model place tags. Never fails the run.
        progress(state="running", run_id=run_id, stage="text_geo")
        t = time.time()
        try:
            counts["text_geo"] = text_geo.relocate_events(db.evg_conn())
        except Exception as e:  # noqa: BLE001
            counts["text_geo"] = {"error": str(e)[:200]}
            log(f"text_geo failed (run continues): {e}")
        stage_rows.append((run_id, "text_geo", round(time.time() - t, 1), None, counts.get("text_geo", {}).get("events_updated"), 0, None, None))
        # English translations of the non-English headlines / summaries / titles the UI shows (Gemma, at most 4 concurrent, paused under server pressure). Never fails the run.
        progress(state="running", run_id=run_id, stage="translate")
        t = time.time()
        try:
            counts["translate_source"] = translate.import_source_translations(db.evg_conn(), db.src_conn())      # what the data team already translated (raw.*_translated): no model call
        except Exception as e:  # noqa: BLE001
            counts["translate_source"] = {"error": str(e)[:200]}
            log(f"source translations failed (run continues): {e}")
        try:
            counts["translate"] = translate.translate_pending(db.evg_conn(), limit=150)
            counts["translate_articles"] = translate.translate_articles(db.evg_conn(), db.src_conn(), limit=8)         # full bodies for the article popup
        except Exception as e:  # noqa: BLE001
            counts["translate"] = {"error": str(e)[:200]}
            log(f"translate failed (run continues): {e}")
        stage_rows.append((run_id, "translate", round(time.time() - t, 1), counts.get("translate", {}).get("pending"), counts.get("translate", {}).get("translated"), counts.get("translate", {}).get("translated") or 0, None, None))
        counts["total_secs"] = round(time.time() - t_start, 1)
        S.finish_run(run_id, "ok", counts, stage_rows=stage_rows)
        prune_ticks()
        progress(state="idle", run_id=run_id, last="ok", secs=counts["total_secs"])
        log(f"run {run_id} ok in {counts['total_secs']}s | {json.dumps({k: v for k, v in counts.items() if k not in ('lanes',)}, default=str)[:600]}")
        return {"run_id": run_id, "status": "ok", "counts": counts}
    except Exception as e:  # noqa: BLE001
        err = f"{type(e).__name__}: {e}"
        log("run failed:", err)
        traceback.print_exc()
        counts["total_secs"] = round(time.time() - t_start, 1)
        S.finish_run(run_id, "failed", counts, error=err[:2000], stage_rows=stage_rows)
        progress(state="idle", run_id=run_id, last="failed", error=err[:300])
        return {"run_id": run_id, "status": "failed", "error": err}


def locked():
    STATE.mkdir(exist_ok=True)
    f = open(LOCK, "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("another tick is running (lock held); exiting")
        sys.exit(3)
    return f


def parse_t(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s)


def prune_ticks(keep: int = 5) -> None:
    """Each slice leaves its working files in state/ticks/run_<id> (3 to 20 MB). Only the newest few are useful for debugging; the rest would fill tower 2's local disk over weeks."""
    try:
        runs = sorted((d for d in (STATE / "ticks").glob("run_*") if d.is_dir()), key=lambda d: int(d.name.split("_")[1]))
        for d in runs[:-keep]:
            shutil.rmtree(d, ignore_errors=True)
    except Exception:  # noqa: BLE001
        pass


def source_now() -> dt.datetime | None:
    """The newest scraped_at in the gdelt and trusted source tables, in the sources' own clock. The raw tables hold naive LOCAL (IST) wall-clock times, not UTC (checked 2026-11-30: the newest
    article read 19:10 while the machine's UTC clock read 13:44), so the machine's UTC clock cannot say which slices are finished; the data itself does."""
    conn = db.src_conn()
    try:
        cur = conn.cursor()
        newest = []
        for table in ("raw.scraped_articles", "raw.scraped_articles_trusted"):
            cur.execute(f"select max(scraped_at) from {table}")
            v = cur.fetchone()[0]
            if v is not None:
                newest.append(v)
        return max(newest) if newest else None
    finally:
        conn.close()


PIPELINE_STOP = STATE / "pipeline.stop"          # `touch` it: the live loop (and the backfill driver) stop cleanly before the next slice


def live_loop(lanes, cap, gemma, hybrid, lag_min: int = 3, stories_every_h: float = 6):
    """Every :00/:30 plus a lag so the source's own 30-minute job has finished. Processes [watermark - 10 min, slot);
    when the watermark has caught up it just sleeps to the next slot, and an empty slice is a cheap heartbeat run.
    Storylines (the slowest stage once the window is full, about 25 minutes) are rebuilt every `stories_every_h` hours instead of every slice;
    a failed slice is retried after a growing pause instead of in a tight loop. Stops cleanly when state/pipeline.stop exists."""
    lag = dt.timedelta(minutes=max(lag_min, 10))          # rows of the newest minutes may still be arriving with earlier times
    last_story = None
    fails = 0
    while True:
        if PIPELINE_STOP.exists():
            log(f"{PIPELINE_STOP.name} exists: live loop stopped (delete it and start again to continue)")
            return
        try:
            newest = source_now()
        except Exception as e:  # noqa: BLE001
            log(f"source clock not readable ({e}); retrying in 60s")
            time.sleep(60)
            continue
        if newest is None:
            time.sleep(60)
            continue
        edge = newest - lag
        slot = edge.replace(minute=30 if edge.minute >= 30 else 0, second=0, microsecond=0)
        wm = [w for w in (S.get_watermark(l) for l in lanes) if w]
        wm_min = min(wm) if wm else None
        if wm_min is not None and wm_min >= slot:
            progress(state="sleeping", watermark=str(wm_min), newest_source=str(newest))
            time.sleep(60)                                     # polled: the next slot opens when the sources' newest data passes it
            continue
        t0 = wm_min - dt.timedelta(minutes=10) if wm_min else slot - dt.timedelta(minutes=30)
        build = stories_every_h <= 0 or last_story is None or (slot - last_story) >= dt.timedelta(hours=stories_every_h)
        r = run_slice(t0, slot, kind="live", lanes=lanes, cap=cap, gemma=gemma, hybrid=hybrid, build_stories=build)
        if r["status"] == "ok":
            fails = 0
            if build:
                last_story = slot
        else:
            fails += 1
            pause = min(900, 60 * 2 ** min(fails, 4))
            log(f"live slice failed ({fails} in a row): next try in {pause}s")
            progress(state="backoff", reason=str(r.get("error", ""))[:200], retry_in=pause)
            time.sleep(pause)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="t0"); ap.add_argument("--to", dest="t1")
    ap.add_argument("--backfill", action="store_true"); ap.add_argument("--chunk-h", type=float, default=6)
    ap.add_argument("--live", action="store_true"); ap.add_argument("--lanes", default=",".join(ALL_LANES))
    ap.add_argument("--cap", default="", help="max articles per lane per slice: N, or gdelt=N,trusted=N (0/unnamed = no cap)")
    ap.add_argument("--no-gemma", action="store_true"); ap.add_argument("--no-hybrid", action="store_true")
    ap.add_argument("--kind", default=None)
    ap.add_argument("--stories-every-h", type=float, default=6, help="live: rebuild the storylines at most this often (0 = every slice)")
    ap.add_argument("--gemma-conc", type=int, default=0, help="review-band concurrency (2 x this many Gemma calls in flight); 0 = the default of 4")
    a = ap.parse_args()
    if a.gemma_conc:
        os.environ["EVG_TEACHER_CONC"] = str(min(13, max(1, a.gemma_conc)))
    lanes = tuple(x for x in a.lanes.split(",") if x)
    lock = locked()  # noqa: F841  (held for the life of the process)
    if a.live:
        live_loop(lanes, parse_cap(a.cap), not a.no_gemma, not a.no_hybrid, stories_every_h=a.stories_every_h)
        return
    t0, t1 = parse_t(a.t0), parse_t(a.t1)
    if a.backfill:
        step = dt.timedelta(hours=a.chunk_h)
        cur = t0
        while cur < t1:
            nxt = min(cur + step, t1)
            r = run_slice(cur, nxt, kind="backfill", lanes=lanes, cap=parse_cap(a.cap), gemma=not a.no_gemma, hybrid=not a.no_hybrid)
            if r["status"] != "ok":
                log("backfill stopped at failed slice"); sys.exit(1)
            cur = nxt
    else:
        r = run_slice(t0, t1, kind=a.kind or "replay", lanes=lanes, cap=parse_cap(a.cap), gemma=not a.no_gemma, hybrid=not a.no_hybrid)
        sys.exit(0 if r["status"] == "ok" else 1)


if __name__ == "__main__":
    main()
