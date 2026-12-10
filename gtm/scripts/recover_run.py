#!/usr/bin/env python3
"""Drive a halted classify run through every recovery gate, one step at a time, recording evidence for each. Stops at the FIRST failed gate
and reports it; it never weakens a gate and never continues past a failure.

  TMC_SCHEMA=tmc_stage TMC_SOURCE_TABLES='{...}' .venv/bin/python scripts/recover_run.py --run-id 1499 --regression 1474 1484 [--steps ...]

Steps (each prints a JSON record with result, evidence class, dataset size, wall time):
  freshness   full freshness baseline of both source tables (observations + window digests)
  parity      OpenSearch-vs-Postgres light parity of the labelled trusted articles (gate: conflict rate)
  qa          QA of the run under the current rule -> QA_VALIDATED (reproducibility); content-changed rows are listed, not hidden
  resolve     observe, reclassify changed articles with a FRESH encode, require zero unresolved -> CONTENT_VERSIONS_RESOLVED
  refresh     recompute/delete event labels of articles whose eligibility changed -> EVENTS_REFRESHED
  map         scripts/map_events.py for the run -> MAPPING_VALIDATED
  regression  QA of the regression runs under the current rule (recorded; their stale rows are covered by resolve)
  metrics     scripts/build_metrics.py with the publication protocol -> METRICS_BUILT -> COMPLETE (final watermark moves only here)
The production schema `tmc` is refused unless --production and TMC_ALLOW_PRODUCTION_MIGRATION=1.
"""

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config.settings import REPORTS_DIR, ROOT, now_utc_iso, get_logger, opensearch_settings, resolve_dsn, schema_name  # noqa: E402
from tmc import db, recovery, resolve  # noqa: E402
from tmc.events import aggregate  # noqa: E402
from tmc.ingest import freshness, plane_parity  # noqa: E402
from tmc.os_client import make_client  # noqa: E402

log = get_logger("recover_run")
PY = str(ROOT / ".venv" / "bin" / "python")
ALL = ("freshness", "parity", "qa", "resolve", "refresh", "map", "regression", "metrics")
EVIDENCE = "S (staging)"


def sh(args, timeout=None):
    t = time.time()
    p = subprocess.run([PY, "-u"] + args, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
    return p.returncode, round(time.time() - t, 1), (p.stdout + p.stderr)[-1500:]


def gpu_wait(fn, max_wait_s=5400, every_s=45):
    """the shared GPU runs hot (another service holds it): the guard's pre-flight refusal is SAFE and nothing has been written yet, so wait
    and retry. The guard's limits are not touched; if the wait runs out the step fails and says so."""
    t0 = time.time()
    while True:
        try:
            return fn()
        except RuntimeError as exc:
            if "GPU pre-flight refused" not in str(exc) or time.time() - t0 > max_wait_s:
                raise
            log.warning("%s; waiting %ds (%.0f s of %d s used)", exc, every_s, time.time() - t0, max_wait_s)
            time.sleep(every_s)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run-id", type=int, required=True)
    ap.add_argument("--regression", type=int, nargs="*", default=[1474, 1484])
    ap.add_argument("--steps", nargs="*", default=list(ALL))
    ap.add_argument("--metrics-days", type=int, default=7)
    ap.add_argument("--upper", default=None, help="the run's upper bound (ISO) recorded at MAPPING_VALIDATED; default: the upper bound in the run's own cycle_pending record (never the clock)")
    ap.add_argument("--production", action="store_true")
    a = ap.parse_args()
    dsn, s = resolve_dsn(), schema_name()
    if s == "tmc" and not (a.production and os.environ.get("TMC_ALLOW_PRODUCTION_MIGRATION") == "1"):
        raise SystemExit("refusing to run recovery steps against the production schema 'tmc' without --production and TMC_ALLOW_PRODUCTION_MIGRATION=1")
    cfg = opensearch_settings()
    client = make_client(cfg)
    with db.connect(dsn) as _c:
        upper = a.upper or recovery.pending_upper(_c, s, a.run_id)
    if not upper:
        raise SystemExit(f"no upper bound for run {a.run_id}: there is no cycle_pending record for it and --upper was not given. "
                         f"The final watermark is never taken from the clock.")
    record = dict(run_id=a.run_id, schema=s, started_utc=now_utc_iso(), steps={})
    out = REPORTS_DIR / f"recovery_{s}_run{a.run_id}.json"

    def save():
        out.write_text(json.dumps(record, indent=2, default=str))

    def step(name, fn):
        if name not in a.steps:
            return True
        t0 = time.time()
        try:
            res = fn()
            ok = bool(res.pop("_ok", True)) if isinstance(res, dict) else True
        except recovery.GateFailed as exc:
            res, ok = dict(gate=exc.state, result=exc.result), False
        except Exception as exc:  # noqa: BLE001
            log.exception("step %s crashed", name)
            res, ok = dict(error=repr(exc)[:400]), False
        record["steps"][name] = dict(passed=ok, evidence_class=EVIDENCE if s != "tmc" else "P", seconds=round(time.time() - t0, 1), **{"result": res})
        save()
        print(f"[{name}] {'PASS' if ok else 'FAIL'} in {record['steps'][name]['seconds']} s")
        if not ok:
            print(json.dumps(res, indent=2, default=str)[:1500])
        return ok

    def f_freshness():
        with db.connect(dsn) as conn:
            return {t: freshness.reconcile(conn, s, t, full=True, source="recover_run") for t in freshness.DEFAULT_SPECS}

    def f_parity():
        with db.connect(dsn) as conn:
            rep = plane_parity.run_parity(conn, s, "scraped_articles_trusted", client, cfg["index"])
        g = plane_parity.gate(rep)
        return dict(rep, gate=g, _ok=g["passed"])

    def f_qa():
        rc, secs, o = sh(["analysis/stage2_qa.py", "--run-id", str(a.run_id)])
        rpt = json.loads((REPORTS_DIR / f"stage2_qa_run{a.run_id}.json").read_text())
        with db.connect(dsn) as conn:
            recovery.start(conn, s, a.run_id, "recovery under the current QA rule")
            if rpt["passed"]:
                recovery.advance(conn, s, a.run_id, "QA_VALIDATED", "qa", lambda c: recovery.check_qa_validated(rpt))
        chk = {c["check"]: c for c in rpt["checks"]}
        return dict(reproducibility="PASS" if rpt["passed"] else "FAIL", current_data_validity=rpt["current_data_validity"]["status"],
                    breakdown={k: chk["reproducible"].get(k) for k in ("rows", "exact_rows_rescored", "restamped", "fresh_encode_rows", "content_changed",
                                                                         "content_changed_share", "restamped_label_changes", "restamped_max_confidence_delta",
                                                                         "exact_mismatches", "missing_from_index")},
                    failed_checks=[c["check"] for c in rpt["checks"] if not c["passed"]], _ok=rpt["passed"])

    def f_resolve():
        with db.connect(dsn) as conn:
            for t in freshness.DEFAULT_SPECS:
                freshness.reconcile(conn, s, t, source="recover_run")
            rechecks = {t: plane_parity.recheck_conflicts(conn, s, t, client, cfg["index"]) for t in freshness.DEFAULT_SPECS}
            todo = resolve.unresolved_keys(conn, s)
            conn.rollback()
            info = dict(reclassifiable=len(todo["reclassifiable"]), blocked={k: len(v) for k, v in todo["blocked"].items()}, plane_rechecks=rechecks)
            # phase 1 (long, NO transaction open): fresh encode + classify. phase 2 (short): insert inside the gate's transaction.
            prepared = gpu_wait(lambda: resolve.prepare_reclassification(conn, s, todo["reclassifiable"], client, cfg["index"])) if todo["reclassifiable"] else \
                dict(requested=0, prepared=[], skipped={}, spec=None, encode_seconds=0.0)
            info.update(encode_seconds=prepared["encode_seconds"], device=prepared.get("device"), prepared=len(prepared["prepared"]),
                        skipped={k: len(v) for k, v in prepared["skipped"].items()})

            def stage(c):
                if prepared["prepared"]:
                    r = resolve.insert_prepared(c, s, prepared)
                    info.update(inserted=r["inserted"], reclassify_run_id=r["run_id"])

            try:
                r = recovery.advance(conn, s, a.run_id, "CONTENT_VERSIONS_RESOLVED", "resolve",
                                     lambda c: recovery.check_content_resolved(c, s, None, skipped=prepared["skipped"]), stage_fn=stage)
            except recovery.GateFailed as exc:                           # keep the step's own numbers (skip reasons, encode time) in the record
                return dict(info, state=exc.state, gate=exc.result, _ok=False)
        return dict(info, state=r.get("state"), gate=r.get("result"))

    def f_refresh():
        with db.connect(dsn) as conn:
            info = {}
            info["global_unsupported_before"] = aggregate.unsupported_event_labels(conn, s)
            conn.rollback()
            held = {}

            def stage(c):
                keys, wms = resolve.keys_to_refresh(c, s)
                held["keys"] = keys
                info.update(keys=len(keys), **(aggregate.refresh_for_articles(c, s, keys) if keys else {}))
                resolve.save_refresh_wms(c, s, wms)

            r = recovery.advance(conn, s, a.run_id, "EVENTS_REFRESHED", "refresh",
                                 lambda c: recovery.check_events_refreshed(c, s, [a.run_id], keys=held.get("keys", [])), stage_fn=stage)
            info["global_unsupported_after"] = aggregate.unsupported_event_labels(conn, s)
            conn.rollback()
            return dict(info, state=r.get("state"), gate=r.get("result"))

    def f_map():
        rc, secs, o = sh(["scripts/map_events.py", "--run-id", str(a.run_id)])
        if rc != 0:
            return dict(exit=rc, tail=o[-600:], _ok=False)
        with db.connect(dsn) as conn:
            r = recovery.advance(conn, s, a.run_id, "MAPPING_VALIDATED", "map", lambda c: dict(recovery.check_mapping_validated(c, s, [a.run_id]), upper=upper))
        return dict(map_seconds=secs, state=r.get("state"), gate=r.get("result"))

    def f_regression():
        res = {}
        for rr in a.regression:
            rc, secs, o = sh(["analysis/stage2_qa.py", "--run-id", str(rr)])
            rpt = json.loads((REPORTS_DIR / f"stage2_qa_run{rr}.json").read_text())
            with db.connect(dsn) as conn:
                v = rpt["current_data_validity"]
                payload = dict(passed=bool(rpt["passed"]), validity_unresolved=v["unresolved"], validity_status=v["status"],
                               content_changed_detected=v["content_changed_detected"], qa_seconds=secs)
                recovery.record_regression_qa(conn, s, rr, payload)
            res[rr] = payload
        return dict(runs=res, _ok=all(v["passed"] for v in res.values()))

    def f_metrics():
        build_id = f"recover-{a.run_id}-{int(time.time())}"
        rc, secs, o = sh(["scripts/build_metrics.py", "--days", str(a.metrics_days), "--build-id", build_id], timeout=7200)
        if rc != 0:
            return dict(exit=rc, tail=o[-800:], _ok=False)
        with db.connect(dsn) as conn:
            recovery.advance(conn, s, a.run_id, "METRICS_BUILT", "metrics", lambda c: recovery.check_metrics_built(c, s, build_id))
            r = recovery.complete(conn, s, a.run_id, upper)
        return dict(build_id=build_id, seconds=secs, final_watermark=r.get("final_watermark"))

    for name, fn in (("freshness", f_freshness), ("parity", f_parity), ("qa", f_qa), ("resolve", f_resolve), ("refresh", f_refresh),
                     ("map", f_map), ("regression", f_regression), ("metrics", f_metrics)):
        if not step(name, fn):
            record["stopped_at"] = name
            save()
            print(f"STOPPED at {name}: no later step was run")
            return 1
    with db.connect(dsn) as conn:
        record["recovery_state"] = recovery.current_state(conn, s, a.run_id)
        record["final_watermark"] = recovery.final_watermark(conn, s)
    save()
    print(json.dumps(dict(state=record["recovery_state"], final_watermark=record["final_watermark"]), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
