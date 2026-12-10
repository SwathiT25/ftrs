#!/usr/bin/env python3
"""READ-ONLY audit of label validity against the source: exact counts, version-signal quality, drift screen, title-edit rate,
source coverage, plane parity, and the metrics that drive the policy-A re-approval triggers (tmc/eligibility.py).

  .venv/bin/python analysis/stale_label_audit.py --section counts            exact stale / flagged / sensitivity (server-side SQL)
  .venv/bin/python analysis/stale_label_audit.py --section coverage          labels without a source row; source-table mutation counters
  .venv/bin/python analysis/stale_label_audit.py --section drift --n-flagged 5000 --n-unflagged 1000    CPU re-score of stored vectors
  .venv/bin/python analysis/stale_label_audit.py --section title             old-vs-new copy pairs: title-only edit rate
  .venv/bin/python analysis/stale_label_audit.py --section parity            full light-field parity (body hash + title) of OpenSearch vs Postgres
  .venv/bin/python analysis/stale_label_audit.py --section all [--record]    everything; --record appends the policy evaluation (staging schema only)

The connection is READ ONLY (server-enforced): this script cannot change any table. With --record it additionally opens a
separate write connection, and ONLY for a schema named tmc_stage*: recording on the production schema is refused here.
Every number is labelled with its evidence class and dataset size; timing is wall clock on this host.
"""

import argparse
import json
import math
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config.settings import REPORTS_DIR, now_utc_iso, get_logger, opensearch_settings, resolve_dsn, schema_name  # noqa: E402
from tmc import db  # noqa: E402
from tmc.ingest import freshness as fr  # noqa: E402
from tmc.ingest.source_plane import body_hash_sql  # noqa: E402

log = get_logger("audit")


def wilson(k, n, z=1.96):
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    a = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return ((c - a) / d, (c + a) / d)


# Timestamp semantics (evidence: reports/TIMESTAMP_SEMANTICS.md). BEST-SUPPORTED reading = "utc": trusted updated_at/created_at are UTC.
# "band_ist" is a WORST-CASE sensitivity, not the resolved reading: it reads rows whose updated_at lies 5.0-6.5 h after their own created_at as
# IST. The data argue against it (offsets form a broad hump near 6 h, only 23 rows within 2 min of 5h30; stale rate 7.6 % there vs 0 % for
# original stamps). "ist" (everything IST) is rejected by the data (no future-dated values). Triggers are unchanged.
BAND = ("5 hours", "6.5 hours")
BAND_WIDE = ("4.5 hours", "7 hours")
BAND_NARROW = ("5.5 hours", "6.5 hours")


def band_sql(a, lo, hi):
    return f"({a}.created_at IS NOT NULL AND {a}.updated_at IS NOT NULL AND ({a}.updated_at - {a}.created_at) BETWEEN interval '{lo}' AND interval '{hi}')"


def resolved_ver_sql(a, ver, lo=BAND[0], hi=BAND[1], trusted=True):
    """version signal under the resolved reading: UTC, except band rows read as IST (minus 5.5 h)"""
    if not trusted:
        return ver
    return f"(CASE WHEN {band_sql(a, lo, hi)} THEN {a}.updated_at - interval '5.5 hours' ELSE {ver} END)"


def label_relation(conn, s):
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass(%s) IS NOT NULL AS x", (f"{s}.v_article_label_all",))
        return f"{s}.v_article_label_all" if cur.fetchone()["x"] else f"{s}.article_label"


def has_fp(conn, s):
    with conn.cursor() as cur:
        cur.execute("""SELECT count(*) AS n FROM information_schema.columns WHERE table_schema = %s AND table_name = 'article_label'
                       AND column_name = 'classification_input_hash'""", (s,))
        return cur.fetchone()["n"] == 1


PLAIN_SAMPLE_MOD = 46          # the insert-only plain table is hashed on 1 label in 46 (about 50,000 rows): a sample, reported as such


def section_counts(conn, s, specs):
    """exact, server-side: labels whose body hash differs from the source (stale), same-body labels whose version signal is after
    classification (flagged), and how well that version signal predicts a body change. Legacy labels only (no fingerprint)."""
    rel, out = label_relation(conn, s), {}
    where_extra = "AND l.label_source = 'base' AND l.classification_input_hash IS NULL" if rel.endswith("v_article_label_all") else ""
    for st, spec in specs.items():
        t0 = time.time()
        ver = spec["version"].format(a="s")
        sampled = not spec.get("mutable", True)
        trusted = st == "scraped_articles_trusted"
        sample_sql = f"AND l.article_id %% {PLAIN_SAMPLE_MOD} = 0" if sampled else ""
        with conn.cursor() as cur:
            cur.execute(f"""
              WITH j AS (SELECT l.classified_at, l.content_hash AS lh, {body_hash_sql('s.' + spec['content'])} AS sh, {ver} AS ver,
                                {resolved_ver_sql('s', ver, trusted=trusted)} AS verr,
                                {resolved_ver_sql('s', ver, *BAND_WIDE, trusted=trusted)} AS verr_wide,
                                {resolved_ver_sql('s', ver, *BAND_NARROW, trusted=trusted)} AS verr_narrow,
                                {band_sql('s', *BAND) if trusted else 'FALSE'} AS in_band
                           FROM {rel} l JOIN {spec['table']} s ON s.{spec['id']} = l.article_id
                          WHERE l.source_table = %s {where_extra} {sample_sql})
              SELECT count(*) AS labels,
                     count(*) FILTER (WHERE lh <> sh) AS stale,
                     count(*) FILTER (WHERE lh = sh AND ver > (classified_at AT TIME ZONE 'UTC')) AS flagged_same_body,
                     count(*) FILTER (WHERE lh <> sh AND ver > (classified_at AT TIME ZONE 'UTC')) AS stale_and_version_bumped,
                     count(*) FILTER (WHERE lh <> sh AND NOT (ver > (classified_at AT TIME ZONE 'UTC'))) AS stale_without_bump,
                     count(*) FILTER (WHERE lh = sh AND (ver AT TIME ZONE 'Asia/Kolkata') > classified_at) AS flagged_same_body_ist_reading,
                     count(*) FILTER (WHERE lh <> sh AND (ver AT TIME ZONE 'Asia/Kolkata') > classified_at) AS stale_and_version_bumped_ist_reading,
                     count(*) FILTER (WHERE lh = sh AND verr > (classified_at AT TIME ZONE 'UTC')) AS flagged_same_body_band_ist,
                     count(*) FILTER (WHERE lh <> sh AND verr > (classified_at AT TIME ZONE 'UTC')) AS stale_and_version_bumped_band_ist,
                     count(*) FILTER (WHERE lh = sh AND verr_wide > (classified_at AT TIME ZONE 'UTC')) AS flagged_same_body_band_ist_wide,
                     count(*) FILTER (WHERE lh <> sh AND verr_wide > (classified_at AT TIME ZONE 'UTC')) AS stale_and_bumped_band_ist_wide,
                     count(*) FILTER (WHERE lh = sh AND verr_narrow > (classified_at AT TIME ZONE 'UTC')) AS flagged_same_body_band_ist_narrow,
                     count(*) FILTER (WHERE lh <> sh AND verr_narrow > (classified_at AT TIME ZONE 'UTC')) AS stale_and_bumped_band_ist_narrow,
                     count(*) FILTER (WHERE in_band) AS labels_in_ist_band,
                     count(*) FILTER (WHERE in_band AND lh = sh AND ver > (classified_at AT TIME ZONE 'UTC')) AS band_flagged_under_utc,
                     count(*) FILTER (WHERE in_band AND lh = sh AND verr > (classified_at AT TIME ZONE 'UTC')) AS band_flagged_under_band_ist,
                     count(*) FILTER (WHERE ver IS NULL) AS version_null
                FROM j""", (st,))
            r = dict(cur.fetchone())
        r["sensitivity_ist_reading"] = (r["stale_and_version_bumped_ist_reading"] / r["stale"]) if r["stale"] else None
        r["version_signal_note"] = ("NAIVE timestamps in MIXED UTC/IST conventions: 'flagged' reads them as UTC (conservative, over-flags); "
                                    "the IST reading is reported alongside. For the insert-only plain table the signal is uninformative and is not used.")
        r["sampled"] = sampled
        r["sample_fraction"] = f"1/{PLAIN_SAMPLE_MOD}" if sampled else "exact (all labels)"
        r["sensitivity_band_ist_reading"] = (r["stale_and_version_bumped_band_ist"] / r["stale"]) if r["stale"] else None
        r["sensitivity"] = (r["stale_and_version_bumped"] / r["stale"]) if r["stale"] else None
        r["sensitivity_ci95"] = wilson(r["stale_and_version_bumped"], r["stale"]) if r["stale"] else None
        r["seconds"] = round(time.time() - t0, 1)
        out[st] = r
    return out


def section_coverage(conn, s, specs):
    rel, out = label_relation(conn, s), {}
    for st, spec in specs.items():
        t0 = time.time()
        with conn.cursor() as cur:
            cur.execute(f"""SELECT count(*) AS labels, count(*) FILTER (WHERE NOT EXISTS (SELECT 1 FROM {spec['table']} x WHERE x.{spec['id']} = l.article_id)) AS without_source
                              FROM (SELECT DISTINCT source_table, article_id FROM {rel} WHERE source_table = %s) l""", (st,))
            r = dict(cur.fetchone())
            schema_, _, relname = spec["table"].partition(".")
            cur.execute("SELECT n_tup_ins, n_tup_upd, n_tup_del FROM pg_stat_user_tables WHERE schemaname = %s AND relname = %s", (schema_, relname))
            r["counters"] = dict(cur.fetchone() or {})
        r["source_coverage"] = 1 - (r["without_source"] / r["labels"]) if r["labels"] else 1.0
        r["seconds"] = round(time.time() - t0, 1)
        out[st] = r
    return out


def section_drift(conn, s, specs, n_flagged, n_unflagged, seed=7):
    """re-score a sample of same-body labels with the CURRENT stored vectors (CPU, frozen heads) and measure the label-change rate,
    for the version-signal-flagged class and an unflagged control. Caveat recorded: the current stored vector is the writer's."""
    import numpy as np

    from tmc.classify import embed
    from tmc.classify.a0_model import A0Ensemble
    from tmc.os_client import make_client
    st, spec = "scraped_articles_trusted", specs["scraped_articles_trusted"]
    ver = spec["version"].format(a="s")
    verr = ver                                              # the flagged class under the best-supported reading: naive trusted stamps are UTC
    rel = label_relation(conn, s)
    with conn.cursor() as cur:
        cur.execute(f"""SELECT l.article_id, l.category_id, l.subtopic_id, l.category_confidence,
                               ({verr} > (l.classified_at AT TIME ZONE 'UTC')) AS flagged
                          FROM {rel} l JOIN {spec['table']} s ON s.{spec['id']} = l.article_id
                         WHERE l.source_table = %s AND {body_hash_sql('s.' + spec['content'])} = l.content_hash AND {ver} IS NOT NULL
                           AND l.article_id % 5 = 0""".replace("% 5", "%% 5"), (st,))
        rows = cur.fetchall()
    fl, un = [r for r in rows if r["flagged"]], [r for r in rows if not r["flagged"]]
    rng = np.random.default_rng(seed)
    pick = lambda L, n: [L[i] for i in rng.choice(len(L), size=min(n, len(L)), replace=False)]
    cfg = opensearch_settings()
    client = make_client(cfg)
    model = A0Ensemble()
    out = dict(pool=dict(flagged=len(fl), unflagged=len(un)), caveat="re-scored with the CURRENT stored vector (the writer's)")
    for name, pool, n in (("flagged_same_body", fl, n_flagged), ("unflagged_control", un, n_unflagged)):
        t0 = time.time()
        sample = pick(pool, n)
        ids = [str(r["article_id"]) for r in sample]
        docs = {}
        for i in range(0, len(ids), 250):
            for h in client.search(index=cfg["index"], request_timeout=240, body={"size": 500, "_source": ["article_id", "embedding"],
                    "query": {"bool": {"filter": [{"term": {"source_table": st}}, {"terms": {"article_id": ids[i:i + 250]}}]}}})["hits"]["hits"]:
                docs[int(h["_source"]["article_id"])] = h["_source"]
        use = [(r, docs[r["article_id"]]) for r in sample if r["article_id"] in docs and embed.stored_vector(docs[r["article_id"]]) is not None]
        P = []
        for i in range(0, len(use), 2000):
            E, _ = embed.embed_articles([d for _, d in use[i:i + 2000]])
            P += model.predict(E)
        cat = sum(1 for (r, _), p in zip(use, P) if r["category_id"] != p["category_id"])
        anyt = sum(1 for (r, _), p in zip(use, P) if r["category_id"] != p["category_id"] or r["subtopic_id"] != p["subtopic_id"])
        dl = [abs(float(r["category_confidence"]) - p["category_confidence"]) for (r, _), p in zip(use, P)]
        lo, hi = wilson(cat, len(use))
        out[name] = dict(n=len(use), category_changed=cat, category_change_rate=cat / len(use) if use else None, ci95=(lo, hi), any_tier_changed=anyt,
                         confidence_delta=dict(median=float(np.median(dl)) if dl else None, p99=float(np.percentile(dl, 99)) if dl else None,
                                               max=float(max(dl)) if dl else None), seconds=round(time.time() - t0, 1))
    return out


def section_title(specs):
    """title-only edit rate between the OLD (backing index ...-000001) and CURRENT copy of articles that exist in both"""
    from tmc.ingest.source_plane import title_hash
    from tmc.os_client import make_client
    cfg = opensearch_settings()
    client = make_client(cfg)
    names = list(client.indices.get(index=cfg["index"]).keys())
    old_i, new_i = sorted(names)[0], sorted(names)[-1]
    t0 = time.time()

    def scan(index):
        out, after = {}, None
        while True:
            body = {"size": 5000, "_source": ["article_id", "title", "content_hash"], "sort": [{"_doc": "asc"}],
                    "query": {"term": {"source_table": "scraped_articles_trusted"}}}
            if after:
                body["search_after"] = after
            h = client.search(index=index, request_timeout=240, body=body)["hits"]["hits"]
            if not h:
                return out
            for x in h:
                d = x["_source"]
                out[int(d["article_id"])] = (title_hash(d.get("title")), d.get("content_hash"))
            after = h[-1]["sort"]

    old, new = scan(old_i), scan(new_i)
    both = set(old) & set(new)
    same_body = [a for a in both if old[a][1] == new[a][1]]
    title_changed = sum(1 for a in same_body if old[a][0] != new[a][0])
    body_changed = sum(1 for a in both if old[a][1] != new[a][1])
    return dict(index_old=old_i, index_new=new_i, pairs=len(both), body_identical_pairs=len(same_body), title_only_edits=title_changed,
                title_only_edit_rate=title_changed / len(same_body) if same_body else None, body_changed_pairs=body_changed,
                seconds=round(time.time() - t0, 1), evidence="old copy vs current copy of the same article")


def section_parity(conn, s, specs):
    from tmc.ingest import plane_parity as pp
    from tmc.os_client import make_client
    cfg = opensearch_settings()
    client = make_client(cfg)
    out = {}
    for st, spec in specs.items():
        if st != "scraped_articles_trusted":                        # the plain table is checked as a rolling 1/7 slice by the cycle
            continue
        rep = pp.run_parity(conn, s, st, client, cfg["index"], spec=spec, record=False)
        out[st] = dict(rep, gate=pp.gate(rep))
    return out


def metrics_for_triggers(counts, coverage, drift, title, parity, nontrusted_mutations, reading="utc"):
    """the metrics that drive the policy triggers, under one reading of the NAIVE source timestamps (they mix UTC and IST per writer)"""
    c = counts["scraped_articles_trusted"]
    cov = [v["source_coverage"] for v in coverage.values()]
    par = parity["scraped_articles_trusted"]
    parity_ok = 1.0 - par["conflict_rate"] if par["compared"] else 1.0
    if reading == "utc":
        flagged, bumped = c["flagged_same_body"], c["stale_and_version_bumped"]
    elif reading == "band_ist":
        flagged, bumped = c["flagged_same_body_band_ist"], c["stale_and_version_bumped_band_ist"]
    else:
        flagged, bumped = c["flagged_same_body_ist_reading"], c["stale_and_version_bumped_ist_reading"]
    return dict(stale_count=c["stale"], flagged_count=flagged, flagged_change_rate=drift["flagged_same_body"]["category_change_rate"],
                flagged_change_upper=drift["flagged_same_body"]["ci95"][1], unflagged_change_upper=drift["unflagged_control"]["ci95"][1],
                sensitivity_lower=wilson(bumped, c["stale"])[0] if c["stale"] else None, plane_parity=parity_ok, source_coverage=min(cov),
                nontrusted_mutations=nontrusted_mutations, title_edit_rate=title["title_only_edit_rate"])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--section", choices=["counts", "coverage", "drift", "title", "parity", "all"], default="all")
    ap.add_argument("--n-flagged", type=int, default=5000)
    ap.add_argument("--n-unflagged", type=int, default=1000)
    ap.add_argument("--record", action="store_true", help="append the policy evaluation (schema tmc_stage* only)")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    dsn, s = resolve_dsn(), schema_name()
    specs = {t: fr.source_spec(t) for t in fr.DEFAULT_SPECS}
    rep = dict(generated_at_utc=now_utc_iso(), schema=s, read_only=True, sections={},
               specs={t: sp["table"] for t, sp in specs.items()})
    t0 = time.time()
    with db.connect(dsn) as conn:
        conn.read_only = True
        with conn.cursor() as cur:
            cur.execute("SET statement_timeout = '3h'")
        sec = lambda name: a.section in (name, "all")
        if sec("counts"):
            rep["sections"]["counts"] = section_counts(conn, s, specs)
            conn.rollback()
        if sec("coverage"):
            rep["sections"]["coverage"] = section_coverage(conn, s, specs)
            conn.rollback()
        if sec("drift"):
            rep["sections"]["drift"] = section_drift(conn, s, specs, a.n_flagged, a.n_unflagged)
            conn.rollback()
        if sec("parity"):
            rep["sections"]["parity"] = section_parity(conn, s, specs)
            conn.rollback()
    if sec("title"):
        rep["sections"]["title"] = section_title(specs)
    rep["seconds_total"] = round(time.time() - t0, 1)
    if a.section == "all":
        sc = rep["sections"]
        plain = sc["coverage"]["scraped_articles"]["counters"]
        mut = int(plain.get("n_tup_upd", 0)) + int(plain.get("n_tup_del", 0))
        rep["trigger_metrics"] = {r_: metrics_for_triggers(sc["counts"], sc["coverage"], sc["drift"], sc["title"], sc["parity"], mut, reading=r_)
                                  for r_ in ("utc", "ist", "band_ist")}
        from tmc import eligibility
        fired = {r_: eligibility.evaluate(m_) for r_, m_ in rep["trigger_metrics"].items()}
        rep["triggers_fired_by_reading"] = {r_: [dict(id=i, rule=d, observed=o) for i, d, o in f] for r_, f in fired.items()}
        # a trigger fires if it fires under EITHER reading of the mixed-timezone timestamps: the policy is only as safe as the worse reading
        rep["triggers_fired"] = sorted({i for f in fired.values() for i, _, _ in f})
        rep["triggers_fired_best_supported_reading"] = sorted({i for i, _, _ in fired["utc"]})
        rep["triggers_fired_band_ist_worst_case"] = sorted({i for i, _, _ in fired["band_ist"]})
        rep["reading_note"] = ("best-supported = 'utc'; 'band_ist' = worst-case sensitivity (rows with updated_at 5.0-6.5 h after created_at read as IST); "
                               "'ist' = everything IST (rejected by the data). triggers_fired is the union over all three (conservative); triggers are unchanged")
        if a.record:
            if not s.startswith("tmc_stage"):
                raise SystemExit("--record is refused for any schema except tmc_stage*")
            with db.connect(dsn) as wconn:
                worst = next((m_ for r_, m_ in rep["trigger_metrics"].items() if fired[r_]), rep["trigger_metrics"]["utc"])
                rep["recorded"] = eligibility.record_evaluation(wconn, s, worst, evidence=dict(audit=a.out or "stale_label_audit", both_readings=rep["trigger_metrics"]))
                wconn.commit()
    out = Path(a.out) if a.out else REPORTS_DIR / f"stale_label_audit_{s}.json"
    out.write_text(json.dumps(rep, indent=2, default=str))
    print(json.dumps(rep, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
