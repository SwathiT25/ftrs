"""Resolution of changed content: observation (a label became ineligible) -> fresh encode of the CURRENT text -> revision label.

Rules (each is tested):
  * A changed input is ALWAYS encoded fresh (bge-m3, 8192 tokens). The document's stored vector is never reused for it, and cosine
    similarity to the stored vector is never an acceptance rule.
  * Any failure (no text, text below the content floor, input hash that disagrees with the source observation, encoder error,
    non-finite / zero / wrong-shape vector, unresolvable encoder revision) writes NO label for that article. It stays ineligible and
    unresolved. There is no fallback to its old label, and nothing here ever UPDATEs or DELETEs a label.
  * All revision labels of one resolution are inserted in ONE transaction together with their run_log row, so a crash leaves either
    all of them or none, and a retry is idempotent (the revision primary key includes the input hash and the config id).
"""

import json
from datetime import datetime, timezone

import numpy as np
from psycopg.types.json import Jsonb

from config.settings import MIN_CONTENT_CHARS, MODEL_VERSION, TAXONOMY_VERSION, get_logger
from tmc import assets
from tmc.classify import embed
from tmc.classify import input_identity as ii
from tmc.classify.a0_model import A0Ensemble
from tmc.schema_v5 import LEGACY_CONFIG_ID

log = get_logger("resolve")
LABEL_COLS = ("source_table", "article_id", "model_version", "url", "content_hash", "published_at", "os_ingested_at",
              "run_id", "category_id", "topic_id", "domain_id", "subtopic_id", "category_confidence", "category_margin",
              "subtopic_confidence", "top3", "head_domain_id", "head_domain_conf", "head_topic_id", "head_topic_conf",
              "head_subtopic_id", "head_subtopic_conf", "embedding_source", "tau_adjusted", "taxonomy_version",
              "gate_version_at_run", "classified_at")
REVISION_COLS = LABEL_COLS + ("classification_input_hash", "inference_config_id", "embedding_provenance")


def _v(r, key, idx=0):
    return r[key] if isinstance(r, dict) else r[idx]


def ensure_config(conn, schema, spec, decided_by="resolve"):
    """register the current inference configuration. The FIRST config for a model version becomes active (with the legacy
    pseudo-config marked compatible); a DIFFERENT config than the active one is never activated here: that is an explicit decision."""
    cid = ii.inference_config_id(spec)
    with conn.cursor() as cur:
        cur.execute(f"INSERT INTO {schema}.inference_config (config_id, model_version, spec) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                    (cid, spec["model_version"], Jsonb(spec)))
        cur.execute(f"""SELECT config_id FROM {schema}.v_inference_config_current WHERE model_version = %s AND role = 'active'""", (spec["model_version"],))
        active = [_v(r, "config_id") for r in cur.fetchall()]
        if not active:
            cur.execute(f"""INSERT INTO {schema}.inference_config_state (model_version, config_id, role, decided_by, note)
                            VALUES (%s, %s, 'active', %s, 'first configuration for this model version')""", (spec["model_version"], cid, decided_by))
            cur.execute(f"""INSERT INTO {schema}.inference_config (config_id, model_version, spec)
                            VALUES (%s, %s, '{{"kind": "legacy"}}'::jsonb) ON CONFLICT DO NOTHING""", (LEGACY_CONFIG_ID, spec["model_version"]))
            cur.execute(f"""INSERT INTO {schema}.inference_config_state (model_version, config_id, role, decided_by, note)
                            SELECT %s, %s, 'compatible', %s, 'legacy labels' WHERE NOT EXISTS
                            (SELECT 1 FROM {schema}.inference_config_state WHERE model_version = %s AND config_id = %s)""",
                        (spec["model_version"], LEGACY_CONFIG_ID, decided_by, spec["model_version"], LEGACY_CONFIG_ID))
        elif cid not in active:
            raise RuntimeError(f"the current inference configuration {cid[:12]} is not the active one ({active[0][:12]}): activating a "
                               f"different configuration is an explicit decision (scripts/policy_approve.py activate-config)")
    return cid


def current_spec(encoder=None):
    return ii.inference_spec(assets.verify_checksums(), encoder=encoder)


def unresolved_keys(conn, schema, run_ids=None, model_version=MODEL_VERSION):
    """articles with NO eligible current label, grouped by why. Derived from data (the durable queue), never from memory.
    -> dict(reclassifiable=[(st, aid)], blocked={reason: [(st, aid)]})"""
    run_filter = "AND a.run_id = ANY(%(runs)s)" if run_ids else ""
    with conn.cursor() as cur:
        cur.execute(f"""
            SELECT a.source_table, a.article_id,
                   (array_agg(v.validity ORDER BY (v.validity = 'stale') DESC, (v.validity = 'config_stale') DESC))[1] AS why
              FROM (SELECT DISTINCT source_table, article_id, run_id FROM {schema}.v_article_label_all WHERE model_version = %(mv)s) a
              JOIN {schema}.v_article_label_validity v ON v.source_table = a.source_table AND v.article_id = a.article_id
                                                      AND v.model_version = %(mv)s
             WHERE NOT EXISTS (SELECT 1 FROM {schema}.v_article_label_current c
                                WHERE c.source_table = a.source_table AND c.article_id = a.article_id AND c.model_version = %(mv)s)
               AND v.validity IN ('stale', 'config_stale', 'plane_conflict', 'source_missing') {run_filter}
             GROUP BY a.source_table, a.article_id""", dict(mv=model_version, runs=list(run_ids) if run_ids else None))
        rows = [(_v(r, "source_table", 0), _v(r, "article_id", 1), _v(r, "why", 2)) for r in cur.fetchall()]
    out = dict(reclassifiable=[], blocked={})
    for st, aid, why in rows:
        if why in ("stale", "config_stale"):
            out["reclassifiable"].append((st, aid))
        else:
            out["blocked"].setdefault(why, []).append((st, aid))
    return out


def current_docs(client, index, keys, chunk=300):
    """newest index copy of each key, with title and content (only for the keys being resolved)"""
    got = {}
    by_table = {}
    for st, aid in keys:
        by_table.setdefault(st, []).append(str(aid))
    for st, ids in by_table.items():
        for i in range(0, len(ids), chunk):
            hits = client.search(index=index, request_timeout=240, body={
                "size": 3 * len(ids[i:i + chunk]),
                "_source": ["source_table", "article_id", "url", "title", "content", "content_hash", "ingested_at", "published_at",
                            "ingest_version", "embedding_model", "embedding_truncated"],
                "query": {"bool": {"filter": [{"term": {"source_table": st}}, {"terms": {"article_id": ids[i:i + chunk]}}]}}})["hits"]["hits"]
            for h in hits:
                d = h["_source"]
                k = (st, int(d["article_id"]))
                if k not in got or (d.get("ingested_at") or "") > (got[k].get("ingested_at") or ""):
                    got[k] = d
    return got


def _valid_vector(v):
    return v is not None and v.shape == (embed.EMBED_DIM,) and np.isfinite(v).all() and bool(np.any(v))


def prepare_reclassification(conn, schema, keys, client, index, encoder=None, model=None, spec=None, min_chars=MIN_CONTENT_CHARS, log_every=16):
    """Phase 1 of a resolution: read, FRESH-ENCODE and classify the CURRENT text of KEYS. Holds NO open transaction while it encodes
    (the server drops sessions idle in a transaction after 5 minutes; a long encode must never sit inside one) and writes NOTHING.
    -> dict(requested, rows=[(row dict, input_hash)], skipped={why: [keys]}, spec, encode_seconds)"""
    import time
    keys = sorted(set(keys))
    out = dict(requested=len(keys), prepared=[], skipped={}, spec=None, encode_seconds=0.0)

    def skip(k, why):
        out["skipped"].setdefault(why, []).append(k)

    if not keys:
        return out
    spec = spec or current_spec(getattr(encoder, "identity", None))
    out["spec"] = spec
    docs = current_docs(client, index, keys)
    with conn.cursor() as cur:
        cur.execute(f"""SELECT source_table, article_id, classification_input_hash FROM {schema}.v_article_current_input
                         WHERE (source_table, article_id) IN (SELECT * FROM unnest(%s::text[], %s::bigint[]))""",
                    ([k[0] for k in keys], [k[1] for k in keys]))
        obs = {(_v(r, "source_table", 0), _v(r, "article_id", 1)): _v(r, "classification_input_hash", 2) for r in cur.fetchall()}
    conn.rollback()                                                       # no transaction is open from here on
    todo = []
    for k in keys:
        d = docs.get(k)
        if d is None:
            skip(k, "no_document_in_index")
        elif len((d.get("content") or "").strip()) < min_chars:
            skip(k, "content_below_floor")
        elif not d.get("url"):
            skip(k, "no_url")
        else:
            ih = ii.classification_input_hash(d.get("title"), d.get("content"))
            if k in obs and obs[k] is not None and obs[k] != ih:
                skip(k, "index_text_disagrees_with_source_observation")      # a plane conflict: not classified from a doubtful text
            else:
                todo.append((k, d, ih))
    if not todo:
        return out
    enc, stop = encoder, None
    if enc is None:
        import os

        from tmc import gpu_guard
        from tmc import remote as _remote
        if _remote.is_remote():
            device, stop = "remote", None                             # the encoder runs on the model server: no local GPU/CPU guard needed
        else:
            device, stop = gpu_guard.guard_device(os.environ.get("TMC_RESOLVE_DEVICE", "cpu"))   # pre-flight, memory cap, watchdog; may REFUSE (raises)
        enc = embed.FallbackEncoder(device=device, batch_size=2)
        enc.identity = spec["encoder"]
        out["device"] = device
    model = model or A0Ensemble()
    t0 = time.time()
    vectors, srcs = [], []
    try:
        for i in range(0, len(todo), log_every):                          # chunked: progress is visible and a chunk is a bounded unit of work
            if stop is not None and out.get("device") == "cuda":
                from tmc import gpu_guard
                gpu_guard.cool_down(log=log)                              # pause BEFORE the watchdog's 90 C abort would kill the process
            E, s = embed.embed_articles([dict(d, embedding=None) for _, d, _ in todo[i:i + log_every]], encoder=enc)   # embedding=None forces the fresh encode
            vectors += list(E)
            srcs += s
            log.info("fresh-encoded %d/%d articles in %.0fs", min(i + log_every, len(todo)), len(todo), time.time() - t0)
    finally:
        if stop is not None:
            stop.set()
    out["encode_seconds"] = round(time.time() - t0, 1)
    keep = []
    for (k, d, ih), v, src in zip(todo, vectors, srcs):
        if src != embed.SOURCE_FALLBACK or not _valid_vector(v):
            skip(k, "encoder_output_invalid")
        else:
            keep.append((k, d, ih, v))
    if keep:
        preds = model.predict(np.stack([v for *_, v in keep]))
        out["prepared"] = [(k, d, ih, p) for (k, d, ih, _), p in zip(keep, preds)]
    return out


def insert_prepared(conn, schema, prepared, gate_version=None, note="versioned reclassification"):
    """Phase 2: insert the revision labels of a prepared batch in ONE short transaction with their run_log row (caller commits).
    -> dict(run_id, inserted, skipped)"""
    report = dict(requested=prepared["requested"], inserted=0, run_id=None, skipped=prepared["skipped"])
    if not prepared["prepared"]:
        return report
    spec = prepared["spec"]
    cid = ensure_config(conn, schema, spec)
    gate = gate_version or _active_gate(conn, schema)
    now = datetime.now(timezone.utc)
    inserted = 0
    with conn.cursor() as cur:
        cur.execute(f"INSERT INTO {schema}.run_log (stage, config, note) VALUES ('classify', %s, %s) RETURNING run_id",
                    (Jsonb(dict(kind="versioned_reclassification", inference_config_id=cid, spec=spec, requested=prepared["requested"],
                                population=dict(n=len(prepared["prepared"])))), note))
        run_id = _v(cur.fetchone(), "run_id")
        for k, d, ih, p in prepared["prepared"]:
            row = dict(p, source_table=k[0], article_id=k[1], model_version=MODEL_VERSION, url=d["url"], content_hash=d.get("content_hash"),
                       published_at=d.get("published_at"), os_ingested_at=d.get("ingested_at"), run_id=run_id,
                       embedding_source=embed.SOURCE_FALLBACK, tau_adjusted=False, taxonomy_version=TAXONOMY_VERSION,
                       gate_version_at_run=gate, classified_at=now, classification_input_hash=ih, inference_config_id=cid,
                       embedding_provenance=Jsonb(ii.provenance(embed.SOURCE_FALLBACK, doc=d, encoder=spec["encoder"])))
            row["top3"] = Jsonb(row["top3"])
            cur.execute(f"INSERT INTO {schema}.article_label_revision ({', '.join(REVISION_COLS)}) "
                        f"VALUES ({', '.join('%(' + c + ')s' for c in REVISION_COLS)}) ON CONFLICT DO NOTHING", row)
            inserted += cur.rowcount
        cur.execute(f"UPDATE {schema}.run_log SET status = 'ok', finished_at = now(), counts = %s WHERE run_id = %s",
                    (Jsonb(dict(inserted=inserted, skipped={w: len(v) for w, v in prepared["skipped"].items()})), run_id))
    report.update(run_id=run_id, inserted=inserted)
    return report


def reclassify(conn, schema, keys, client, index, encoder=None, gate_version=None, note="versioned reclassification",
               model=None, spec=None, min_chars=MIN_CONTENT_CHARS):
    """both phases in one call (the unit tests and short batches); long batches call the two phases separately so no transaction is open
    during the encode. Fail closed, idempotent, never overwrites history. -> report dict"""
    prepared = prepare_reclassification(conn, schema, keys, client, index, encoder=encoder, model=model, spec=spec, min_chars=min_chars)
    return insert_prepared(conn, schema, prepared, gate_version=gate_version, note=note)


def _active_gate(conn, schema):
    with conn.cursor() as cur:
        cur.execute(f"SELECT gate_version FROM {schema}.gate_config WHERE is_active")
        return _v(cur.fetchone(), "gate_version")


# ---------------------------------------------------------------------------------------------------------------- event refresh keys
META_WMS = ("events_refresh_obs_wm", "events_refresh_plane_wm", "events_refresh_rev_wm")


def _meta(cur, schema, key):
    cur.execute(f"SELECT value FROM {schema}.schema_meta WHERE key = %s", (key,))
    r = cur.fetchone()
    return int(_v(r, "value")) if r else 0


def keys_to_refresh(conn, schema):
    """articles whose ELIGIBILITY may have changed since the last event refresh: a newer source observation, a newer plane-state row,
    or a revision label of a newer run. -> (keys, new watermarks)"""
    with conn.cursor() as cur:
        w_obs, w_pl, w_rev = (_meta(cur, schema, k) for k in META_WMS)
        cur.execute(f"SELECT DISTINCT source_table, article_id FROM {schema}.article_content_version WHERE obs_id > %s", (w_obs,))
        keys = {(_v(r, "source_table", 0), _v(r, "article_id", 1)) for r in cur.fetchall()}
        cur.execute(f"SELECT DISTINCT source_table, article_id FROM {schema}.article_plane_state WHERE plane_id > %s", (w_pl,))
        keys |= {(_v(r, "source_table", 0), _v(r, "article_id", 1)) for r in cur.fetchall()}
        cur.execute(f"SELECT DISTINCT source_table, article_id FROM {schema}.article_label_revision WHERE run_id > %s", (w_rev,))
        keys |= {(_v(r, "source_table", 0), _v(r, "article_id", 1)) for r in cur.fetchall()}
        cur.execute(f"""SELECT coalesce((SELECT max(obs_id) FROM {schema}.article_content_version), 0) AS o,
                               coalesce((SELECT max(plane_id) FROM {schema}.article_plane_state), 0) AS p,
                               coalesce((SELECT max(run_id) FROM {schema}.article_label_revision), 0) AS r""")
        row = cur.fetchone()
        o, p_, r_ = (row["o"], row["p"], row["r"]) if isinstance(row, dict) else tuple(row)
        new = dict(zip(META_WMS, (o, p_, r_)))
    return sorted(keys), new


def save_refresh_wms(conn, schema, wms):
    with conn.cursor() as cur:
        for k, v in wms.items():
            cur.execute(f"""INSERT INTO {schema}.schema_meta (key, value) VALUES (%s, %s)
                            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""", (k, str(int(v))))
