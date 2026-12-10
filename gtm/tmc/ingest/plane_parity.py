"""Plane parity: is OpenSearch still a faithful mirror of the Postgres source rows? (light fields only, never the body)

For every labelled article the OpenSearch newest copy's (content_hash, title) is compared with the Postgres source row's
(body hash, title hash). Outcomes: ok | conflict. A conflict makes the article's labels INELIGIBLE (validity 'plane_conflict'); nothing
here, and no fallback path, ever makes a conflicting label eligible. If the conflict rate exceeds MAX_CONFLICT_RATE the gate FAILS and the
cycle stops: the response to a systematic conflict is never to trust one plane over the other.

State is written append-only (article_plane_state) and only when an article's status changes, so rows stay few.
"""

import json
import time
from datetime import datetime, timezone

from config.inference_compat import ALLOWED_EMBEDDING_MODELS, ALLOWED_INGEST_VERSIONS
from config.settings import get_logger
from tmc.ingest.freshness import source_spec
from tmc.ingest.source_plane import body_hash_sql, title_hash, title_hash_sql

log = get_logger("plane_parity")
CHUNK = 500
MAX_CONFLICT_RATE = 0.001
FIELDS = ["article_id", "source_table", "content_hash", "title", "ingested_at", "ingest_version", "embedding_model", "embedding_truncated"]


def _row(r, key, idx):
    return r[key] if isinstance(r, dict) else r[idx]


def labelled_ids(cur, schema, source_table, mod=None, rem=None):
    """distinct labelled article ids, optionally one slice (article_id % mod = rem) for the rolling daily pass"""
    cond = "AND article_id %% %(mod)s = %(rem)s" if mod else ""
    cur.execute("SELECT to_regclass(%s) IS NOT NULL AS x", (f"{schema}.v_article_label_all",))
    r = cur.fetchone()
    rel = f"{schema}.v_article_label_all" if (r["x"] if isinstance(r, dict) else r[0]) else f"{schema}.article_label"   # before the v5 migration
    cur.execute(f"""SELECT DISTINCT article_id FROM {rel} WHERE source_table = %(st)s {cond} ORDER BY 1""",
                dict(st=source_table, mod=mod, rem=rem))
    return [int(_row(r, "article_id", 0)) for r in cur.fetchall()]


def pg_hashes(cur, spec, ids):
    cur.execute(f"""SELECT s.{spec['id']} AS id, {body_hash_sql('s.' + spec['content'])} AS b, {title_hash_sql('s.' + spec['title'])} AS t
                      FROM {spec['table']} s WHERE s.{spec['id']} = ANY(%s)""", (ids,))
    return {int(_row(r, "id", 0)): (_row(r, "b", 1), _row(r, "t", 2)) for r in cur.fetchall()}


def os_copies(client, index, source_table, ids):
    out = {}
    for i in range(0, len(ids), CHUNK):
        part = [str(x) for x in ids[i:i + CHUNK]]
        hits = client.search(index=index, request_timeout=240, body={
            "size": 3 * len(part), "_source": FIELDS,
            "query": {"bool": {"filter": [{"term": {"source_table": source_table}}, {"terms": {"article_id": part}}]}}})["hits"]["hits"]
        for h in hits:
            d = dict(h["_source"], _index=h.get("_index"))
            out.setdefault(int(d["article_id"]), []).append(d)
    return out


def classify(ids, pg, copies):
    """-> ({id: status dict}, summary)"""
    res, c = {}, dict(compared=0, ok=0, conflict=0, missing_in_os=0, missing_in_pg=0, multi_copy=0, unvalidated_provenance=0,
                      title_conflicts=0, body_conflicts=0)
    for i in ids:
        cp = copies.get(i)
        p = pg.get(i)
        if p is None:
            c["missing_in_pg"] += 1                       # freshness handles it (source_missing); not a plane conflict
            continue
        if not cp:
            c["missing_in_os"] += 1
            continue
        c["multi_copy"] += len(cp) > 1
        d = max(cp, key=lambda x: x.get("ingested_at") or "")                       # newest copy is current
        os_title_hash = title_hash(d.get("title"))
        body_ok, title_ok = d.get("content_hash") == p[0], os_title_hash == p[1]
        c["compared"] += 1
        c["unvalidated_provenance"] += (d.get("ingest_version") not in ALLOWED_INGEST_VERSIONS
                                        or d.get("embedding_model") not in ALLOWED_EMBEDDING_MODELS
                                        or bool(d.get("embedding_truncated")))
        status = "ok" if body_ok and title_ok else "conflict"
        c[status] += 1
        c["body_conflicts"] += not body_ok
        c["title_conflicts"] += not title_ok
        res[i] = dict(status=status, pg_body_hash=p[0], pg_title_hash=p[1], os_content_hash=d.get("content_hash"), os_title_hash=os_title_hash,
                      os_index=d.get("_index"), os_ingested_at=d.get("ingested_at"), os_ingest_version=d.get("ingest_version"))
    return res, c


def current_status(cur, schema, source_table, ids):
    out = {}
    for i in range(0, len(ids), 5000):
        cur.execute(f"""SELECT article_id, status FROM {schema}.v_article_plane_current WHERE source_table = %s AND article_id = ANY(%s)""",
                    (source_table, ids[i:i + 5000]))
        out.update({int(_row(r, "article_id", 0)): _row(r, "status", 1) for r in cur.fetchall()})
    return out


def run_parity(conn, schema, source_table, client, index, spec=None, mod=None, rem=None, checked_at=None, record=True, ids=None):
    """one parity pass (a full pass, or one rolling slice). Writes state rows only for status changes. -> report dict"""
    spec = spec or source_spec(source_table)
    t0 = time.time()
    checked_at = checked_at or datetime.now(timezone.utc)
    conn.rollback()
    with conn.cursor() as cur:
        ids = ids if ids is not None else labelled_ids(cur, schema, source_table, mod, rem)
        pg = {}
        for i in range(0, len(ids), 5000):
            pg.update(pg_hashes(cur, spec, ids[i:i + 5000]))
    conn.rollback()
    copies = os_copies(client, index, source_table, ids)
    res, summary = classify(ids, pg, copies)
    written = 0
    if record:
        with conn.cursor() as cur:
            before = current_status(cur, schema, source_table, list(res))
            for i, r in res.items():
                if r["status"] != before.get(i, "ok"):
                    cur.execute(f"""INSERT INTO {schema}.article_plane_state
                                    (source_table, article_id, status, pg_body_hash, pg_title_hash, os_content_hash, os_title_hash,
                                     os_index, os_ingested_at, os_ingest_version, checked_at)
                                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                                (source_table, i, r["status"], r["pg_body_hash"], r["pg_title_hash"], r["os_content_hash"],
                                 r["os_title_hash"], r["os_index"], r["os_ingested_at"], r["os_ingest_version"], checked_at))
                    written += 1
        conn.commit()
    rate = summary["conflict"] / summary["compared"] if summary["compared"] else 0.0
    return dict(source_table=source_table, ids=len(ids), slice=(mod, rem) if mod else "full", state_rows_written=written,
                conflict_rate=rate, seconds=round(time.time() - t0, 2), **summary)


def conflicted_ids(cur, schema, source_table):
    cur.execute(f"SELECT article_id FROM {schema}.v_article_plane_current WHERE source_table = %s AND status = 'conflict' ORDER BY article_id", (source_table,))
    return [int(_row(r, "article_id", 0)) for r in cur.fetchall()]


def recheck_conflicts(conn, schema, source_table, client, index, spec=None):
    """targeted re-check of the articles currently in conflict. A conflict is usually sync lag (the source row changed after the writer's last
    sync of the index copy); once the index catches up the article flips back to ok and is judged on its hashes again. Conflicts that persist stay
    ineligible. -> dict(checked, still_conflict, cleared)"""
    conn.rollback()
    with conn.cursor() as cur:
        ids = conflicted_ids(cur, schema, source_table)
    conn.rollback()
    if not ids:
        return dict(checked=0, still_conflict=0, cleared=0)
    rep = run_parity(conn, schema, source_table, client, index, spec=spec, ids=ids)
    return dict(checked=len(ids), still_conflict=rep["conflict"], cleared=len(ids) - rep["conflict"])


def gate(report, max_rate=MAX_CONFLICT_RATE):
    """the plane gate. Conflicting labels are ineligible either way; a failing gate additionally stops the cycle."""
    reasons = []
    if report["conflict_rate"] > max_rate:
        reasons.append(f"conflict rate {report['conflict_rate']:.4%} > {max_rate:.2%}")
    if report["compared"] == 0 and report["ids"] > 0:
        reasons.append("no labelled article could be compared")
    return dict(passed=not reasons, reasons=reasons, conflicts=report["conflict"], missing_in_os=report["missing_in_os"],
                missing_in_pg=report["missing_in_pg"])
