#!/usr/bin/env python3
"""Stage 2 QA for one classify run -- must PASS before any metric is computed.

Checks (each PASS/FAIL; any FAIL -> exit 1):
  population     prediction count == run_log population == declared n; run status 'ok'
  duplicates     no duplicate (source_table, article_id) per run or per model_version; no duplicate content_hash
  taxonomy_ids   every id exists at its tier (chain, head_* audit columns, top3)
  hierarchy      subtopic -> category -> topic -> domain parent links hold on every row
  gate           active gate is a registered gate (config/gates.py); every row carries the run's own registered gate; in_scope matches the gate;
                 v_article_scoped keeps every row and in_scope == (domain_id <> 'D00')
  nulls          no NULL in any required or audit column
  scores         confidences/margins in range and finite; top3 well formed and consistent with the headline
  append_only    trigger present and enabled; UPDATE and DELETE are rejected (tried in a rolled-back txn)
  separation     validation_label untouched by the run and referenced by no view/FK; every article_label row
                 belongs to a logged classify run with the production model version and an allowed embedding source
  reproducible   re-fetch the stored vectors from OpenSearch, re-score with the frozen heads, compare with the rows.
                 Rows are split in THREE classes: exact (the classified document still exists: zero tolerance), re-stamped
                 (new ingested_at but the same classifier input: label/confidence drift bounds), content-changed (the input
                 itself changed: not drift-tested, reported, capped). Numeric bounds are unchanged.
  single_label   at most one eligible current label per (source_table, article_id, model_version) for the run's articles
  token_identity the classifier tokenizer gives identical ids for exact vs whitespace-collapsed text (the premise of the
                 classification_input_hash), checked on a sample of the run's own documents

Two outcomes are reported SEPARATELY. Reproducibility = the checks above. Current-data validity = whether every article of
the run has an eligible current label for its CURRENT input (content-changed rows are listed in
reports/stage2_qa_run<id>_content_changed.csv and are NOT valid for current content even when reproducibility passes).

Writes reports/stage2_qa_run<id>.{json,md}. Reads the database and OpenSearch; the only write is the rolled-back
append-only probe.
"""

import argparse
import json
import math
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import psycopg  # noqa: E402

from config import gates  # noqa: E402
from config.settings import (EMBED_SOURCES, MODEL_VERSION, REPORTS_DIR, TAXONOMY_VERSION, opensearch_settings,  # noqa: E402
                             resolve_dsn, schema_name)
from tmc import assets, db  # noqa: E402
from tmc.classify import input_identity as ii  # noqa: E402
from tmc.schema_v5 import APPEND_ONLY  # noqa: E402

REQUIRED = ("source_table", "article_id", "model_version", "url", "run_id", "category_id", "topic_id", "domain_id",
            "subtopic_id", "category_confidence", "category_margin", "subtopic_confidence", "top3", "head_domain_id",
            "head_domain_conf", "head_topic_id", "head_topic_conf", "head_subtopic_id", "head_subtopic_conf",
            "embedding_source", "tau_adjusted", "taxonomy_version", "gate_version_at_run", "classified_at")
INFO_NULLABLE = ("content_hash", "published_at", "os_ingested_at")
EPS = 1e-5


def check(name, ok, **detail):
    return dict(check=name, passed=bool(ok), **detail)


def fin(x):
    return x is not None and math.isfinite(x)


def run_checks(dsn, s, run_id, reproduce=True):
    out = []
    run = db.fetch_one(dsn, f"SELECT * FROM {s}.run_log WHERE run_id = %s", (run_id,))
    if run is None:
        raise SystemExit(f"run {run_id} not found")
    rows = db.fetch(dsn, f"SELECT * FROM {s}.v_article_label_all WHERE run_id = %s ORDER BY source_table, article_id",
                    (run_id,))
    nodes, classes = assets.load_taxonomy()
    tier_of = {k: v["tier"] for k, v in nodes.items()}
    n = len(rows)

    # population
    pop = (run["counts"] or {}).get("population")
    declared = (run["config"] or {}).get("population", {}).get("n")
    out.append(check("population", run["status"] == "ok" and n == pop == declared and n > 0,
                     rows=n, run_log_population=pop, declared_n=declared, run_status=run["status"]))

    # duplicates
    k_run = Counter((r["source_table"], r["article_id"]) for r in rows)
    k_model = db.fetch_one(dsn, f"""SELECT count(*) AS n FROM (SELECT 1 FROM {s}.v_article_label_all WHERE model_version = %s
                                    GROUP BY source_table, article_id, model_version,
                                             coalesce(classification_input_hash, 'legacy:' || content_hash),
                                             coalesce(inference_config_id, 'legacy') HAVING count(*) > 1) x""", (MODEL_VERSION,))["n"]
    h = Counter(r["content_hash"] for r in rows if r["content_hash"])
    dup_run, dup_hash = sum(v > 1 for v in k_run.values()), sum(v > 1 for v in h.values())
    out.append(check("duplicates", dup_run == 0 and k_model == 0 and dup_hash == 0,
                     duplicate_article_per_run=dup_run, duplicate_article_per_model_version=k_model,
                     duplicate_content_hash_in_run=dup_hash))

    # taxonomy ids
    bad_ids = []
    for r in rows:
        want = [(r["domain_id"], "domain"), (r["topic_id"], "topic"), (r["category_id"], "category"),
                (r["subtopic_id"], "subtopic"), (r["head_domain_id"], "domain"), (r["head_topic_id"], "topic"),
                (r["head_subtopic_id"], "subtopic")] + [(x.get("id"), "category") for x in (r["top3"] or [])]
        bad_ids += [(r["article_id"], i, t) for i, t in want if tier_of.get(i) != t]
    out.append(check("taxonomy_ids", not bad_ids, invalid=len(bad_ids), examples=bad_ids[:5],
                     taxonomy_version=sorted({r["taxonomy_version"] for r in rows})))

    # hierarchy
    bad_h = [r["article_id"] for r in rows
             if nodes.get(r["subtopic_id"], {}).get("parent") != r["category_id"]
             or nodes.get(r["category_id"], {}).get("parent") != r["topic_id"]
             or nodes.get(r["topic_id"], {}).get("parent") != r["domain_id"]]
    out.append(check("hierarchy", not bad_h, invalid=len(bad_h), examples=bad_h[:5],
                     head_disagreement_with_chain=dict(
                         domain=sum(r["head_domain_id"] != r["domain_id"] for r in rows),
                         topic=sum(r["head_topic_id"] != r["topic_id"] for r in rows),
                         subtopic=sum(r["head_subtopic_id"] != r["subtopic_id"] for r in rows))))

    # gate
    g = db.fetch(dsn, f"SELECT gate_version, min_confidence, min_margin, excluded_domains FROM {s}.gate_config "
                      f"WHERE is_active")
    g = [dict(x, min_confidence=float(x["min_confidence"]), min_margin=float(x["min_margin"])) for x in g]
    v = db.fetch(dsn, f"SELECT article_id, source_table, domain_id, category_confidence, category_margin, in_scope, gate_version FROM {s}.v_article_scoped "
                      f"WHERE run_id = %s", (run_id,))
    inelig = db.fetch(dsn, f"""SELECT validity, count(*) AS n FROM {s}.v_article_label_validity WHERE run_id = %s
                               AND validity NOT IN ('verified_current', 'legacy_heuristic') GROUP BY 1""", (run_id,))
    n_inelig = sum(x["n"] for x in inelig)
    gate_ok = len(g) == 1 and gates.is_known(g[0])
    ag = g[0] if gate_ok else None
    wrong = [x["article_id"] for x in v if ag is not None
             and x["in_scope"] != gates.in_scope(x["domain_id"], x["category_confidence"], x["category_margin"], ag)]
    stamped = Counter(r["gate_version_at_run"] for r in rows)
    run_gate = ((run["config"] or {}).get("gate") or {})
    # the run keeps the gate it was classified under (a later gate change never rewrites history): every row carries ONE registered
    # gate version, equal to the gate recorded in run_log.config, with unchanged parameters
    stamp_ok = len(stamped) == 1 and next(iter(stamped)) == run_gate.get("gate_version") and gates.is_known(run_gate)
    out.append(check("gate", gate_ok and len(v) + n_inelig == n and not wrong and stamp_ok,
                     active_gate=g, view_rows=len(v), ineligible_rows_explained={x["validity"]: x["n"] for x in inelig},
                     in_scope_mismatch=len(wrong), stamped=dict(stamped), run_gate=run_gate,
                     in_scope=sum(x["in_scope"] for x in v), out_of_scope=sum(not x["in_scope"] for x in v)))

    # nulls
    nulls = {c: sum(r[c] is None for r in rows) for c in REQUIRED}
    out.append(check("nulls", not any(nulls.values()), required_null_counts={k: v for k, v in nulls.items() if v},
                     info_nullable_counts={c: sum(r[c] is None for r in rows) for c in INFO_NULLABLE}))

    # scores
    bad_s = Counter()
    for r in rows:
        cc, m, sc = r["category_confidence"], r["category_margin"], r["subtopic_confidence"]
        if not all(fin(x) for x in (cc, m, sc, r["head_domain_conf"], r["head_topic_conf"], r["head_subtopic_conf"])):
            bad_s["non_finite"] += 1
            continue
        if not 0 < cc <= 1 + EPS:
            bad_s["category_confidence_range"] += 1
        if not -EPS <= m <= cc + EPS:
            bad_s["margin_range"] += 1
        if not 0 < sc <= 1 + EPS:
            bad_s["subtopic_confidence_range"] += 1
        if sc > r["head_subtopic_conf"] + EPS:
            bad_s["constrained_subtopic_above_head_max"] += 1
        if not all(0 < r[f"head_{t}_conf"] <= 1 + EPS for t in ("domain", "topic", "subtopic")):
            bad_s["head_conf_range"] += 1
        t3 = r["top3"] or []
        ps = [x.get("p") for x in t3]
        if (len(t3) != 3 or len({x.get("id") for x in t3}) != 3 or ps != sorted(ps, reverse=True)
                or sum(ps) > 1 + EPS or t3[0]["id"] != r["category_id"] or abs(ps[0] - cc) > EPS
                or abs((ps[0] - ps[1]) - m) > 2 * EPS):
            bad_s["top3_inconsistent"] += 1
        if r["tau_adjusted"]:
            bad_s["tau_adjusted"] += 1
    cs = sorted(r["category_confidence"] for r in rows)
    out.append(check("scores", not bad_s, violations=dict(bad_s),
                     category_confidence=dict(min=cs[0], median=cs[n // 2], max=cs[-1]) if cs else {}))

    # append-only
    trig = db.fetch(dsn, """SELECT tgname, tgenabled FROM pg_trigger
                            WHERE tgrelid = to_regclass(%s) AND NOT tgisinternal""", (f"{s}.article_label",))
    rejected = {}
    key = (rows[0]["source_table"], rows[0]["article_id"], rows[0]["model_version"]) if rows else None
    with db.connect(dsn) as conn:
        try:
            for op, sql in (("UPDATE", f"UPDATE {s}.article_label SET category_id = category_id "
                                       f"WHERE source_table=%s AND article_id=%s AND model_version=%s"),
                            ("DELETE", f"DELETE FROM {s}.article_label "
                                       f"WHERE source_table=%s AND article_id=%s AND model_version=%s")):
                try:
                    with conn.transaction(), conn.cursor() as cur:
                        cur.execute(sql, key)
                    rejected[op] = False
                except psycopg.errors.RaiseException as e:
                    rejected[op] = "append-only" in str(e)
        finally:
            conn.rollback()
    after = db.fetch_one(dsn, f"SELECT count(*) AS n FROM {s}.v_article_label_all WHERE run_id = %s", (run_id,))["n"]      # revision runs live in the sidecar table
    side = {tb: db.fetch(dsn, """SELECT tgenabled FROM pg_trigger WHERE tgrelid = to_regclass(%s) AND NOT tgisinternal
                                  AND tgname = %s""", (f"{s}.{tb}", f"{tb}_immutable")) for tb in APPEND_ONLY}
    side_ok = {tb: bool(v_) and v_[0]["tgenabled"] == "O" for tb, v_ in side.items()}
    out.append(check("append_only", any(t["tgname"] == "article_label_immutable" and t["tgenabled"] == "O" for t in trig)
                     and rejected == {"UPDATE": True, "DELETE": True} and after == n and all(side_ok.values()),
                     triggers=[dict(t) for t in trig], rejected=rejected, rows_after_probe=after, sidecar_triggers_enabled=side_ok))

    # separation from validation labels
    vl = db.fetch_one(dsn, f"""SELECT count(*) AS n, count(*) FILTER (WHERE labeled_at >= %s) AS since_run
                               FROM {s}.validation_label""", (run["started_at"],))
    deps = db.fetch_one(dsn, """SELECT count(*) AS n FROM pg_depend d JOIN pg_rewrite r ON r.oid = d.objid
                                WHERE d.refobjid = to_regclass(%s)""", (f"{s}.validation_label",))["n"]
    fks = db.fetch_one(dsn, """SELECT count(*) AS n FROM pg_constraint WHERE contype = 'f'
                               AND (conrelid = to_regclass(%s) OR confrelid = to_regclass(%s))""",
                       (f"{s}.validation_label",) * 2)["n"]
    foreign = db.fetch_one(dsn, f"""SELECT count(*) AS n FROM {s}.v_article_label_all l
                                    LEFT JOIN {s}.run_log r ON r.run_id = l.run_id
                                    WHERE r.run_id IS NULL OR r.stage <> 'classify' OR l.model_version <> %s
                                       OR l.embedding_source <> ALL (%s)""",
                           (MODEL_VERSION, list(EMBED_SOURCES)))["n"]
    out.append(check("separation", vl["since_run"] == 0 and deps == 0 and fks == 0 and foreign == 0
                     and all(r["taxonomy_version"] == TAXONOMY_VERSION for r in rows),
                     validation_label_rows=vl["n"], validation_label_rows_written_since_run=vl["since_run"],
                     views_on_validation_label=deps, fks_on_validation_label=fks,
                     article_label_rows_not_from_a_classify_run=foreign))

    # reproducibility: re-fetch stored vectors and re-score
    srcs = Counter(r["embedding_source"] for r in rows)
    changed_rows, docs = [], {}
    if reproduce:
        docs = fetch_docs(rows)
        chk, changed_rows = reproduce_rows(rows, got=docs)
        out.append(chk)
        out.append(token_identity_check(docs))
    out.append(single_label_check(dsn, s, rows))
    validity = validity_summary(dsn, s, run_id, rows, changed_rows)
    return run, rows, out, dict(embedding_source=dict(srcs), current_data_validity=validity,
                                content_changed=[dict(source_table=r["source_table"], article_id=r["article_id"], content_hash=r["content_hash"],
                                                      label_input_hash=r.get("classification_input_hash")) for r, _ in changed_rows])


# --- reproducibility check -------------------------------------------------------------------------------------------------
# A stored prediction is reproducible when re-scoring THE SAME INPUT with the frozen model gives the same output. Every label
# stores the identity of the OpenSearch document it was computed from (os_ingested_at + content_hash). The writer re-writes
# documents after the fact (new ingested_at, usually the same text), so documents fall in three classes:
#   * exact         the classified document still exists: zero tolerance on every label and head, 1e-6 on both confidences,
#                   and the embedding source must match. Unchanged.
#   * re-stamped    a replacement document with the SAME classifier input (same body hash and, for fingerprinted labels, the
#                   same classification_input_hash): its replacement copy is re-scored and bounded: label-change rate at most
#                   LABEL_DRIFT_MAX, |confidence delta| at most CONF_DRIFT_MAX. No share cap: it is a real re-score of the frozen heads.
#   * content-changed  the input itself differs: the old label is NOT valid for the current content. It is not drift-tested
#                   (a different input), it is reported by key, and its share of the run is capped at UNVERIFIABLE_MAX_SHARE.
# Numeric bounds are the pre-existing ones; none was raised.
CONF_EXACT_TOL = 1e-6
UNVERIFIABLE_MAX_SHARE = 0.10
LABEL_DRIFT_MAX = 0.002
CONF_DRIFT_MAX = 0.05
LABEL_FIELDS = ("domain_id", "topic_id", "category_id", "subtopic_id")
TOKEN_SAMPLE = 200
REENCODE_SAMPLE = int(__import__("os").environ.get("TMC_QA_REENCODE_SAMPLE", "60"))


def _same_instant(doc_ts, stored):
    from datetime import datetime
    if doc_ts is None or stored is None:
        return False
    return (datetime.fromisoformat(doc_ts) if isinstance(doc_ts, str) else doc_ts) == stored


def pin_copies(rows, got):
    """-> (exact [(row, doc)], replaced [(row, newest doc)], missing [key]): exact = the document the classifier used still exists"""
    exact, replaced, missing = [], [], []
    for r in rows:
        k = (r["source_table"], r["article_id"])
        copies = got.get(k)
        if not copies:
            missing.append(k)
            continue
        pinned = [d for d in copies if _same_instant(d.get("ingested_at"), r["os_ingested_at"]) and d.get("content_hash") == r["content_hash"]]
        if pinned:
            exact.append((r, pinned[0]))
        else:
            replaced.append((r, max(copies, key=lambda d: d.get("ingested_at") or "")))
    return exact, replaced, missing


def split_replaced(replaced):
    """-> (restamped, content_changed). A replacement is a re-stamp only if the CLASSIFIER INPUT is unchanged:
    same body hash, and (for fingerprinted labels) same classification_input_hash. An empty stored hash is never a re-stamp."""
    restamped, changed = [], []
    for r, d in replaced:
        same_body = bool(r.get("content_hash")) and d.get("content_hash") == r["content_hash"]
        fp = r.get("classification_input_hash")
        same_input = same_body and (fp is None or ii.classification_input_hash(d.get("title"), d.get("content")) == fp)
        (restamped if same_input else changed).append((r, d))
    return restamped, changed


def drift(replaced_rows, preds):
    """label changes and confidence drift of replaced-source rows against their replacement copy"""
    labels, mx = 0, 0.0
    for r, p in zip(replaced_rows, preds):
        labels += any(r[f] != p[f] for f in LABEL_FIELDS)
        mx = max(mx, abs(r["category_confidence"] - p["category_confidence"]), abs(r["subtopic_confidence"] - p["subtopic_confidence"]))
    return labels, mx


def reproducible_ok(n_rows, n_restamped, label_changes, max_conf_delta, n_changed, exact_mismatches, n_missing):
    """exact rows must match exactly, nothing may be missing, content-changed rows stay under the cap, and re-stamped drift stays in its bounds"""
    if n_missing or exact_mismatches:
        return False
    if n_changed / max(n_rows, 1) > UNVERIFIABLE_MAX_SHARE:
        return False
    if n_restamped == 0:                                      # the drift bounds only describe re-stamped rows
        return True
    return label_changes / n_restamped <= LABEL_DRIFT_MAX and max_conf_delta <= CONF_DRIFT_MAX


def fetch_docs(rows):
    """{(source_table, article_id): [every index copy]} with the fields QA needs"""
    from config.settings import opensearch_settings as _os
    from tmc.os_client import make_client
    cfg = _os()
    c = make_client(cfg)
    got, by_table = {}, {}
    for r in rows:
        by_table.setdefault(r["source_table"], []).append(str(r["article_id"]))
    for table, ids in by_table.items():
        for i in range(0, len(ids), 500):
            hits = c.search(index=cfg["index"], request_timeout=240, body={
                "size": 1000, "_source": ["source_table", "article_id", "embedding", "title", "content", "content_hash", "ingested_at",
                                          "updated_at", "ingest_version", "embedding_model", "embedding_truncated"],
                "query": {"bool": {"filter": [{"term": {"source_table": table}}, {"terms": {"article_id": ids[i:i + 500]}}]}}})["hits"]["hits"]
            for h in hits:
                got.setdefault((table, int(h["_source"]["article_id"])), []).append(h["_source"])
    return got


def reproduce_rows(rows, allow_differing=False, got=None):
    """-> (check dict, content_changed [(row, doc)])  (allow_differing: kept for call compatibility)"""
    from tmc.classify import embed
    from tmc.classify.a0_model import A0Ensemble
    got = got if got is not None else fetch_docs(rows)
    exact, replaced, missing = pin_copies(rows, got)
    restamped, changed = split_replaced(replaced)
    model = A0Ensemble()
    mism = Counter()
    exact_fb = [(r, d) for r, d in exact if r["embedding_source"] != "opensearch"]      # labels made by a fresh encode (revisions)
    exact = [(r, d) for r, d in exact if r["embedding_source"] == "opensearch"]
    if exact:
        E, srcs = embed.embed_articles([d for _, d in exact])
        for (r, _), p, sx in zip(exact, model.predict(E), srcs):
            for k in (*LABEL_FIELDS, "head_domain_id", "head_topic_id", "head_subtopic_id"):
                mism[k] += r[k] != p[k]
            mism["category_confidence"] += abs(r["category_confidence"] - p["category_confidence"]) > CONF_EXACT_TOL
            mism["subtopic_confidence"] += abs(r["subtopic_confidence"] - p["subtopic_confidence"]) > CONF_EXACT_TOL
            mism["embedding_source"] += r["embedding_source"] != sx
    mism = {k: v for k, v in mism.items() if v}
    label_changes, max_delta = 0, 0.0
    if restamped:
        E2, _ = embed.embed_articles([d for _, d in restamped])
        label_changes, max_delta = drift([r for r, _ in restamped], model.predict(E2))
    fb_changes, fb_delta, fb_n = 0, 0.0, 0
    if exact_fb:                                              # re-encode a bounded sample with the fallback encoder; GPU/CPU encoding is
        import os                                             # not bit-exact, so these rows use the drift bounds, not zero tolerance
        sample = exact_fb[:REENCODE_SAMPLE]
        enc = embed.FallbackEncoder(device=os.environ.get("TMC_QA_DEVICE", "cpu"), batch_size=2)
        E3, _ = embed.embed_articles([dict(d, embedding=None) for _, d in sample], encoder=enc)
        fb_changes, fb_delta = drift([r for r, _ in sample], model.predict(E3))
        fb_n = len(sample)
    n = max(len(rows), 1)
    share_changed = len(changed) / n
    rate = label_changes / len(restamped) if restamped else 0.0
    ok = reproducible_ok(len(rows), len(restamped) + fb_n, label_changes + fb_changes, max(max_delta, fb_delta), len(changed), mism, len(missing))
    detail = dict(rows=len(rows), exact_rows_rescored=len(exact), exact_mismatches=mism, restamped=len(restamped),
                  restamped_label_changes=label_changes, restamped_label_change_rate=round(rate, 6),
                  restamped_max_confidence_delta=round(max_delta, 5),
                  fresh_encode_rows=len(exact_fb), fresh_encode_reencoded_sample=fb_n, fresh_encode_label_changes=fb_changes,
                  fresh_encode_max_confidence_delta=round(fb_delta, 5), content_changed=len(changed),
                  content_changed_share=round(share_changed, 5),
                  content_changed_NOT_VALID_FOR_CURRENT_CONTENT=[f"{r['source_table']}:{r['article_id']}" for r, _ in changed][:20],
                  missing_from_index=len(missing),
                  bounds=dict(max_content_changed_share=UNVERIFIABLE_MAX_SHARE, max_label_change_rate=LABEL_DRIFT_MAX,
                              max_confidence_delta=CONF_DRIFT_MAX),
                  # pre-existing report keys, kept for readers of older reports
                  source_replaced=len(replaced), source_replaced_share=round(len(replaced) / n, 5))
    return check("reproducible", ok, **detail), changed


def token_identity_check(got):
    """the premise of classification_input_hash: exact and whitespace-collapsed text tokenise identically (sample of this run's docs)"""
    import os
    from tmc.classify.embed import recipe_text
    from tmc.ingest.source_plane import collapse
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    try:
        from transformers import AutoTokenizer
        from config.settings import EMBED_MODEL, FALLBACK_MAX_SEQ
        tok = AutoTokenizer.from_pretrained(EMBED_MODEL, local_files_only=True)
    except Exception as exc:                                  # cannot verify the premise: fail closed, never skip silently
        return check("token_identity", False, error=f"tokenizer unavailable: {exc!r}"[:200])
    docs = [max(c, key=lambda d: d.get("ingested_at") or "") for c in got.values()][:TOKEN_SAMPLE]
    differing = diff_tokens = 0
    for d in docs:
        exact = recipe_text(d.get("title"), d.get("content"))
        col = recipe_text(collapse(d.get("title")), collapse(d.get("content")))
        differing += exact != col
        diff_tokens += tok(exact, truncation=True, max_length=FALLBACK_MAX_SEQ)["input_ids"] != tok(col, truncation=True, max_length=FALLBACK_MAX_SEQ)["input_ids"]
    return check("token_identity", diff_tokens == 0 and bool(docs), docs_checked=len(docs), docs_with_raw_whitespace_difference=differing,
                 token_id_mismatches=diff_tokens)


def _ids_by_table(rows):
    by = {}
    for r in rows:
        by.setdefault(r["source_table"], set()).add(r["article_id"])
    return {st: sorted(ids) for st, ids in by.items()}


def single_label_check(dsn, s, rows):
    """runtime assertion: no article of this run has more than one eligible current label.
    The keys are passed as plain quals on the key columns (source_table = x AND article_id = ANY(...)), which Postgres pushes into the view's
    DISTINCT ON sub-queries: about 0.2 s. A (source_table, article_id) IN (SELECT ... unnest) semi-join did not push down and evaluated the whole
    view over every label (about 240 s at production scale)."""
    bad, n_keys = 0, 0
    for st, ids in _ids_by_table(rows).items():
        n_keys += len(ids)
        for i in range(0, len(ids), VIEW_CHUNK):
            bad += db.fetch_one(dsn, f"""SELECT count(*) AS n FROM (SELECT 1 FROM {s}.v_article_label_current
                                          WHERE source_table = %s AND article_id = ANY(%s)
                                          GROUP BY source_table, article_id, model_version HAVING count(*) > 1) x""",
                                (st, ids[i:i + VIEW_CHUNK]))["n"]
    return check("single_label", bad == 0, articles_with_more_than_one_eligible_label=bad, articles_checked=n_keys)


# keys per query against the eligibility views; the keys are pushed down as quals, so this only bounds the size of one array parameter
VIEW_CHUNK = 50_000


def validity_summary(dsn, s, run_id, rows, changed_rows):
    """Current-data validity of the run's ARTICLES (separate from reproducibility): resolved only if every article has an
    eligible current label for its current input and no QA-detected content change is still served by an eligible old label."""
    no_eligible = 0
    for st, ids in _ids_by_table(rows).items():
        for i in range(0, len(ids), VIEW_CHUNK):
            part = ids[i:i + VIEW_CHUNK]
            # key quals are pushed into the view (see single_label_check); the old whole-view MATERIALIZED join took about 500 s per run
            have = db.fetch_one(dsn, f"""SELECT count(DISTINCT article_id) AS n FROM {s}.v_article_label_current
                                          WHERE source_table = %s AND article_id = ANY(%s)""", (st, part))["n"]
            no_eligible += len(part) - have
    served = 0
    by_st = {}
    for r, _ in changed_rows:
        by_st.setdefault(r["source_table"], []).append((r["article_id"], r["content_hash"]))
    for st, pairs in by_st.items():
        for i in range(0, len(pairs), VIEW_CHUNK):
            part = pairs[i:i + VIEW_CHUNK]
            served += db.fetch_one(dsn, f"""SELECT count(*) AS n FROM (
                                              SELECT DISTINCT c.article_id FROM {s}.v_article_label_current c
                                               WHERE c.source_table = %s AND c.article_id = ANY(%s)
                                                 AND (c.article_id, c.content_hash) IN (SELECT * FROM unnest(%s::bigint[], %s::text[]))) x""",
                                   (st, [a for a, _ in part], [a for a, _ in part], [h for _, h in part]))["n"]
    by_validity = {x["validity"]: x["n"] for x in db.fetch(dsn, f"SELECT validity, count(*) AS n FROM {s}.v_article_label_validity "
                                                                f"WHERE run_id = %s GROUP BY 1", (run_id,))}
    unresolved = no_eligible + served
    return dict(status="RESOLVED" if unresolved == 0 else f"UNRESOLVED ({unresolved})", unresolved=unresolved,
                articles_without_eligible_label=no_eligible, content_changed_still_served_by_old_label=served,
                content_changed_detected=len(changed_rows), by_validity=by_validity,
                note="'verified_current' is the only verified state; 'legacy_heuristic' is a heuristic, not proof")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run-id", type=int, required=True)
    ap.add_argument("--skip-reproduce", action="store_true")
    ap.add_argument("--require-valid", action="store_true", help="exit 3 when reproducibility passes but current-data validity is unresolved")
    a = ap.parse_args()
    dsn, s = resolve_dsn(), schema_name()
    run, rows, checks, extra = run_checks(dsn, s, a.run_id, reproduce=not a.skip_reproduce)
    passed = all(c["passed"] for c in checks)
    validity = extra["current_data_validity"]
    rep = dict(generated_at=datetime.now(timezone.utc).isoformat(), run_id=a.run_id, passed=passed,
               n_rows=len(rows), **extra, checks=checks)
    base = REPORTS_DIR / f"stage2_qa_run{a.run_id}"
    base.with_suffix(".json").write_text(json.dumps(rep, indent=2, default=str))
    if extra["content_changed"]:
        import csv
        with open(REPORTS_DIR / f"stage2_qa_run{a.run_id}_content_changed.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(extra["content_changed"][0]))
            w.writeheader()
            w.writerows(extra["content_changed"])
    md = [f"# Stage 2 QA, run {a.run_id} ({rep['generated_at'][:19]}Z)", "",
          f"**{'PASS' if passed else 'FAIL'}** -- {sum(c['passed'] for c in checks)}/{len(checks)} checks; "
          f"{len(rows)} predictions; embedding sources {extra['embedding_source']}", "",
          f"Reproducibility: {'PASS' if passed else 'FAIL'} | Current-data validity: {validity['status']}", ""]
    if validity["content_changed_detected"]:
        md += [f"**{validity['content_changed_detected']} article(s) have CHANGED CONTENT since classification. Their labels are NOT valid for the "
               f"current content** (listed in stage2_qa_run{a.run_id}_content_changed.csv); a reproducibility PASS does not mean otherwise.", ""]
    md += ["| check | result | detail |", "|---|---|---|"]
    for c in checks:
        d = {k: v for k, v in c.items() if k not in ("check", "passed")}
        md.append(f"| {c['check']} | {'PASS' if c['passed'] else 'FAIL'} | `{json.dumps(d, default=str)}` |")
    md += ["", f"Validity by state: `{json.dumps(validity['by_validity'])}`; {validity['note']}"]
    base.with_suffix(".md").write_text("\n".join(md) + "\n")
    print("\n".join(md))
    if passed and a.require_valid and validity["unresolved"]:
        return 3
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
