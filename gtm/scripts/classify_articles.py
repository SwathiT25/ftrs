#!/usr/bin/env python3
"""Stage 2: classify a fixed article population with the frozen A0r cascade and append it to tmc.article_label.

  Article -> embedding (stored OpenSearch vector; 8192-token bge-m3 only if missing) -> 5-seed heads ->
  category (argmax) -> topic, domain (parent chain) -> subtopic (argmax among the category's children)

The D00 scope gate is not applied to the rows: every prediction is stored and v_article_scoped derives in_scope
from the active gate. This script only checks that the active gate is the expected one and stamps its version.

Population, one of:
  --before T          the first --n docs, newest first, with ingested_at < T that pass intake (content >= 300 chars,
                      first per content_hash, not already labelled by this model version)
  --population-file F exactly the (source_table, article_id) rows of CSV F, in file order; every key must resolve to
                      one index doc and pass the same intake, otherwise the run aborts (nothing is dropped silently)

All predictions of a run and the run_log 'ok' status are committed in ONE transaction; on failure nothing is
inserted and the run is marked 'failed'. --dry-run does everything except the database writes.
"""

import argparse
import csv
import hashlib
import json
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from psycopg.types.json import Jsonb  # noqa: E402

from config import gates  # noqa: E402
from config.settings import (EMBED_MODEL, FALLBACK_MAX_SEQ, MIN_CONTENT_CHARS, MODEL_VERSION, REPORTS_DIR, ROOT,  # noqa: E402
                             TAXONOMY_VERSION, get_logger, opensearch_settings, resolve_dsn, schema_name)
from tmc import db  # noqa: E402
from tmc.classify import embed  # noqa: E402
from tmc.classify import input_identity as ii  # noqa: E402
from tmc.classify.a0_model import A0Ensemble  # noqa: E402
from tmc.ingest import os_articles  # noqa: E402
from tmc.os_client import make_client  # noqa: E402

log = get_logger("classify")

CODE_FILES = ("tmc/classify/embed.py", "tmc/classify/a0_model.py", "tmc/ingest/os_articles.py",
              "scripts/classify_articles.py", "config/settings.py", "tmc/sql/schema.sql")
COLS = ("source_table", "article_id", "model_version", "url", "content_hash", "published_at", "os_ingested_at",
        "run_id", "category_id", "topic_id", "domain_id", "subtopic_id", "category_confidence", "category_margin",
        "subtopic_confidence", "top3", "head_domain_id", "head_domain_conf", "head_topic_id", "head_topic_conf",
        "head_subtopic_id", "head_subtopic_conf", "embedding_source", "tau_adjusted", "taxonomy_version",
        "gate_version_at_run", "classified_at")


FP_COLS = ("classification_input_hash", "inference_config_id", "embedding_provenance")


def fingerprint_columns_exist(dsn, s):
    """schema v5 adds the fingerprint columns; before the migration labels are written exactly as before"""
    r = db.fetch(dsn, "SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = 'article_label' "
                      "AND column_name = ANY(%s)", (s, list(FP_COLS)))
    return len(r) == len(FP_COLS)


def active_gate(dsn, s):
    rows = db.fetch(dsn, f"""SELECT gate_version, min_confidence, min_margin, excluded_domains
                             FROM {s}.gate_config WHERE is_active""")
    if len(rows) != 1:
        raise RuntimeError(f"expected exactly one active gate, found {len(rows)}")
    g = dict(rows[0], min_confidence=float(rows[0]["min_confidence"]), min_margin=float(rows[0]["min_margin"]))
    if not gates.is_known(g):
        raise RuntimeError(f"active gate {g} is not a registered gate {sorted(gates.KNOWN_GATES)} (config/gates.py); refusing to run")
    return g


def already_labelled(dsn, s):
    return {(r["source_table"], r["article_id"]) for r in db.fetch(
        dsn, f"SELECT source_table, article_id FROM {s}.v_article_label_all WHERE model_version = %s", (MODEL_VERSION,))}


def code_digest():
    return {f: hashlib.sha256((ROOT / f).read_bytes()).hexdigest() for f in CODE_FILES}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--n", type=int, default=1000)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--before", help="ISO timestamp; only docs ingested strictly before it")
    src.add_argument("--population-file", help="CSV with source_table, article_id columns")
    ap.add_argument("--device", default="auto")
    ap.add_argument("--batch", type=int, default=2, help="fallback (8192-token) encoder batch size")
    ap.add_argument("--note", default="")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--collapse-latest-copy", action="store_true",
                    help="--population-file only: like --collapse-identical-copies, and a key whose index copies DIFFER in content "
                         "uses the copy with the latest ingested_at (the current version of the page); the count is recorded")
    ap.add_argument("--collapse-identical-copies", action="store_true",
                    help="--population-file only: accept a key held by several index docs with the same content_hash "
                         "(re-ingested copies) and use the latest copy; differing copies still abort")
    a = ap.parse_args()

    dsn, s = resolve_dsn(), schema_name()
    gate = active_gate(dsn, s)
    model = A0Ensemble()                                   # verifies head/taxonomy checksums first

    cfg = opensearch_settings()
    client = make_client(cfg)
    t0 = time.time()
    if a.population_file:
        pf = Path(a.population_file).resolve()
        with open(pf, newline="") as f:
            keys = [(r["source_table"], int(r["article_id"])) for r in csv.DictReader(f)]
        docs, intake = os_articles.select_population(
            os_articles.fetch_keys(client, cfg["index"], keys, collapse_identical=a.collapse_identical_copies or a.collapse_latest_copy,
                                   collapse_latest=a.collapse_latest_copy), len(keys),
            already_labelled(dsn, s))
        if a.collapse_identical_copies or a.collapse_latest_copy:
            intake["collapsed_identical_index_copies"] = os_articles.fetch_keys.last_collapsed
        if a.collapse_latest_copy:
            intake["collapsed_differing_index_copies"] = os_articles.fetch_keys.last_collapsed_differing
        if len(docs) != len(keys):
            raise RuntimeError(f"population file has {len(keys)} keys but only {len(docs)} pass intake: {intake}")
        population = dict(file=str(pf.relative_to(ROOT)) if pf.is_relative_to(ROOT) else str(pf),
                          file_sha256=hashlib.sha256(pf.read_bytes()).hexdigest(), n=len(keys),
                          order="file order", min_content_chars=MIN_CONTENT_CHARS, dedupe="first per content_hash",
                          skip="already labelled by model_version", index=cfg["index"],
                          identical_index_copies="latest copy used" if (a.collapse_identical_copies or a.collapse_latest_copy) else "abort",
                          differing_index_copies="latest copy used" if a.collapse_latest_copy else "abort")
        manifest = pf.parent / "POPULATION_MANIFEST.json"
        if manifest.is_file():
            population["manifest_sha256"] = hashlib.sha256(manifest.read_bytes()).hexdigest()
    else:
        before = datetime.fromisoformat(a.before).astimezone(timezone.utc).isoformat()
        docs, intake = os_articles.select_population(
            os_articles.iter_before(client, cfg["index"], before), a.n, already_labelled(dsn, s))
        if len(docs) < a.n:
            raise RuntimeError(f"only {len(docs)} docs before {before}; asked for {a.n}")
        population = dict(index=cfg["index"], ingested_before=before, n=a.n, sort=os_articles.SORT,
                          min_content_chars=MIN_CONTENT_CHARS, dedupe="first per content_hash",
                          skip="already labelled by model_version")
    log.info("population %d (intake %s) in %.0fs", len(docs), intake, time.time() - t0)

    try:
        import sentence_transformers
        import torch
        _versions = dict(torch=torch.__version__, st=sentence_transformers.__version__)
    except ImportError:                                            # hosted models (TMC_MODEL_BACKEND=remote)
        from tmc import remote as _r
        _versions = dict(hosted_model_server=_r.info().get("model_version"))
    config = dict(
        model_version=MODEL_VERSION, taxonomy_version=TAXONOMY_VERSION, asset_sha256=model.checksums,
        cascade="category=argmax(cat); topic,domain=parent chain; subtopic=argmax(sub | children of category)",
        tau_adjusted=False, gate=gate,
        embedding=dict(primary="opensearch stored vector, float16 round trip, no re-normalisation",
                       fallback=f"{EMBED_MODEL} dense CLS, L2-normalised, max_seq_length {FALLBACK_MAX_SEQ}, "
                                "text = title.strip() + '\\n' + content.strip()",
                       parity_report="reports/embedding_parity.md"),
        population=population,
        code_sha256=code_digest(), versions=_versions,
        dry_run=a.dry_run)

    run_id = None
    if not a.dry_run:
        with db.connect(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(f"INSERT INTO {s}.run_log (stage, config, note) VALUES ('classify', %s, %s) RETURNING run_id",
                            (Jsonb(config), a.note or None))
                run_id = cur.fetchone()["run_id"]
            conn.commit()
        log.info("run_id %s", run_id)

    try:
        t0 = time.time()
        E, sources = embed.embed_articles(docs, encoder=embed.FallbackEncoder(device=a.device, batch_size=a.batch))
        preds = model.predict(E)
        log.info("embedded+classified %d in %.0fs; sources %s", len(docs), time.time() - t0, Counter(sources))
        now = datetime.now(timezone.utc)
        rows = []
        fp = fingerprint_columns_exist(dsn, s) and not a.dry_run
        spec = ii.inference_spec(model.checksums) if fp else None             # fails closed if the encoder revision cannot be resolved
        for d, src, p in zip(docs, sources, preds):
            r = dict(p, source_table=d["source_table"], article_id=int(d["article_id"]), model_version=MODEL_VERSION,
                     url=d["url"], content_hash=d.get("content_hash"), published_at=d.get("published_at"),
                     os_ingested_at=d.get("ingested_at"), run_id=run_id, embedding_source=src, tau_adjusted=False,
                     taxonomy_version=TAXONOMY_VERSION, gate_version_at_run=gate["gate_version"], classified_at=now)
            r["top3"] = Jsonb(r["top3"])
            if fp:
                r.update(classification_input_hash=ii.classification_input_hash(d.get("title"), d.get("content")),
                         embedding_provenance=Jsonb(ii.provenance(src, doc=d, encoder=spec["encoder"])))
            rows.append(r)
        counts = dict(intake, classified=len(rows), inserted=0 if a.dry_run else len(rows), embedding_source=dict(Counter(sources)),
                      domain=dict(Counter(p["domain_id"] for p in preds)))
        if not a.dry_run:
            with db.connect(dsn) as conn:
                cols = COLS
                if fp:
                    from tmc import resolve
                    cid = resolve.ensure_config(conn, s, spec, decided_by="classify")     # registers the first config; never silently switches
                    for r in rows:
                        r["inference_config_id"] = cid
                    cols = COLS + FP_COLS
                with conn.cursor() as cur:
                    cur.executemany(f"INSERT INTO {s}.article_label ({', '.join(cols)}) "
                                    f"VALUES ({', '.join('%(' + c + ')s' for c in cols)})", rows)
                    cur.execute(f"""UPDATE {s}.run_log SET status = 'ok', finished_at = now(), counts = %s
                                    WHERE run_id = %s""", (Jsonb(counts), run_id))
                conn.commit()
    except Exception as e:
        if run_id is not None:
            with db.connect(dsn) as conn:
                with conn.cursor() as cur:
                    cur.execute(f"""UPDATE {s}.run_log SET status = 'failed', finished_at = now(), note = %s
                                    WHERE run_id = %s""", (f"{type(e).__name__}: {str(e)[:500]}", run_id))
                conn.commit()
        raise

    out = REPORTS_DIR / (f"stage2_run_{run_id}.json" if run_id else "stage2_dry_run.json")
    out.write_text(json.dumps(dict(run_id=run_id, config=config, counts=counts), indent=2, default=str))
    log.info("%s run_id=%s inserted=%d; %s", "DRY RUN" if a.dry_run else "committed", run_id,
             0 if a.dry_run else len(rows), out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
