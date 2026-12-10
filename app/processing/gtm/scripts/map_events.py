#!/usr/bin/env python3
"""Stage 3: map classified articles to GDELT and label events.

  .venv/bin/python scripts/map_events.py --run-id 3 [--run-id 1 ...] [--no-os-fallback] [--dry-run]

For each classify run: article -> events (tmc.article_event_map, mention links + OpenSearch gdelt.globaleventid
fallback) and article -> GKG documents (tmc.article_gkg_map); then tmc.event_label is recomputed for every event
those articles touch. Reads raw.* read-only; writes only tmc.*; everything (plus a run_log row, stage 'map') is
committed in ONE transaction, or nothing on failure / --dry-run. Re-running is idempotent.
Afterwards: a parity check of the SQL vote against the Python reference on a sample of events, and a report in
reports/map_<runs>.json / .md.
"""

import argparse
import hashlib
import json
import random
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from psycopg.types.json import Jsonb  # noqa: E402

from config.settings import MODEL_VERSION, REPORTS_DIR, ROOT, get_logger, opensearch_settings, resolve_dsn, schema_name  # noqa: E402
from tmc import db  # noqa: E402
from tmc.events import aggregate  # noqa: E402
from tmc.mapping import link  # noqa: E402
from tmc.os_client import make_client  # noqa: E402

log = get_logger("map_events")
CODE_FILES = ("tmc/mapping/link.py", "tmc/events/aggregate.py", "scripts/map_events.py", "tmc/sql/schema.sql")


def parity(dsn, s, run_ids, n=300, seed=0):
    """SQL event_label vs the Python vote on a random sample of labelled events"""
    ev = [r["globaleventid"] for r in db.fetch(dsn, f"""
        SELECT DISTINCT m.globaleventid FROM {s}.article_event_map m JOIN {s}.v_article_label_all l USING (source_table, article_id)
         WHERE l.run_id = ANY(%(r)s) AND l.model_version = %(mv)s""", dict(r=list(run_ids), mv=MODEL_VERSION))]
    random.Random(seed).shuffle(ev)
    ev = ev[:n]
    arts = defaultdict(list)
    for r in db.fetch(dsn, f"""SELECT m.globaleventid, v.category_id, v.category_confidence, v.in_scope
                                FROM {s}.article_event_map m JOIN {s}.v_article_scoped v USING (source_table, article_id)
                               WHERE m.globaleventid = ANY(%(e)s) AND v.model_version = %(mv)s""", dict(e=ev, mv=MODEL_VERSION)):
        arts[r["globaleventid"]].append((r["category_id"], float(r["category_confidence"]), r["in_scope"]))
    stored = {r["globaleventid"]: r for r in db.fetch(dsn, f"""SELECT * FROM {s}.event_label e
        WHERE e.globaleventid = ANY(%(e)s) AND e.model_version = %(mv)s
          AND e.gate_version = (SELECT gate_version FROM {s}.gate_config WHERE is_active)""", dict(e=ev, mv=MODEL_VERSION))}
    bad = []
    for e in ev:
        ref, got = aggregate.vote(arts[e]), stored.get(e)
        if ref is None or got is None:
            if (ref is None) != (got is None):
                bad.append((e, "presence", ref is None, got is None))
            continue
        for k in ("category_id", "topic_id", "domain_id", "n_articles", "n_in_scope"):
            if ref[k] != got[k]:
                bad.append((e, k, ref[k], got[k]))
        for k in ("agreement_share", "label_entropy"):
            if abs(ref[k] - float(got[k])) > 1e-4:
                bad.append((e, k, ref[k], float(got[k])))
    return dict(events_checked=len(ev), mismatches=len(bad), examples=bad[:5])


def summary(dsn, s, run_ids):
    p = dict(r=list(run_ids), mv=MODEL_VERSION)
    q = lambda sql: db.fetch_one(dsn, sql.format(s=s), p)
    out = q("""SELECT count(*) AS articles, count(*) FILTER (WHERE v.in_scope) AS in_scope,
                      count(*) FILTER (WHERE EXISTS (SELECT 1 FROM {s}.article_event_map m WHERE m.source_table = v.source_table AND m.article_id = v.article_id)) AS with_event,
                      count(*) FILTER (WHERE v.in_scope AND EXISTS (SELECT 1 FROM {s}.article_event_map m WHERE m.source_table = v.source_table AND m.article_id = v.article_id)) AS in_scope_with_event,
                      count(*) FILTER (WHERE EXISTS (SELECT 1 FROM {s}.article_gkg_map g WHERE g.source_table = v.source_table AND g.article_id = v.article_id)) AS with_gkg
                 FROM {s}.v_article_scoped v WHERE v.run_id = ANY(%(r)s) AND v.model_version = %(mv)s""")
    ev = q("""WITH ev AS (SELECT DISTINCT m.globaleventid FROM {s}.article_event_map m JOIN {s}.v_article_label_all l USING (source_table, article_id)
                          WHERE l.run_id = ANY(%(r)s) AND l.model_version = %(mv)s)
              SELECT count(*) AS events_touched,
                     count(*) FILTER (WHERE EXISTS (SELECT 1 FROM {s}.event_label e WHERE e.globaleventid = ev.globaleventid AND e.model_version = %(mv)s
                                                     AND e.gate_version = (SELECT gate_version FROM {s}.gate_config WHERE is_active))) AS events_labelled,
                     count(*) FILTER (WHERE EXISTS (SELECT 1 FROM raw.gdelt_events r WHERE r.globaleventid = ev.globaleventid::text)) AS events_in_raw_events
                FROM ev""")
    lab = db.fetch(dsn, f"""SELECT e.domain_id, count(*) AS events, round(avg(e.agreement_share)::numeric, 3) AS mean_agreement,
                                   round(avg(e.n_in_scope)::numeric, 2) AS mean_in_scope_articles
                              FROM {s}.event_label e
                             WHERE e.model_version = %(mv)s AND e.gate_version = (SELECT gate_version FROM {s}.gate_config WHERE is_active)
                               AND e.globaleventid IN (SELECT m.globaleventid FROM {s}.article_event_map m JOIN {s}.v_article_label_all l USING (source_table, article_id)
                                                        WHERE l.run_id = ANY(%(r)s) AND l.model_version = %(mv)s)
                             GROUP BY 1 ORDER BY 1""", p)
    return dict(articles=out, events=ev, labelled_events_by_domain=[{k: (float(v) if hasattr(v, "is_finite") else v) for k, v in r.items()} for r in lab])


def report_md(rep):
    a, e = rep["coverage"]["articles"], rep["coverage"]["events"]
    pc = lambda x, n: f"{100 * x / n:.1f}%" if n else "n/a"
    L = [f"# Stage 3 mapping — classify runs {rep['run_ids']}: {'DRY RUN' if rep['dry_run'] else 'committed (map run ' + str(rep['map_run_id']) + ')'}", "",
         "| Articles | n | share |", "|---|---|---|",
         f"| classified | {a['articles']:,} | 100% |", f"| linked to >= 1 GDELT event | {a['with_event']:,} | {pc(a['with_event'], a['articles'])} |",
         f"| linked to a GKG document | {a['with_gkg']:,} | {pc(a['with_gkg'], a['articles'])} |",
         f"| in scope (non-D00) | {a['in_scope']:,} | {pc(a['in_scope'], a['articles'])} |",
         f"| in scope and linked to an event | {a['in_scope_with_event']:,} | {pc(a['in_scope_with_event'], a['in_scope'])} of in scope |", "",
         "| Events | n |", "|---|---|", f"| touched by these articles | {e['events_touched']:,} |",
         f"| labelled (>= 1 in-scope article) | {e['events_labelled']:,} |", f"| present in raw.gdelt_events | {e['events_in_raw_events']:,} |", "",
         "| Labelled events by domain | events | mean agreement | mean in-scope articles |", "|---|---|---|---|"]
    L += [f"| {r['domain_id']} | {r['events']:,} | {r['mean_agreement']} | {r['mean_in_scope_articles']} |" for r in rep["coverage"]["labelled_events_by_domain"]]
    L += ["", f"Rows inserted: article_event_map {rep['inserted']['article_event_map']:,}, article_gkg_map {rep['inserted']['article_gkg_map']:,}; "
              f"event_label rows upserted {rep['inserted']['event_label_upserted']:,}.",
          f"Parity (SQL vote vs Python reference): {rep['parity']['events_checked']} events, {rep['parity']['mismatches']} mismatches.", "",
          "Collect stats: `" + json.dumps(rep["collect"]) + "`", ""]
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run-id", type=int, action="append", required=True, help="classify run(s) to map")
    ap.add_argument("--no-os-fallback", action="store_true", help="skip the OpenSearch gdelt.globaleventid fallback")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    dsn, s = resolve_dsn(), schema_name()
    runs = sorted(set(a.run_id))
    if not db.fetch_one(dsn, "SELECT to_regclass(%s) AS r", (f"{s}.article_gkg_map",))["r"]:
        raise SystemExit(f"{s}.article_gkg_map missing: run scripts/apply_schema.py first (schema v3)")
    ok = {r["run_id"] for r in db.fetch(dsn, f"SELECT run_id FROM {s}.run_log WHERE stage = 'classify' AND status = 'ok' AND run_id = ANY(%s)", (runs,))}
    if set(runs) - ok:
        raise SystemExit(f"not ok classify runs: {sorted(set(runs) - ok)}")
    client = index = None
    if not a.no_os_fallback:
        cfg = opensearch_settings(); client = make_client(cfg); index = cfg["index"]
    t0 = time.time(); ev_rows, gkg_rows, stats = [], [], {}
    for r in runs:
        e, g, st = link.collect(dsn, s, r, client, index)
        ev_rows += e; gkg_rows += g; stats[r] = st
        log.info("run %s: %s", r, st)
    t_collect = time.time() - t0
    digest = {f: hashlib.sha256((ROOT / f).read_bytes()).hexdigest() for f in CODE_FILES}
    config = dict(classify_run_ids=runs, model_version=MODEL_VERSION, os_fallback=not a.no_os_fallback, code_sha256=digest, dry_run=a.dry_run)
    with db.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(f"INSERT INTO {s}.run_log (stage, note, config) VALUES ('map', %s, %s) RETURNING run_id",
                        (f"map classify runs {runs}", Jsonb(config)))
            map_run = cur.fetchone()["run_id"]
        ne, ng = link.store(conn, s, ev_rows, gkg_rows)
        nl = aggregate.upsert(conn, s, runs)
        counts = dict(collect=stats, inserted=dict(article_event_map=ne, article_gkg_map=ng, event_label_upserted=nl), collect_seconds=round(t_collect))
        with conn.cursor() as cur:
            cur.execute(f"UPDATE {s}.run_log SET status = 'ok', finished_at = now(), counts = %s WHERE run_id = %s", (Jsonb(counts), map_run))
        if a.dry_run:
            conn.rollback()
        else:
            conn.commit()
    rep = dict(run_ids=runs, dry_run=a.dry_run, map_run_id=None if a.dry_run else map_run, collect=stats, inserted=counts["inserted"],
               coverage=summary(dsn, s, runs), parity=parity(dsn, s, runs) if not a.dry_run else dict(events_checked=0, mismatches=0, examples=[]),
               seconds=round(time.time() - t0))
    tag = "_".join(map(str, runs)) + ("_dry_run" if a.dry_run else "")
    (REPORTS_DIR / f"map_{tag}.json").write_text(json.dumps(rep, indent=1, default=str))
    (REPORTS_DIR / f"map_{tag}.md").write_text(report_md(rep))
    log.info("%s map run %s: inserted %s; parity %s", "DRY RUN" if a.dry_run else "committed", rep["map_run_id"], counts["inserted"], rep["parity"])
    print(json.dumps(dict(inserted=counts["inserted"], coverage=rep["coverage"]["articles"], events=rep["coverage"]["events"], parity=rep["parity"]), indent=1, default=str))
    if rep["parity"]["mismatches"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
