#!/usr/bin/env python3
"""Live pipeline cycle (run hourly by cron): newly ingested OpenSearch articles -> classify -> QA -> map to GDELT -> metrics.

  .venv/bin/python scripts/run_cycle.py --once [--init-watermark ISO]      # one cycle (what cron runs)
  .venv/bin/python scripts/run_cycle.py --status                           # freshness / last success / next run / failures (JSON)
  .venv/bin/python scripts/run_cycle.py --clear-halt                       # after fixing the cause of a halt

Live processing only: there is no historical backfill. The first cycle starts at the stored watermark (or --init-watermark).

One cycle (all steps are the existing scripts, so every check and single-transaction write is unchanged):
  0. lock        pg advisory lock (7411, 2): a second cycle exits at once; cron also wraps the call in flock.
  1. resume      a run that was classified but not yet QA'd/mapped (tmc.pipeline_watermark 'cycle_pending') is finished FIRST, so a
                 failure between classify and map can never leave articles that are labelled but unmapped.
  2. track       docs ingested in (watermark - overlap, now - lag] AND (published within --published-days OR undated). The overlap
                 re-reads the last hour so documents that became searchable late are not missed (already-labelled ones are skipped by
                 the classifier's intake and by the table's primary key); the published filter ignores bulk re-index bursts.
  3. classify    scripts/classify_articles.py --collapse-latest-copy   (one run_log row, one transaction, idempotent)
  4. QA          analysis/stage2_qa.py --run-id N must PASS
  5. map         scripts/map_events.py --run-id N
  6. watermark   advanced to the scan's upper bound only after 3-5 succeeded; the pending record is cleared in the same step
  6b. re-map     the live runs of the last --remap-hours are mapped again (idempotent) so GDELT mentions that arrive later still link
  7. metrics     scripts/build_metrics.py --days D (rolling window ending at the newest data; validated, then swapped in atomically);
                 a failed or lock-skipped metrics build never rolls back classified data and is retried next cycle.
Failures: transient ones (classify/map errors, OpenSearch/DB outages) leave the watermark and pending record untouched and are retried by the next
cycle; after --max-failures consecutive failures, or on any QA FAIL, the cycle HALTS (row 'cycle_halt'); it refuses to run until --clear-halt.
Every cycle writes a tmc.run_log row (stage 'cycle', counts JSON) and reports/cycle_status.json.
"""

import argparse
import csv
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import psycopg  # noqa: E402
from psycopg.types.json import Jsonb  # noqa: E402

from config.settings import MODEL_VERSION, REPORTS_DIR, ROOT, advisory_lock, get_logger, opensearch_settings, resolve_dsn, schema_name  # noqa: E402
from tmc import db, recovery, resolve  # noqa: E402
from tmc.ingest import freshness, os_articles, plane_parity, rewrite_watch  # noqa: E402
from tmc.os_client import make_client  # noqa: E402

log = get_logger("cycle")
PY = str(ROOT / ".venv" / "bin" / "python")
STATUS = REPORTS_DIR / "cycle_status.json"
WM_KEY, HALT_KEY, DUE_KEY, PENDING_KEY = "cycle_ingested_until", "cycle_halt", "cycle_metrics_due", "cycle_pending"
FAIL_KEY, ERR_KEY, OK_KEY = "cycle_consecutive_failures", "cycle_last_error", "cycle_last_success_at"
LOCK = (7411, 2)
LIST_FIELDS = [f for f in os_articles.FIELDS if f != "embedding"]


# ---------------------------------------------------------------- state in tmc.pipeline_watermark
def wm_get(dsn, s, key):
    r = db.fetch_one(dsn, f"SELECT value FROM {s}.pipeline_watermark WHERE stage = %s", (key,))
    return r["value"] if r else None


def wm_set(dsn, s, key, value):
    with db.connect(dsn) as c:
        with c.cursor() as cur:
            cur.execute(f"INSERT INTO {s}.pipeline_watermark (stage, value) VALUES (%s, %s) "
                        f"ON CONFLICT (stage) DO UPDATE SET value = EXCLUDED.value, updated_at = now()", (key, str(value)))
        c.commit()


def wm_del(dsn, s, key):
    with db.connect(dsn) as c:
        with c.cursor() as cur:
            cur.execute(f"DELETE FROM {s}.pipeline_watermark WHERE stage = %s", (key,))
        c.commit()


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def sh(args, timeout=None):
    """run one pipeline script; its output is captured (for error messages) AND streamed line by line to logs/cycle_steps.log,
    so classification / QA / mapping / metrics can be watched live with `tail -F logs/cycle_steps.log`"""
    t = time.time()
    steps_log = ROOT / "logs" / "cycle_steps.log"
    steps_log.parent.mkdir(exist_ok=True)
    lines = []
    with open(steps_log, "a", buffering=1) as f:
        f.write(f"\n===== {datetime.now(timezone.utc).isoformat(timespec='seconds')} UTC  {' '.join(args)} =====\n")
        p = subprocess.Popen([PY, "-u"] + args, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        timer = threading.Timer(timeout, p.kill) if timeout else None
        if timer:
            timer.start()
        try:
            for line in p.stdout:
                if "INFO opensearch" in line:
                    continue
                lines.append(line.rstrip("\n"))
                f.write(line)
            p.wait()
        finally:
            if timer:
                timer.cancel()
        f.write(f"===== exit {p.returncode} after {round(time.time() - t)} s =====\n")
    return p.returncode, round(time.time() - t), "\n".join(lines)


# ---------------------------------------------------------------- tracking
def new_docs_query(after, upper, published_since):
    return {"bool": {"filter": [{"range": {"ingested_at": {"gt": after, "lte": upper}}}],
                     "should": [{"range": {"published_at": {"gte": published_since}}},
                                {"bool": {"must_not": [{"exists": {"field": "published_at"}}]}}],
                     "minimum_should_match": 1}}


def iter_new(client, index, after, upper, published_since, page=1000):
    body = {"size": page, "_source": LIST_FIELDS, "sort": os_articles.SORT, "query": new_docs_query(after, upper, published_since)}
    after_key = None
    while True:
        if after_key is not None:
            body["search_after"] = after_key
        hits = client.search(index=index, body=body, request_timeout=240)["hits"]["hits"]
        if not hits:
            return
        for h in hits:
            yield h["_source"]
        after_key = hits[-1]["sort"]


def build_population(dsn, s, client, index, after, upper, published_days):
    """-> (csv path or None, intake counts)"""
    now = datetime.now(timezone.utc)
    since = iso(now - timedelta(days=published_days))
    already = {(r["source_table"], r["article_id"]) for r in db.fetch(
        dsn, f"SELECT source_table, article_id FROM {s}.v_article_label_all WHERE model_version = %s", (MODEL_VERSION,))}
    docs, intake = os_articles.select_population(iter_new(client, index, after, upper, since), float("inf"), already)
    if not docs:
        return None, intake
    out = ROOT / "populations"
    out.mkdir(exist_ok=True)
    path = out / f"CYCLE_{now.strftime('%Y%m%dT%H%M%S')}.csv"
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(("source_table", "article_id", "url", "content_hash", "ingested_at", "published_at"))
        for d in docs:
            w.writerow([d["source_table"], int(d["article_id"]), d.get("url") or "", d.get("content_hash") or "", d.get("ingested_at") or "", d.get("published_at") or ""])
    path.with_suffix(".json").write_text(json.dumps(dict(window=dict(ingested_after=after, ingested_until=upper, published_since=since), intake=intake, rows=len(docs)), indent=1))
    return path, intake


# ---------------------------------------------------------------- cycle log + status
def log_start(dsn, s, config):
    with db.connect(dsn) as c:
        with c.cursor() as cur:
            cur.execute(f"INSERT INTO {s}.run_log (stage, status, note, config) VALUES ('cycle', 'running', 'hourly live cycle', %s) RETURNING run_id", (Jsonb(config),))
            rid = cur.fetchone()["run_id"]
        c.commit()
    return rid


def log_end(dsn, s, rid, status, counts, note=""):
    with db.connect(dsn) as c:
        with c.cursor() as cur:
            cur.execute(f"UPDATE {s}.run_log SET status = %s, finished_at = now(), counts = %s, note = %s WHERE run_id = %s",
                        (status, Jsonb(counts), note[:900], rid))
        c.commit()


def next_run_time(minute, now=None):
    """next occurrence of HH:<minute> (the hourly cron slot) strictly after `now`"""
    now = now or datetime.now(timezone.utc)
    t = now.replace(minute=minute % 60, second=0, microsecond=0)
    return t if t > now else t + timedelta(hours=1)


def defer_status(dsn, s):
    """is the cycle deferred by an active rewrite wave, since when, and has the long-deferral alert fired? (read-only; absent before schema v5)"""
    try:
        r = db.fetch_one(dsn, f"""SELECT (SELECT max(at) FROM {s}.rewrite_gate_event WHERE kind = 'defer') AS last_defer,
                                         (SELECT max(at) FROM {s}.rewrite_gate_event WHERE kind = 'proceed') AS last_proceed,
                                         (SELECT max(at) FROM {s}.rewrite_gate_event WHERE kind = 'alert') AS last_alert""")
    except Exception:  # noqa: BLE001
        return {}
    deferred = bool(r["last_defer"]) and (not r["last_proceed"] or r["last_defer"] > r["last_proceed"])
    return dict(deferred=deferred, deferred_alert=bool(deferred and r["last_alert"] and (not r["last_proceed"] or r["last_alert"] > r["last_proceed"])),
                last_defer_at=r["last_defer"] and iso(r["last_defer"]))


def snapshot(dsn, s, a):
    """everything an operator or the UI needs: last success, next run, counts, failures, freshness. Read-only."""
    now = datetime.now(timezone.utc)
    last = db.fetch_one(dsn, f"SELECT run_id, status, started_at, finished_at, counts, note FROM {s}.run_log WHERE stage = 'cycle' ORDER BY run_id DESC LIMIT 1")
    ok = db.fetch_one(dsn, f"SELECT run_id, started_at, finished_at, counts FROM {s}.run_log WHERE stage = 'cycle' AND status = 'ok' ORDER BY run_id DESC LIMIT 1")
    day = db.fetch_one(dsn, f"""SELECT count(*) FILTER (WHERE status = 'ok') ok_cycles, count(*) FILTER (WHERE status = 'failed') failed_cycles,
                                      coalesce(sum((counts->>'new_articles')::int) FILTER (WHERE status = 'ok'), 0) new_articles
                                 FROM {s}.run_log WHERE stage = 'cycle' AND started_at > now() - interval '24 hours'""")
    build = db.fetch_one(dsn, f"SELECT built_at, horizon, window_start, days FROM {s}.m_build_log WHERE stages LIKE '%swap%' ORDER BY built_at DESC LIMIT 1")
    wm = wm_get(dsn, s, WM_KEY)
    age = lambda t: None if t is None else round((now - t).total_seconds() / 60, 1)
    horizon = build["horizon"] if build else None
    return dict(
        now=iso(now), state=("halted" if wm_get(dsn, s, HALT_KEY) else "ok" if last and last["status"] == "ok" else (last["status"] if last else "never run")),
        halt=wm_get(dsn, s, HALT_KEY), pending_run=json.loads(wm_get(dsn, s, PENDING_KEY)) if wm_get(dsn, s, PENDING_KEY) else None,
        schedule=f"hourly at :{a.schedule_minute:02d} UTC (cron)", next_run=iso(next_run_time(a.schedule_minute, now)),
        last_attempt=dict(run_id=last["run_id"], status=last["status"], started_at=iso(last["started_at"]), finished_at=last["finished_at"] and iso(last["finished_at"]), counts=last["counts"], note=last["note"]) if last else None,
        last_success=dict(run_id=ok["run_id"], finished_at=iso(ok["finished_at"]), minutes_ago=age(ok["finished_at"]), counts=ok["counts"]) if ok else None,
        consecutive_failures=int(wm_get(dsn, s, FAIL_KEY) or 0), last_error=wm_get(dsn, s, ERR_KEY),
        last_24h=dict(day), watermark_ingested_until=wm, watermark_lag_minutes=age(datetime.fromisoformat(wm)) if wm else None, metrics_due=bool(wm_get(dsn, s, DUE_KEY)),
        watermark_final_until=wm_get(dsn, s, recovery.FINAL_KEY), **defer_status(dsn, s),
        data_freshness=dict(metrics_built_at=build and iso(build["built_at"]), metrics_built_minutes_ago=build and age(build["built_at"]), metrics_horizon=horizon and iso(horizon),
                            metrics_horizon_minutes_ago=age(horizon), window_start=build and iso(build["window_start"]), window_days=build and build["days"]))


def write_status(dsn, s, a):
    try:
        STATUS.write_text(json.dumps(snapshot(dsn, s, a), indent=1, default=str))
    except Exception as exc:                                         # status must never break a cycle
        log.warning("could not write status: %s", exc)


# ---------------------------------------------------------------- failure policy
def halt_record(kind, reason, run_id=None):
    """the stored halt: JSON with the kind of halt (qa | plane | failures), so --clear-halt can be gated (tmc/recovery.can_clear_halt)"""
    return json.dumps(dict(at=iso(datetime.now(timezone.utc)), kind=kind, run_id=run_id, reason=reason[:900]))


def fail(dsn, s, a, rid, counts, reason, halt_now=False, kind=None, run_id=None):
    if run_id is None:
        m_ = re.search(r"run (\d+)", reason)
        run_id = int(m_.group(1)) if m_ else None
    n = int(wm_get(dsn, s, FAIL_KEY) or 0) + 1
    wm_set(dsn, s, FAIL_KEY, n)
    wm_set(dsn, s, ERR_KEY, f"{iso(datetime.now(timezone.utc))} {reason}"[:900])
    if halt_now or n >= a.max_failures:
        wm_set(dsn, s, HALT_KEY, halt_record(kind or ("qa" if "QA failed" in reason else "failures"), reason, run_id))
        if (kind == "qa" or "QA failed" in reason) and run_id is not None:
            try:                                                        # the run enters the recovery state machine as HALTED
                with db.connect(dsn) as c:
                    recovery.start(c, s, run_id, reason[:300])
            except Exception:  # noqa: BLE001
                log.exception("could not record the HALTED recovery event")
        log.error("HALT after %d consecutive failure(s): %s", n, reason)
        status = "halted"
    else:
        log.error("cycle failed (%d/%d), will retry next cycle: %s", n, a.max_failures, reason)
        status = "failed"
    log_end(dsn, s, rid, "failed", dict(counts, failure=reason[:300], consecutive_failures=n, halted=status == "halted"), reason)
    return status


SOURCE_TABLES = ("scraped_articles_trusted", "scraped_articles")


def resolve_stage(a, dsn, s, run_id, counts):
    """QA_VALIDATED -> CONTENT_VERSIONS_RESOLVED -> EVENTS_REFRESHED. Observes source changes, reclassifies changed articles with a fresh
    encode (fail closed), refreshes the events of every article whose eligibility changed. -> None | (reason, halt_now)"""
    from tmc.events import aggregate
    try:
        report = json.loads((REPORTS_DIR / f"stage2_qa_run{run_id}.json").read_text())
        cfg = opensearch_settings()
        client = make_client(cfg)
        with db.connect(dsn) as conn:
            recovery.advance(conn, s, run_id, "QA_VALIDATED", "qa", lambda c: recovery.check_qa_validated(report))
            for t_ in SOURCE_TABLES:
                counts.setdefault("freshness", {})[t_] = {k: v for k, v in freshness.reconcile(conn, s, t_, run_id=run_id, source="cycle").items()
                                                          if k in ("windows_verified", "windows_changed", "present_observations", "missing_observations", "seconds", "skipped")}

            todo = resolve.unresolved_keys(conn, s)
            conn.rollback()
            counts["resolve"] = dict(reclassifiable=len(todo["reclassifiable"]), blocked={k: len(v) for k, v in todo["blocked"].items()})
            prepared = resolve.prepare_reclassification(conn, s, todo["reclassifiable"], client, cfg["index"]) if todo["reclassifiable"] else \
                dict(requested=0, prepared=[], skipped={}, spec=None, encode_seconds=0.0)           # long encode: NO transaction open
            counts["resolve"].update(encode_seconds=prepared["encode_seconds"], skipped={k: len(v) for k, v in prepared["skipped"].items()})

            def reclassify(c):
                if prepared["prepared"]:
                    r = resolve.insert_prepared(c, s, prepared)
                    counts["resolve"].update(inserted=r["inserted"], run_id=r["run_id"])

            recovery.advance(conn, s, run_id, "CONTENT_VERSIONS_RESOLVED", "resolve", lambda c: recovery.check_content_resolved(c, s, None, skipped=prepared["skipped"]), stage_fn=reclassify)

            held = {}

            def refresh(c):
                keys, wms = resolve.keys_to_refresh(c, s)
                held["keys"] = keys
                counts["events_refresh"] = dict(keys=len(keys), **aggregate.refresh_for_articles(c, s, keys)) if keys else dict(keys=0)
                resolve.save_refresh_wms(c, s, wms)

            recovery.advance(conn, s, run_id, "EVENTS_REFRESHED", "refresh", lambda c: recovery.check_events_refreshed(c, s, [run_id], keys=held.get("keys", [])), stage_fn=refresh)
    except recovery.GateFailed as exc:
        return f"recovery gate {exc.state} failed for classify run {run_id}: {json.dumps(exc.result, default=str)[:300]}", False
    return None


def mapping_stage(a, dsn, s, run_id, upper, counts):
    """MAPPING_VALIDATED once map_events has run: the sampled SQL vote equals the Python vote on the current eligible labels"""
    try:
        with db.connect(dsn) as conn:
            recovery.advance(conn, s, run_id, "MAPPING_VALIDATED", "map", lambda c: dict(recovery.check_mapping_validated(c, s, [run_id]), upper=upper))
    except recovery.GateFailed as exc:
        return f"recovery gate {exc.state} failed for classify run {run_id}: {json.dumps(exc.result, default=str)[:300]}", False
    return None


def qa_already_passed(dsn, s, run_id, qa_md):
    """the recovery state if this run already passed QA (state >= QA_VALIDATED and its report says PASS), else None. A resume re-ran QA every hour
    (about 10 minutes each) although the pass was already recorded."""
    with db.connect(dsn) as conn:
        state = recovery.current_state(conn, s, run_id)
        conn.rollback()
    if recovery.ORDER.get(state, -1) >= recovery.ORDER["QA_VALIDATED"] and qa_md.exists() and "**PASS**" in qa_md.read_text():
        return state
    return None


def finish_run(a, dsn, s, run_id, upper, counts):
    """QA -> resolve content versions -> refresh events -> map -> validate mapping -> advance the intake watermark, for a classified run.
    -> None on success, else (reason, halt_now). The FINAL watermark moves later, only when the run reaches COMPLETE (after metrics)."""
    qa_md = REPORTS_DIR / f"stage2_qa_run{run_id}.md"
    qa_state = qa_already_passed(dsn, s, run_id, qa_md)
    if qa_state:
        rc, secs, out = 0, 0, ""                                    # a resumed run already passed QA (recorded as QA_VALIDATED): QA is not repeated
        counts["qa_skipped"] = f"already {qa_state}"
    else:
        rc, secs, out = sh(["analysis/stage2_qa.py", "--run-id", str(run_id)])
    counts["qa_seconds"] = secs
    if rc != 0 or not qa_md.exists() or "**PASS**" not in qa_md.read_text():      # exit code AND report: a stale report never counts
        return f"stage-2 QA failed for classify run {run_id} (see reports/stage2_qa_run{run_id}.md)" if qa_md.exists() else f"stage-2 QA did not run for run {run_id}: {out[-300:]}", True
    counts["qa"] = "PASS"
    err = resolve_stage(a, dsn, s, run_id, counts)
    if err:
        return err
    rc, secs, out = sh(["scripts/map_events.py", "--run-id", str(run_id)])
    counts["map_seconds"] = secs
    if rc != 0:
        return f"map failed for classify run {run_id} (exit {rc}): {out[-400:]}", False
    err = mapping_stage(a, dsn, s, run_id, upper, counts)
    if err:
        return err
    wm_set(dsn, s, WM_KEY, upper)                                   # only now: classify + QA + resolve + map all succeeded
    wm_del(dsn, s, PENDING_KEY)
    wm_set(dsn, s, DUE_KEY, "1")
    return None


def pre_steps(a, dsn, s, counts, client, index):
    """before any scan: (1) Tier-0 wave awareness, (2) freshness pass over the source rows, (3) rotating plane parity.
    -> 'proceed' | 'deferred'. A conflict above the threshold is an alert (counts['plane_alert']); it never falls back to the other plane and never halts."""
    with db.connect(dsn) as conn:
        d = rewrite_watch.decide(conn, s, client, index, alert_after_hours=a.defer_alert_hours)
        if not d["proceed"]:
            counts["deferred"] = dict(reason=d["reason"], alert=d["alert"], since=str(d["deferred_since"]), content=d.get("content"))
            return "deferred"
        if d.get("content"):                                           # proceeding through a re-stamp-only wave: keep the measured share
            counts["wave"] = dict(reason=d["reason"], content=d["content"])
        for t_ in SOURCE_TABLES:
            counts.setdefault("freshness", {})[t_] = {k: v for k, v in freshness.reconcile(conn, s, t_, source="cycle").items()
                                                      if k in ("windows_verified", "windows_changed", "present_observations", "missing_observations", "seconds", "skipped")}
        for t_ in SOURCE_TABLES:                                       # conflicts are mostly sync lag: re-check the known ones every cycle
            counts.setdefault("plane_recheck", {})[t_] = plane_parity.recheck_conflicts(conn, s, t_, client, index)
        hour = datetime.now(timezone.utc).hour
        for t_ in SOURCE_TABLES:
            n = len(plane_parity.labelled_ids(conn.cursor(), s, t_))
            conn.rollback()
            mod = max(1, n // a.parity_sample)
            rep = plane_parity.run_parity(conn, s, t_, client, index, mod=mod, rem=hour % mod)
            g = plane_parity.gate(rep)
            counts.setdefault("plane_parity", {})[t_] = dict(compared=rep["compared"], conflicts=rep["conflict"], passed=g["passed"], seconds=rep["seconds"])
            if not g["passed"]:                                        # alert only: each conflicting label is already ineligible (validity 'plane_conflict'), so
                log.error("plane parity gate failed for %s: %s (alert only; conflicting labels stay ineligible, the cycle continues)", t_, g["reasons"])
                counts.setdefault("plane_alert", {})[t_] = g["reasons"]   # halting the whole pipeline for a sync-lag spike is what stalled it for 40 h
    return "proceed"


def complete_ready(a, dsn, s, counts, build_id):
    """after a successful metrics build: every run waiting at MAPPING_VALIDATED passes METRICS_BUILT and COMPLETE; the FINAL watermark moves here"""
    done = []
    with db.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(f"""SELECT run_id, check_result FROM {s}.v_recovery_state WHERE state = 'MAPPING_VALIDATED' ORDER BY run_id""")
            waiting = [(r["run_id"], (r["check_result"] or {}).get("upper")) for r in cur.fetchall()]
        conn.rollback()
        for run_id, upper in waiting:
            try:
                recovery.advance(conn, s, run_id, "METRICS_BUILT", "metrics", lambda c: recovery.check_metrics_built(c, s, build_id))
                if upper:
                    recovery.complete(conn, s, run_id, upper)
                    done.append(run_id)
            except recovery.GateFailed as exc:
                counts.setdefault("complete_blocked", {})[run_id] = exc.result
    counts["completed_runs"] = done


# ---------------------------------------------------------------- one cycle
def cycle(a, dsn, s):
    t0 = time.time()
    halt = wm_get(dsn, s, HALT_KEY)
    if halt:
        log.error("halted: %s", halt)
        return "halted"
    rid = log_start(dsn, s, dict(published_days=a.published_days, lag_min=a.lag_min, overlap_min=a.overlap_min, metrics_days=a.metrics_days, model_version=MODEL_VERSION))
    counts = dict(new_articles=0)
    try:
        # 1. finish a previously classified run first
        pending = wm_get(dsn, s, PENDING_KEY)
        if pending:
            p = json.loads(pending)
            log.warning("resuming pending run %s (classified but not yet QA'd/mapped)", p["run_id"])
            err = finish_run(a, dsn, s, p["run_id"], p["upper"], counts)
            counts["resumed_run"] = p["run_id"]
            if err:
                return fail(dsn, s, a, rid, counts, err[0], halt_now=err[1])
        wm = wm_get(dsn, s, WM_KEY)
        if not wm:
            wm = a.init_watermark or iso(datetime.now(timezone.utc) - timedelta(hours=24))
            wm_set(dsn, s, WM_KEY, wm)
            log.info("watermark initialised to %s", wm)
        upper = iso(datetime.now(timezone.utc) - timedelta(minutes=a.lag_min))
        after = iso(datetime.fromisoformat(wm) - timedelta(minutes=a.overlap_min))
        counts.update(watermark_from=wm, scan_after=after, scan_until=upper)
        if upper <= wm:
            counts["note"] = "nothing to scan"
            log_end(dsn, s, rid, "ok", counts)
            return "idle"
        cfg = opensearch_settings()
        client = make_client(cfg)
        pre = pre_steps(a, dsn, s, counts, client, cfg["index"])
        if pre == "deferred":                                          # a rewrite wave is active: not a failure, not a halt, no watermark change
            counts["note"] = "deferred: rewrite wave active"
            log_end(dsn, s, rid, "ok", counts, "deferred")
            return "deferred"
        if pre != "proceed":
            return fail(dsn, s, a, rid, counts, pre[0], halt_now=pre[1], kind="plane")
        # 2-3. track + classify (retry once if a parallel process labelled some docs between the scan and the classify)
        run_id = None
        for attempt in (1, 2):
            path, intake = build_population(dsn, s, client, cfg["index"], after, upper, a.published_days)
            counts["intake"] = intake
            if path is None:
                break
            rc, secs, out = sh(["scripts/classify_articles.py", "--population-file", str(path), "--collapse-latest-copy", "--note", f"cycle ingested ({after}, {upper}]"])
            m = re.search(r"committed run_id=(\d+) inserted=(\d+)", out)
            if rc == 0 and m:
                run_id, counts["new_articles"], counts["classify_seconds"] = int(m.group(1)), int(m.group(2)), secs
                break
            if "pass intake" in out and attempt == 1:
                log.warning("population changed under us; rebuilding once")
                continue
            return fail(dsn, s, a, rid, counts, f"classify failed (exit {rc}): {out[-500:]}")
        if run_id is None:                                          # nothing new in this window
            wm_set(dsn, s, WM_KEY, upper)
            wm_set(dsn, s, FAIL_KEY, 0)
            wm_set(dsn, s, OK_KEY, iso(datetime.now(timezone.utc)))
            wm_del(dsn, s, ERR_KEY)
            counts["seconds"] = round(time.time() - t0)
            post_steps(a, dsn, s, counts)
            log_end(dsn, s, rid, "ok", counts)
            return "idle"
        counts["classify_run"] = run_id
        wm_set(dsn, s, PENDING_KEY, json.dumps(dict(run_id=run_id, upper=upper)))   # classified & committed: survives a crash or a failed step
        # 4-6. QA, map, watermark
        err = finish_run(a, dsn, s, run_id, upper, counts)
        if err:
            return fail(dsn, s, a, rid, counts, err[0], halt_now=err[1])
        wm_set(dsn, s, FAIL_KEY, 0)
        wm_set(dsn, s, OK_KEY, iso(datetime.now(timezone.utc)))
        wm_del(dsn, s, ERR_KEY)                                      # the last error is only meaningful until the next success
        log.info("cycle ok: %d new articles (run %d), watermark -> %s", counts["new_articles"], run_id, upper)
        # 7. late-arriving GDELT links, then metrics
        post_steps(a, dsn, s, counts)
        counts["seconds"] = round(time.time() - t0)
        log_end(dsn, s, rid, "ok", counts)
        return "ok"
    except Exception as exc:                                        # unexpected (OpenSearch/DB outage, bug): retry next cycle, halt after --max-failures
        log.exception("cycle crashed")
        return fail(dsn, s, a, rid, counts, f"unexpected error: {exc!r}"[:600])


def post_steps(a, dsn, s, counts):
    """re-map + metrics run AFTER the new articles are safely classified, QA'd, mapped and the watermark advanced, so a failure here is
    reported in the cycle's counts and retried next cycle; it never marks the data cycle failed or counts toward a halt."""
    try:
        remap_recent(a, dsn, s, counts)
    except Exception as exc:  # noqa: BLE001
        log.exception("re-map step crashed")
        counts["remap"] = dict(error=repr(exc)[:300])
    try:
        counts["metrics"] = maybe_metrics(a, dsn, s)
    except Exception as exc:  # noqa: BLE001
        log.exception("metrics step crashed")
        counts["metrics"] = f"ERROR {exc!r}"[:300]


def remap_recent(a, dsn, s, counts):
    """GDELT mention rows reach raw.* some time after an article is ingested, so an article classified this hour may not be linkable yet.
    Re-map the live cycle's classify runs of the last --remap-hours: map_events is idempotent (ON CONFLICT DO NOTHING, event_label recomputed),
    so only links that appeared since are added. Never fatal: a failure is reported and retried next cycle."""
    if a.remap_hours <= 0:
        return
    runs = [r["run_id"] for r in db.fetch(dsn, f"""SELECT run_id FROM {s}.run_log WHERE stage = 'classify' AND status = 'ok' AND note LIKE 'cycle ingested%%'
                                                    AND finished_at > now() - %s * interval '1 hour' ORDER BY run_id""", (a.remap_hours,))]
    if not runs:
        return
    rc, secs, out = sh(["scripts/map_events.py"] + [x for r in runs for x in ("--run-id", str(r))])
    m = re.search(r'"article_event_map": (\d+)', out)
    counts["remap"] = dict(runs=len(runs), seconds=secs, exit=rc, new_event_links=int(m.group(1)) if m else None)
    if rc != 0:
        log.error("re-map of recent runs failed (exit %s): %s", rc, out[-400:])
    elif m and int(m.group(1)) > 0:
        wm_set(dsn, s, DUE_KEY, "1")


def maybe_metrics(a, dsn, s):
    if not wm_get(dsn, s, DUE_KEY):
        return "not due"
    last = db.fetch_one(dsn, f"SELECT max(finished_at) AS t FROM {s}.run_log WHERE stage = 'metrics' AND status = 'ok'")["t"]
    age_min = (datetime.now(timezone.utc) - last).total_seconds() / 60 if last else 1e9
    if age_min < a.metrics_every_min:
        return f"deferred (last good build {age_min:.0f} min ago < {a.metrics_every_min:.0f})"
    build_id = f"cycle-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    rc, secs, out = sh(["scripts/build_metrics.py", "--days", str(a.metrics_days), "--build-id", build_id])
    if rc != 0 and ("DiskFull" in out or "No space left on device" in out):
        # the database host ran out of the shared memory its parallel workers use (seen at production scale): retry ONCE with parallel workers
        # disabled for every connection of the build (libpq reads PGOPTIONS), under a fresh build id. Slower, but it cannot hit that memory.
        log.warning("metrics build hit 'No space left on device' on the database host; retrying once without parallel workers")
        build_id = f"{build_id}-noparallel"
        old_opts = os.environ.get("PGOPTIONS")
        os.environ["PGOPTIONS"] = ((old_opts + " ") if old_opts else "") + "-c max_parallel_workers_per_gather=0"
        try:
            rc, secs, out = sh(["scripts/build_metrics.py", "--days", str(a.metrics_days), "--build-id", build_id])
        finally:
            if old_opts is None:
                os.environ.pop("PGOPTIONS", None)
            else:
                os.environ["PGOPTIONS"] = old_opts
    if rc == 0:
        wm_del(dsn, s, DUE_KEY)
        log.info("metrics rebuilt over %d days in %d s", a.metrics_days, secs)
        counts_ = {}
        complete_ready(a, dsn, s, counts_, build_id)               # METRICS_BUILT -> COMPLETE; only here does the FINAL watermark move
        return f"built in {secs}s; {json.dumps(counts_, default=str)}"
    if "another metrics build is running" in out:
        return "skipped (another metrics build holds the lock; retried next cycle)"
    log.error("metrics build failed (exit %s): %s", rc, out[-500:])
    return f"FAILED exit {rc} (classified data is intact; retried next cycle)"


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--status", action="store_true")
    mode.add_argument("--clear-halt", action="store_true")
    ap.add_argument("--lag-min", type=float, default=5.0, help="ignore docs ingested in the last N minutes (still being written)")
    ap.add_argument("--overlap-min", type=float, default=60.0, help="re-scan the last N minutes of the previous window (late-visible documents)")
    ap.add_argument("--published-days", type=int, default=3, help="only docs published within N days (or undated): ignores re-index bursts")
    ap.add_argument("--init-watermark", help="ISO UTC start used only when no watermark is stored (default: 24 h ago)")
    ap.add_argument("--remap-hours", type=float, default=24.0, help="re-map this cycle's classify runs of the last N hours to pick up late GDELT mentions (0 = off)")
    ap.add_argument("--metrics-every-min", type=float, default=0.0, help="minimum minutes between metrics builds (0 = every cycle with new data)")
    ap.add_argument("--metrics-days", type=int, default=43, help="rolling metrics window in days, ending at the newest data")
    ap.add_argument("--max-failures", type=int, default=3, help="consecutive failed cycles before the cycle halts")
    ap.add_argument("--defer-alert-hours", type=float, default=6.0, help="after this long deferred (rewrite wave active) ALERT; the cycle stays deferred, never resumes by timeout")
    ap.add_argument("--parity-sample", type=int, default=2000, help="docs per source table in the per-cycle rotating plane-parity sample")
    ap.add_argument("--regression-runs", type=int, nargs="*", default=[1474, 1484],
                    help="historical runs that must have a passing regression QA recorded before a QA halt can be cleared")
    ap.add_argument("--schedule-minute", type=int, default=35, help="UTC minute of the hour cron fires (for the next-run report). The host clock is IST (+05:30), "
                    "so the crontab's local minute 5 is UTC minute 35")
    a = ap.parse_args()
    dsn, s = resolve_dsn(), schema_name()
    if a.status:
        print(json.dumps(snapshot(dsn, s, a), indent=1, default=str))
        return 0
    if a.clear_halt:
        halt = wm_get(dsn, s, HALT_KEY)
        with db.connect(dsn) as conn:
            ok, reasons = recovery.can_clear_halt(conn, s, halt, regression_runs=a.regression_runs)
        if not ok:
            print("REFUSED: the halt cannot be cleared until the recovery gates hold:\n  - " + "\n  - ".join(reasons))
            return 3
        wm_del(dsn, s, HALT_KEY)
        wm_set(dsn, s, FAIL_KEY, 0)
        print("halt cleared; a pending run (if any) is finished first on the next cycle")
        return 0
    lock = psycopg.connect(dsn, autocommit=True)
    with lock.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(%s, %s)", advisory_lock(2, s))
        if not cur.fetchone()[0]:
            print("another cycle is already running (advisory lock held); exiting")
            return 0
    r = cycle(a, dsn, s)
    write_status(dsn, s, a)
    print(f"CYCLE_RESULT={r}")                                  # machine-readable outcome for batch drivers (cron ignores stdout)
    return {"ok": 0, "idle": 0, "deferred": 0, "failed": 1, "halted": 2}.get(r, 1)


if __name__ == "__main__":
    sys.exit(main())
