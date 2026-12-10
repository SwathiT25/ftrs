"""Freshness: detect source rows that changed, from the SOURCE itself, without trusting any version column.

Change detector
    Per window of WINDOW ids, a sha256 digest of "id:xmin:ctid" over the LABELLED source rows. Every UPDATE of a row gives it a new
    xmin (and a new ctid), whether or not updated_at moved. A window whose digest differs from the stored one is re-hashed on
    CONTENT (body hash, title hash) in the SAME REPEATABLE READ snapshot as the digest. False positives (no-op UPDATE, freezing,
    table rewrite) only cost a re-hash. DELETEs change the digest and become 'source_missing'.

What a hit becomes
    an article_content_version observation (append-only). The current observation of an article is the one with the greatest
    snapshot_xmax, so the view that decides eligibility never depends on commit order. An observation whose hashes differ from
    the label's makes that label ineligible immediately; a reverted source writes a new observation that makes it eligible again.

The digest rows (source_row_digest) are the checkpoint: observations and the digest of a window are written in ONE transaction,
so a checkpoint can never lead its observations.
"""

import hashlib
import json
import time

import psycopg

from config.settings import get, get_logger
from tmc.classify.input_identity import input_hash_sql
from tmc.ingest.source_plane import body_hash_sql, title_hash_sql

log = get_logger("freshness")

WINDOW = 2000
XID_ADVANCE_LIMIT = 1 << 30            # a digest older than this many transactions is not trusted: full re-hash
EMPTY = (0, hashlib.sha256(b"").hexdigest())
DEFAULT_SPECS = {
    "scraped_articles_trusted": dict(table="raw.scraped_articles_trusted", id="id", title="article_title", content="article_content", mutable=True,
                                     version="coalesce({a}.updated_at, {a}.created_at, {a}.scraped_at)"),
    "scraped_articles": dict(table="raw.scraped_articles", id="id", title="article_title", content="article_content", mutable=False,
                             version="{a}.scraped_at"),
}


def source_spec(source_table):
    """spec of the source table; TMC_SOURCE_TABLES (JSON {source_table: {table, ...}}) overrides it, which is how staging
    points the code at throwaway copies instead of raw.*"""
    spec = dict(DEFAULT_SPECS[source_table])
    raw = get("TMC_SOURCE_TABLES")
    if raw:
        spec.update(json.loads(raw).get(source_table, {}))
    return spec


def id_filter(col, windows):
    """ (col BETWEEN a AND b OR ...) : lets the primary-key index be used, unlike (col / 2000) = ANY(...) """
    if windows is None:
        return "TRUE"
    return "(" + " OR ".join(f"{col} BETWEEN {int(w) * WINDOW} AND {int(w) * WINDOW + WINDOW - 1}" for w in windows) + ")" if windows else "FALSE"


def snapshot_info(cur):
    cur.execute("SELECT pg_current_snapshot()::text AS s, pg_snapshot_xmax(pg_current_snapshot())::text AS x")
    r = cur.fetchone()
    s, x = (r["s"], r["x"]) if isinstance(r, dict) else (r[0], r[1])
    return s, int(x)


def _row(r, key, idx):
    return r[key] if isinstance(r, dict) else r[idx]


def labelled_sql(schema, source_table_param="%(st)s", id_expr="s.id"):
    return (f"(EXISTS (SELECT 1 FROM {schema}.article_label b WHERE b.source_table = {source_table_param} AND b.article_id = {id_expr}) "
            f"OR EXISTS (SELECT 1 FROM {schema}.article_label_revision r WHERE r.source_table = {source_table_param} AND r.article_id = {id_expr}))")


def window_digests(cur, schema, source_table, spec, windows=None):
    """{window_id: (n_rows, digest)} over the labelled source rows (heap-header read only; no content is read)"""
    where = "AND " + id_filter("s." + spec["id"], windows) if windows is not None else ""
    cur.execute(f"""SELECT (s.{spec['id']} / {WINDOW}) AS w, count(*) AS n,
                           encode(sha256(convert_to(string_agg(s.{spec['id']}::text || ':' || s.xmin::text || ':' || s.ctid::text, '|'
                                                               ORDER BY s.{spec['id']}), 'UTF8')), 'hex') AS d
                      FROM {spec['table']} s
                     WHERE {labelled_sql(schema, id_expr='s.' + spec['id'])} {where}
                     GROUP BY 1""", dict(st=source_table))
    return {int(_row(r, "w", 0)): (int(_row(r, "n", 1)), _row(r, "d", 2)) for r in cur.fetchall()}


def stored_digests(cur, schema, source_table):
    cur.execute(f"SELECT window_id, n_rows, digest, snapshot_xmax FROM {schema}.source_row_digest WHERE source_table = %s", (source_table,))
    return {int(_row(r, "window_id", 0)): (int(_row(r, "n_rows", 1)), _row(r, "digest", 2), int(_row(r, "snapshot_xmax", 3)))
            for r in cur.fetchall()}


def candidate_windows(cur, schema, source_table, spec):
    """windows to re-verify: digest differs, window is new or vanished, or the stored digest is older than the xid guard.
    -> (candidates, now_digests, info)"""
    snap, xmax = snapshot_info(cur)
    now = window_digests(cur, schema, source_table, spec)
    old = stored_digests(cur, schema, source_table)
    stale_guard = [w for w, (_, _, x) in old.items() if xmax - x >= XID_ADVANCE_LIMIT]
    cand = sorted(w for w in (set(now) | set(old)) if not (w in old and old[w][:2] == now.get(w, EMPTY) and w not in stale_guard))
    return cand, now, dict(snapshot=snap, snapshot_xmax=xmax, windows_now=len(now), windows_stored=len(old),
                           xid_guard_forced=len(stale_guard), candidates=len(cand))


def _observe_sql(schema, spec, source_table, W):
    src_cols = (f"s.{spec['id']} AS id, {body_hash_sql('s.' + spec['content'])} AS body_hash, "
                f"{title_hash_sql('s.' + spec['title'])} AS title_hash, {input_hash_sql('s.' + spec['title'], 's.' + spec['content'])} AS input_hash, "
                f"{spec['version'].format(a='s')} AS src_version, "
                f"s.xmin::text AS xm, s.ctid::text AS ct")
    return f"""
WITH src AS (
    SELECT {src_cols} FROM {spec['table']} s
     WHERE {id_filter('s.' + spec['id'], W)} AND {labelled_sql(schema, id_expr='s.' + spec['id'])}),
lab AS (
    SELECT DISTINCT ON (article_id) article_id, content_hash, classification_input_hash
      FROM {schema}.v_article_label_all WHERE source_table = %(st)s AND {id_filter('article_id', W)}
     ORDER BY article_id, classified_at DESC),
cur AS (
    SELECT * FROM {schema}.v_article_current_input WHERE source_table = %(st)s AND {id_filter('article_id', W)})
INSERT INTO {schema}.article_content_version
    (source_table, article_id, state, body_hash, title_hash, classification_input_hash, src_version, src_xmin, src_ctid,
     snapshot, snapshot_xmax, source, observed_by_run)
SELECT %(st)s, src.id, 'present', src.body_hash, src.title_hash, src.input_hash, src.src_version, src.xm, src.ct,
       %(snap)s, %(xmax)s, %(source)s, %(run)s
  FROM src JOIN lab ON lab.article_id = src.id LEFT JOIN cur ON cur.article_id = src.id
 WHERE cur.state = 'source_missing'
    OR src.body_hash IS DISTINCT FROM coalesce(cur.body_hash, lab.content_hash)
    OR (coalesce(cur.classification_input_hash, lab.classification_input_hash) IS NOT NULL
        AND src.input_hash IS DISTINCT FROM coalesce(cur.classification_input_hash, lab.classification_input_hash))
ON CONFLICT DO NOTHING
RETURNING article_id"""


def _missing_sql(schema, spec, source_table, W):
    return f"""
INSERT INTO {schema}.article_content_version (source_table, article_id, state, snapshot, snapshot_xmax, source, observed_by_run)
SELECT %(st)s, l.article_id, 'source_missing', %(snap)s, %(xmax)s, %(source)s, %(run)s
  FROM (SELECT DISTINCT article_id FROM {schema}.v_article_label_all
         WHERE source_table = %(st)s AND {id_filter('article_id', W)}) l
  LEFT JOIN {spec['table']} s ON s.{spec['id']} = l.article_id
  LEFT JOIN {schema}.v_article_current_input cur ON cur.source_table = %(st)s AND cur.article_id = l.article_id
 WHERE s.{spec['id']} IS NULL AND cur.state IS DISTINCT FROM 'source_missing'
ON CONFLICT DO NOTHING
RETURNING article_id"""


def verify_in_txn(cur, schema, source_table, spec, windows, snap, xmax, run_id=None, source="source_plane"):
    """verify WINDOWS inside the caller's REPEATABLE READ transaction (digests and content come from that one snapshot);
    observations and the window digests are written in the same transaction. -> counts"""
    now = window_digests(cur, schema, source_table, spec, windows)
    old = stored_digests(cur, schema, source_table)
    changed = [w for w in windows if w not in old or old[w][:2] != now.get(w, EMPTY) or xmax - old[w][2] >= XID_ADVANCE_LIMIT]
    params = dict(st=source_table, snap=snap, xmax=xmax, source=source, run=run_id)
    present = missing = 0
    if changed:
        cur.execute(_observe_sql(schema, spec, source_table, changed), params)
        present = len(cur.fetchall())
        cur.execute(_missing_sql(schema, spec, source_table, changed), params)
        missing = len(cur.fetchall())
    for w in windows:                                            # checkpoint: same transaction as the observations
        n, d = now.get(w, EMPTY)
        cur.execute(f"""INSERT INTO {schema}.source_row_digest (source_table, window_id, n_rows, digest, snapshot, snapshot_xmax)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        ON CONFLICT (source_table, window_id) DO UPDATE
                           SET n_rows = EXCLUDED.n_rows, digest = EXCLUDED.digest, snapshot = EXCLUDED.snapshot,
                               snapshot_xmax = EXCLUDED.snapshot_xmax, verified_at = now(),
                               attempt = {schema}.source_row_digest.attempt + 1
                         WHERE {schema}.source_row_digest.snapshot_xmax <= EXCLUDED.snapshot_xmax""",
                    (source_table, w, n, d, snap, xmax))
    return dict(windows=len(windows), windows_changed=len(changed), present_observations=present, missing_observations=missing,
                snapshot_xmax=xmax)


def verify_batch(conn, schema, source_table, spec, windows, run_id=None, source="source_plane"):
    """one consistent snapshot per batch. The caller must not have an open transaction on conn."""
    conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
    try:
        with conn.cursor() as cur:
            snap, xmax = snapshot_info(cur)
            r = verify_in_txn(cur, schema, source_table, spec, windows, snap, xmax, run_id=run_id, source=source)
        conn.commit()
        return r
    except Exception:
        conn.rollback()
        raise


def table_counters(cur, spec):
    """n_tup_upd / n_tup_del of the source table (pg_stat_user_tables): the cheap immutability signal for insert-only tables"""
    schema_, _, rel = spec["table"].partition(".")
    cur.execute("SELECT n_tup_ins, n_tup_upd, n_tup_del FROM pg_stat_user_tables WHERE schemaname = %s AND relname = %s", (schema_, rel))
    r = cur.fetchone()
    if r is None:
        return None
    return dict(ins=int(_row(r, "n_tup_ins", 0)), upd=int(_row(r, "n_tup_upd", 1)), dele=int(_row(r, "n_tup_del", 2)))


def _counters_key(source_table):
    return f"src_counters:{source_table}"


def stored_counters(cur, schema, source_table):
    cur.execute(f"SELECT value FROM {schema}.schema_meta WHERE key = %s", (_counters_key(source_table),))
    r = cur.fetchone()
    return json.loads(_row(r, "value", 0)) if r else None


def save_counters(cur, schema, source_table, counters):
    cur.execute(f"""INSERT INTO {schema}.schema_meta (key, value) VALUES (%s, %s)
                    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""",
                (_counters_key(source_table), json.dumps(counters)))


def reconcile(conn, schema, source_table, spec=None, run_id=None, batch=10, source="source_plane", full=False):
    """One freshness pass. Cheap global digest read to pick candidate windows, then re-verification in batches (each batch is
    its own consistent snapshot). full=True re-hashes every window (the fallback and the audit)."""
    spec = spec or source_spec(source_table)
    t0 = time.time()
    conn.rollback()
    conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
    with conn.cursor() as cur:
        if not spec.get("mutable", True) and not full:           # insert-only table: validity from immutability, asserted not assumed
            ctr, old_ctr, have = table_counters(cur, spec), stored_counters(cur, schema, source_table), stored_digests(cur, schema, source_table)
            if ctr and old_ctr and have and ctr["upd"] == old_ctr["upd"] and ctr["dele"] == old_ctr["dele"] and ctr["upd"] == 0 and ctr["dele"] == 0:
                conn.rollback()
                return dict(skipped="immutable_unchanged", counters=ctr, seconds=round(time.time() - t0, 2), windows_verified=0,
                            windows_changed=0, present_observations=0, missing_observations=0, full=False)
        cand, now, info = candidate_windows(cur, schema, source_table, spec)
        ctr_now = table_counters(cur, spec)
    conn.rollback()
    if full:
        cand = sorted(set(cand) | set(now) | set(stored_digests_keys(conn, schema, source_table)))
        conn.rollback()
    totals = dict(windows_verified=0, windows_changed=0, present_observations=0, missing_observations=0)
    for i in range(0, len(cand), batch):
        r = verify_batch(conn, schema, source_table, spec, cand[i:i + batch], run_id=run_id, source=source)
        totals["windows_verified"] += r["windows"]
        totals["windows_changed"] += r["windows_changed"]
        totals["present_observations"] += r["present_observations"]
        totals["missing_observations"] += r["missing_observations"]
    if not spec.get("mutable", True) and ctr_now:
        with conn.cursor() as cur:
            save_counters(cur, schema, source_table, ctr_now)
        conn.commit()
    return dict(info, **totals, seconds=round(time.time() - t0, 2), full=full)


def stored_digests_keys(conn, schema, source_table):
    with conn.cursor() as cur:
        return list(stored_digests(cur, schema, source_table))
