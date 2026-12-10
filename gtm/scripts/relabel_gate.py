#!/usr/bin/env python3
"""Activate a registered scope gate (config/gates.py) and relabel the events under it.

  .venv/bin/python scripts/relabel_gate.py --gate g1-conf80 --dry-run      report only: what the gate would keep (no write)
  .venv/bin/python scripts/relabel_gate.py --gate g1-conf80                activate + relabel every event + verify   (staging schema)
  .venv/bin/python scripts/relabel_gate.py --gate g1-conf80 --production --build-metrics     the same on `tmc`, then rebuild tmc.m_*
  .venv/bin/python scripts/relabel_gate.py --gate g0-uncalibrated --production --build-metrics   ROLLBACK (reactivate g0, relabel, rebuild)

Why a relabel: tmc.article_label is immutable and v_article_scoped derives in_scope from the ACTIVE gate, so a new gate changes which
articles are in scope at once. tmc.event_label is keyed (event, model, gate_version) and the metrics read the active gate's rows, so the
new gate's rows must exist before the metrics are rebuilt. Rows of the previous gate are kept (rollback = this script with the old gate).
An event whose linked articles are all below the gate gets NO row (no label, excluded from the metrics) - that is the point of the gate.

Safety: `tmc` needs --production and TMC_ALLOW_PRODUCTION_GATE=1. The cycle's advisory lock (7411, 2) is held for the whole run, so no
cycle starts in between (a running cycle makes this refuse). Relabel chunks commit separately and are idempotent: a failed run can be
re-run. Nothing is written to article_label.
"""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from psycopg.rows import dict_row  # noqa: E402

from config import gates  # noqa: E402
from config.settings import MODEL_VERSION, REPORTS_DIR, ROOT, advisory_lock, get_logger, now_utc_iso, resolve_dsn, schema_name  # noqa: E402
from tmc import db  # noqa: E402
from tmc.events import aggregate  # noqa: E402

log = get_logger("relabel_gate")
CYCLE_LOCK = (7411, 2)


def refuse_production(s, a):
    if s == "tmc" and not (a.production and os.environ.get("TMC_ALLOW_PRODUCTION_GATE") == "1"):
        raise SystemExit("refusing to touch the production schema 'tmc': needs --production AND TMC_ALLOW_PRODUCTION_GATE=1")


def coverage(dsn, s, gate):
    """what the gate keeps among the eligible labels (a read; the view uses the ACTIVE gate, so this evaluates GATE directly)"""
    q = f"""SELECT left(domain_id, 3) AS domain_id, count(*) AS eligible,
                   count(*) FILTER (WHERE domain_id <> ALL (%(ex)s) AND category_confidence >= %(c)s AND category_margin >= %(m)s) AS kept
              FROM {s}.v_article_label_current WHERE model_version = %(mv)s GROUP BY ROLLUP(left(domain_id, 3)) ORDER BY 1 NULLS LAST"""
    return db.fetch(dsn, q, dict(ex=gate["excluded_domains"], c=gate["min_confidence"], m=gate["min_margin"], mv=MODEL_VERSION))


def activate(conn, s, gate):
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT gate_version, min_confidence, min_margin, excluded_domains, is_active FROM {s}.gate_config")
        rows = {r["gate_version"]: r for r in cur.fetchall()}
        if gate["gate_version"] in rows:
            if not gates.is_known(rows[gate["gate_version"]]):
                raise SystemExit(f"gate row {gate['gate_version']} exists with different parameters than config/gates.py: {rows[gate['gate_version']]}")
        else:
            cur.execute(f"""INSERT INTO {s}.gate_config (gate_version, min_confidence, min_margin, excluded_domains, is_active, note)
                            VALUES (%s, %s, %s, %s, FALSE, %s)""",
                        (gate["gate_version"], gate["min_confidence"], gate["min_margin"], gate["excluded_domains"],
                         f"owner's instruction {now_utc_iso()}: only high-confidence D01-D09 predictions are displayed; D00 unchanged; "
                         f"threshold not calibrated against validated labels"))
        was = [v for v, r in rows.items() if r["is_active"]]
        if was != [gate["gate_version"]]:
            cur.execute(f"UPDATE {s}.gate_config SET is_active = FALSE WHERE is_active")
            cur.execute(f"UPDATE {s}.gate_config SET is_active = TRUE WHERE gate_version = %s", (gate["gate_version"],))
    return was


def relabel(dsn, s, chunk):
    runs = [r["run_id"] for r in db.fetch(dsn, f"SELECT DISTINCT run_id FROM {s}.v_article_label_all WHERE model_version = %s ORDER BY 1", (MODEL_VERSION,))]
    parts = [runs[i:i + chunk] for i in range(0, len(runs), chunk)]
    tot, t0 = 0, time.time()
    for i, part in enumerate(parts, 1):
        t = time.time()
        with db.connect(dsn) as conn:
            conn.execute("SET statement_timeout = 0")
            n = aggregate.upsert(conn, s, part)
            conn.commit()
        tot += n
        log.info("relabel chunk %d/%d (runs %d..%d): %s event rows upserted in %d s (total %d s)", i, len(parts), part[0], part[-1], f"{n:,}", time.time() - t, time.time() - t0)
    return dict(runs=len(runs), chunks=len(parts), event_rows_upserted=tot, seconds=round(time.time() - t0))


def verify(dsn, s, gate):
    with db.connect(dsn) as conn:
        conn.execute("SET statement_timeout = 0")
        unsupported = aggregate.unsupported_event_labels(conn, s)
        par = aggregate.parity_sample(conn, s, [r["run_id"] for r in db.fetch(dsn, f"SELECT run_id FROM {s}.run_log WHERE stage = 'classify' ORDER BY run_id DESC LIMIT 200")], n=300)
        conn.rollback()
    ev = db.fetch(dsn, f"""SELECT gate_version, count(*) AS events, min(first_labelled_at) AS first, count(DISTINCT left(category_id, 3)) AS domains
                             FROM {s}.event_label WHERE model_version = %s GROUP BY 1 ORDER BY 1""", (MODEL_VERSION,))
    low = db.fetch_one(dsn, f"""SELECT count(*) AS n FROM {s}.v_article_scoped WHERE in_scope AND model_version = %s
                                  AND category_confidence < %s""", (MODEL_VERSION, gate["min_confidence"]))["n"]
    return dict(unsupported_event_labels=unsupported, parity=par, event_label_by_gate=ev, in_scope_below_threshold=low)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--gate", required=True, choices=sorted(gates.KNOWN_GATES))
    ap.add_argument("--dry-run", action="store_true", help="report coverage only; write nothing")
    ap.add_argument("--production", action="store_true")
    ap.add_argument("--chunk-runs", type=int, default=150, help="classify runs relabelled per transaction")
    ap.add_argument("--build-metrics", action="store_true", help="rebuild the metrics (scripts/build_metrics.py) after the relabel")
    ap.add_argument("--metrics-days", type=int, default=43)
    a = ap.parse_args()
    dsn, s = resolve_dsn(), schema_name()
    refuse_production(s, a)
    gate = gates.KNOWN_GATES[a.gate]
    rep = dict(schema=s, gate=gate, started_utc=now_utc_iso(), dry_run=a.dry_run)
    t0 = time.time()
    if a.dry_run:
        rep["coverage_by_domain"] = coverage(dsn, s, gate)
        print(json.dumps(rep, indent=1, default=str))
        return 0
    lock = db.connect(dsn, autocommit=True)
    lk = lock.__enter__()
    try:
        if not lk.execute("SELECT pg_try_advisory_lock(%s, %s) AS ok", advisory_lock(2, s)).fetchone()["ok"]:
            raise SystemExit("a pipeline cycle is running (advisory lock 7411,2 is held); retry when it finishes")
        rep["coverage_by_domain"] = coverage(dsn, s, gate)
        with db.connect(dsn) as conn:
            rep["previous_active"] = activate(conn, s, gate)
            conn.commit()
        log.info("gate %s is active (was %s)", gate["gate_version"], rep["previous_active"])
        rep["relabel"] = relabel(dsn, s, a.chunk_runs)
        rep["verify"] = verify(dsn, s, gate)
        ok = rep["verify"]["unsupported_event_labels"] == 0 and rep["verify"]["parity"]["mismatches"] == 0 and rep["verify"]["in_scope_below_threshold"] == 0
        rep["verified"] = ok
        if not ok:
            raise SystemExit(f"verification failed: {json.dumps(rep['verify'], default=str)[:600]}")
        if a.build_metrics:
            build_id = f"gate-{gate['gate_version']}-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}"
            t = time.time()
            r = subprocess.run([sys.executable, "scripts/build_metrics.py", "--days", str(a.metrics_days), "--build-id", build_id],
                               cwd=ROOT, capture_output=True, text=True)
            if r.returncode != 0 and ("DiskFull" in r.stdout + r.stderr or "No space left on device" in r.stdout + r.stderr):
                env = dict(os.environ, PGOPTIONS=(os.environ.get("PGOPTIONS", "") + " -c max_parallel_workers_per_gather=0").strip())
                build_id += "-noparallel"
                r = subprocess.run([sys.executable, "scripts/build_metrics.py", "--days", str(a.metrics_days), "--build-id", build_id],
                                   cwd=ROOT, capture_output=True, text=True, env=env)
            rep["metrics"] = dict(build_id=build_id, returncode=r.returncode, seconds=round(time.time() - t), tail=(r.stdout + r.stderr)[-600:])
            if r.returncode != 0:
                raise SystemExit(f"metrics build failed (the gate and event labels ARE switched; rerun with --build-metrics): {rep['metrics']['tail']}")
        rep["seconds"] = round(time.time() - t0)
        return 0
    finally:
        rep["finished_utc"] = now_utc_iso()
        (REPORTS_DIR / f"relabel_gate_{gate['gate_version']}_{s}.json").write_text(json.dumps(rep, indent=1, default=str))
        try:
            lk.execute("SELECT pg_advisory_unlock(%s, %s)", advisory_lock(2, s))
        finally:
            lock.__exit__(None, None, None)
        print(json.dumps(rep, indent=1, default=str))


if __name__ == "__main__":
    sys.exit(main())
