#!/usr/bin/env python3
"""Stage 4: dedupe + metrics over the taxonomy-labelled GDELT events (PIPELINE.md stages 5-7).

  .venv/bin/python scripts/build_metrics.py [--days 7] [--grain country --grain adm1 --grain loc]
                                            [--current-window-hours 24] [--no-swap]

  1. tmc.m_mention_src   labelled events x all their GDELT mentions (+ GKG casualty counts), raw.* read-only
  2. hybrid stages        story_base -> story dedup (key: grain, primary_doc, CATEGORY) -> event severity/decay ->
                          geo_hour -> geo_metrics (Set 2 core + Set 1 current window) -> situation; vendored from
                          Gdelt-Hybrid-Metrics (tmc/metrics/hybrid), all into tmc.m_*__build
  3. taxonomy tables      tmc.m_event_base, tmc.m_geo_taxonomy_metrics (__build)
  4. validation           the hybrid post-build checks on the build tables (reports/metrics_build_<id>.md)
  5. swap                 if no check FAILs (and not --no-swap): all build tables replace the live tmc.m_* tables in
                          ONE transaction; tmc.m_build_log + tmc.run_log (stage 'metrics') record the build.
Writes only tmc.*. The window is the last --days days of GDELT dateadded, ending at the newest labelled event.
"""

import argparse
import hashlib
import json
import sys
import time
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import psycopg  # noqa: E402
from psycopg.types.json import Jsonb  # noqa: E402

from config.settings import MODEL_VERSION, REPORTS_DIR, ROOT, advisory_lock, get_logger, resolve_dsn, schema_name  # noqa: E402
from tmc import db  # noqa: E402
from tmc.metrics import mention_src, swap, taxonomy  # noqa: E402
from tmc.metrics.hybrid import checks, decay, geo_hour, geo_metrics, situation, source, story_base, story_key  # noqa: E402
from tmc.metrics.hybrid import hschema  # noqa: E402
from tmc.metrics.hybrid.hconn import connect as hconnect, execute as hexecute  # noqa: E402
from tmc.metrics.hybrid.hsettings import qualified  # noqa: E402
from tmc.metrics.hybrid.metric_weights import CORE_METHODOLOGY, CURRENT_METHODOLOGY, GRAIN_NAMES, HYBRID_SPEC_VERSION  # noqa: E402

log = get_logger("build_metrics")
CODE_FILES = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "tmc" / "metrics").rglob("*.py")) + ["scripts/build_metrics.py"]


def report_md(rep):
    L = [f"# Metrics build {rep['run_id']} — {'SWAPPED IN (live)' if rep['swapped'] else 'NOT swapped (build tables only)'}", "",
         f"Window (GDELT dateadded, UTC): {rep['window']['start']} -> {rep['window']['horizon']} ({rep['days']} days); current window {rep['current_window_hours']} h; "
         f"grains {', '.join(rep['grains'])}. Model {MODEL_VERSION}, gate {rep['gate']}. Runtime {rep['seconds']} s.", "",
         "| Step | Result |", "|---|---|",
         f"| m_mention_src | {rep['mention_src']['rows']:,} rows, {rep['mention_src']['events']:,} events, {rep['mention_src']['mention_rows']:,} mention rows, "
         f"{rep['mention_src']['events_with_gkg_counts']:,} events with GKG counts |"]
    for k, v in rep["counts"].items():
        L.append(f"| {k} | {json.dumps(v) if not isinstance(v, int) else f'{v:,}'} |")
    L += ["", f"## Validation: {'PASS' if rep['checks_ok'] else 'FAIL'}", "", "| check | status | detail |", "|---|---|---|"]
    L += [f"| {r['check']} | {r['status']} | {str(r['detail']).replace('|', '/')[:220]} |" for r in rep["checks"]]
    L += ["", "Live tables: " + (", ".join(f"`tmc.{t}`" for t in rep["swapped_tables"]) if rep["swapped"] else "unchanged"), ""]
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--grain", action="append", choices=GRAIN_NAMES, default=None)
    ap.add_argument("--current-window-hours", type=int, default=24)
    ap.add_argument("--no-swap", action="store_true", help="build and validate only; live tables stay as they are")
    ap.add_argument("--build-id", default=None, help="id recorded in tmc.publication_version (the cycle passes one so COMPLETE can find the build)")
    ap.add_argument("--no-publication-protocol", action="store_true", help="schema v5 not applied yet: swap without the versioned publication protocol")
    a = ap.parse_args()
    grains = tuple(a.grain or GRAIN_NAMES)
    dsn, s = resolve_dsn(), schema_name()
    # One metrics build at a time: m_mention_src and every *__build table are shared, so two concurrent builds would
    # DROP/CREATE each other's tables. A session-level advisory lock on a dedicated connection serialises them.
    lock_conn = psycopg.connect(dsn, autocommit=True)
    with lock_conn.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(%s, %s)", advisory_lock(1, s))
        if not cur.fetchone()[0]:
            raise SystemExit("another metrics build is running (advisory lock 7411/1 for the production schema is held); not starting a second one")
    t0 = time.time()
    build_id = a.build_id or f"manual-{int(t0)}"
    use_pub = not a.no_publication_protocol and bool(db.fetch_one(dsn, "SELECT to_regclass(%s) AS r", (f"{s}.publication_version",))["r"])
    begin = None
    if use_pub:                                                    # freshen every source and record the build's starting point (S0, D0)
        from tmc import publication
        with psycopg.connect(dsn) as pconn:
            begin = publication.begin_build(pconn, s, build_id, ["scraped_articles_trusted", "scraped_articles"])
    gate = db.fetch_one(dsn, f"SELECT gate_version FROM {s}.gate_config WHERE is_active")["gate_version"]
    digest = {f: hashlib.sha256((ROOT / f).read_bytes()).hexdigest() for f in CODE_FILES}
    config = dict(days=a.days, grains=grains, current_window_hours=a.current_window_hours, model_version=MODEL_VERSION, gate_version=gate,
                  spec=HYBRID_SPEC_VERSION, core=CORE_METHODOLOGY, current=CURRENT_METHODOLOGY, story_key="(grain key, primary_doc, category_id)",
                  swap=not a.no_swap, code_sha256=digest)
    with db.connect(dsn) as c:
        with c.cursor() as cur:
            cur.execute(f"INSERT INTO {s}.run_log (stage, note, config) VALUES ('metrics', %s, %s) RETURNING run_id",
                        (f"metrics build, last {a.days} days", Jsonb(config)))
            run_id = cur.fetchone()["run_id"]
        c.commit()
    try:
        # 1. mention source
        with db.read_only(dsn) as ro, db.connect(dsn) as rw:
            for c_ in (ro, rw):
                with c_.cursor() as cur:
                    cur.execute("SET idle_in_transaction_session_timeout = 0")
            with ro.cursor() as cur:
                cur.execute("SET TIME ZONE 'UTC'")
            horizon_s, start_s, n_lab = mention_src.window(ro, s, a.days)
            ms = mention_src.build(ro, rw, s, horizon_s, start_s)
            rw.commit()
        ms["labelled_events_with_raw_row"] = n_lab
        # 2. hybrid stages (window re-resolved from m_mention_src, same horizon)
        source.check_sources(dsn)
        horizon, window_start, _ = source.resolve_window(dsn, a.days)
        cur_start = horizon - timedelta(hours=a.current_window_hours)
        counts = {}
        with hconnect(dsn) as conn:
            hexecute(conn, hschema.CREATE_SCHEMA)
            hexecute(conn, hschema.BUILD_LOG_DDL)
            conn.commit()
            counts["story_base"] = story_base.build(conn, horizon, window_start)
            counts["dedup"] = story_key.build(conn)
            counts["event_metrics"] = decay.build(conn)["n_rows"]
            counts["geo_hour"] = geo_hour.build(conn, grains)
            counts["geo_metrics"] = geo_metrics.build(conn, grains, horizon, cur_start, a.current_window_hours)
            counts["situation"] = situation.build(conn, grains, horizon)
            # 3. taxonomy tables
            counts["taxonomy"] = taxonomy.build(conn, grains)
            conn.commit()
        # 4. validation on the build tables
        results, ok = checks.run_all(dsn)
        # 5. swap
        swapped = []
        pub_result = None
        if ok and not a.no_swap and use_pub:                       # recheck + swap + version record in ONE REPEATABLE READ transaction
            from tmc import publication
            with psycopg.connect(dsn) as pconn:
                pub_result = publication.publish(pconn, s, build_id, begin, swap_fn=lambda c: swap.swap_in(c, s), dsn=dsn)
            swapped = swap.swap_names()
        with hconnect(dsn) as conn:
            if ok and not a.no_swap and not use_pub:
                swapped = swap.swap_in(conn, s)
            hexecute(conn, f"""INSERT INTO {qualified('build_log')} (spec_version, core_methodology, current_methodology, horizon, window_start,
                                   days, current_window_hours, stages, grains, counts, runtime_s)
                               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                     (HYBRID_SPEC_VERSION, CORE_METHODOLOGY, CURRENT_METHODOLOGY, horizon, window_start, a.days, a.current_window_hours,
                      "mention_src,base,dedup,events,hour,metrics,situation,taxonomy" + (",swap" if swapped else ""), ",".join(grains),
                      json.dumps({k: v for k, v in counts.items() if isinstance(v, int)}), time.time() - t0))
            conn.commit()
        rep = dict(run_id=run_id, days=a.days, grains=grains, current_window_hours=a.current_window_hours, gate=gate,
                   window=dict(start=str(window_start), horizon=str(horizon)), mention_src=ms, counts=counts,
                   checks=results, checks_ok=ok, swapped=bool(swapped), swapped_tables=swapped, seconds=round(time.time() - t0),
                   build_id=build_id, publication=pub_result and dict(version_id=pub_result["version_id"], snapshot_xmax=pub_result["snapshot_xmax"],
                                                                      changed_during_build=len(pub_result["changed_during_build"]),
                                                                      post_publish_changes=len(pub_result["post_publish_changes"]), budget=pub_result["budget"]))
        status = "ok" if ok else "failed"
    except Exception as exc:
        with db.connect(dsn) as c:
            with c.cursor() as cur:
                cur.execute(f"UPDATE {s}.run_log SET status = 'failed', finished_at = now(), counts = %s WHERE run_id = %s",
                            (Jsonb(dict(error=repr(exc)[:500])), run_id))
            c.commit()
        raise
    with db.connect(dsn) as c:
        with c.cursor() as cur:
            cur.execute(f"UPDATE {s}.run_log SET status = %s, finished_at = now(), counts = %s WHERE run_id = %s",
                        (status, Jsonb(json.loads(json.dumps(dict(mention_src=ms, counts=counts, checks_ok=ok, swapped=swapped), default=str))), run_id))
        c.commit()
    (REPORTS_DIR / f"metrics_build_{run_id}.json").write_text(json.dumps(rep, indent=1, default=str))
    (REPORTS_DIR / f"metrics_build_{run_id}.md").write_text(report_md(rep))
    print(report_md(rep))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
