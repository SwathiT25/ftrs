"""Versioned publication protocol: what "valid at publication" means, and why a source update during publication is never unaccounted.

Source writers cannot be blocked (this pipeline has read-only grants on raw.*), so strict real-time validity is impossible.
What IS guaranteed is a precise statement about a published version V:

  * V carries the Postgres snapshot S1 (pg_current_snapshot()) that the final recheck AND the swap were done under. The recheck
    and the swap are ONE REPEATABLE READ transaction, so there is no gap between "last look at the source" and "publish".
  * Every article eligible in V had, as of S1, a label whose input matches its source row, or the article is in the accounted set
    C (changed between build start and S1; recorded in publication_change(phase='during_build'), observed in the same
    transaction so the old label is ineligible from the moment V is visible).
  * A source update committed AFTER S1 is outside V's claim, and is accounted for by comparing the live source with V's recorded
    digest vector D1 immediately after commit (account_post_publish, phase='post_publish') and by every later freshness pass.
    Exposure is therefore bounded by (S1, next verification], never unbounded and never silent.

begin_build() freshens the sources, then records snapshot S0 and the digest vector D0. publish() recomputes the digests under S1,
re-hashes only the windows that changed, observes them, enforces a budget on |C|, swaps, records V, and commits atomically.
"""

import hashlib
import json
import math

import psycopg

from config.settings import advisory_lock, get_logger
from tmc.ingest import freshness as fr

log = get_logger("publication")

PUB_LOCK = (7411, 3)
MIN_BUDGET = 50
BUDGET_FRACTION = 0.00005            # 0.005% of the eligible labels


class PublicationBlocked(RuntimeError):
    def __init__(self, n_changed, budget, changed):
        super().__init__(f"{n_changed} articles changed during the build, over the budget of {budget}; not publishing")
        self.n_changed, self.budget, self.changed = n_changed, budget, changed


def _val(r, key, idx=0):
    return r[key] if isinstance(r, dict) else r[idx]


def eligible_estimate(cur, schema):
    cur.execute(f"""SELECT (SELECT reltuples::bigint FROM pg_class WHERE oid = '{schema}.article_label'::regclass)
                         + (SELECT reltuples::bigint FROM pg_class WHERE oid = '{schema}.article_label_revision'::regclass) AS n""")
    return max(int(_val(cur.fetchone(), "n")), 0)


def budget_for(cur, schema, minimum=MIN_BUDGET, fraction=BUDGET_FRACTION):
    return max(minimum, math.ceil(fraction * eligible_estimate(cur, schema)))


def _vector_hash(vec):
    return hashlib.sha256(json.dumps(vec, sort_keys=True).encode()).hexdigest()


def digest_vector(cur, schema, source_tables, specs):
    """{source_table: {"windows": {window: [n, digest]}, "counters": {...}|None}} under the caller's snapshot"""
    out = {}
    for t in source_tables:
        spec = specs[t]
        if spec.get("mutable", True):
            out[t] = dict(windows={str(w): list(v) for w, v in fr.window_digests(cur, schema, t, spec).items()}, counters=None)
        else:
            out[t] = dict(windows=None, counters=fr.table_counters(cur, spec))
    return out


def _max_obs(cur, schema):
    cur.execute(f"SELECT coalesce(max(obs_id), 0) AS m FROM {schema}.article_content_version")
    return int(_val(cur.fetchone(), "m"))


def begin_build(conn, schema, build_id, source_tables, specs=None, run_id=None):
    """freshen every source, then record the build's starting point (S0, D0, observation watermark)"""
    specs = specs or {t: fr.source_spec(t) for t in source_tables}
    for t in source_tables:
        fr.reconcile(conn, schema, t, spec=specs[t], run_id=run_id, source="build_start")
    conn.rollback()
    conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
    try:
        with conn.cursor() as cur:
            snap, xmax = fr.snapshot_info(cur)
            d0 = digest_vector(cur, schema, source_tables, specs)
            wm = _max_obs(cur, schema)
            cur.execute(f"""INSERT INTO {schema}.publication_version (build_id, status, snapshot, snapshot_xmax, digest_vector_hash, detail)
                            VALUES (%s, 'building', %s, %s, %s, %s::jsonb) RETURNING version_id""",
                        (build_id, snap, xmax, _vector_hash(d0), json.dumps(dict(digests=d0, obs_watermark=wm, tables=list(source_tables)))))
            vid = _val(cur.fetchone(), "version_id")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return dict(version_id=vid, snapshot=snap, snapshot_xmax=xmax, digests=d0, obs_watermark=wm, tables=list(source_tables), specs=specs)


def _acquire_lock(dsn):
    lk = psycopg.connect(dsn, autocommit=True)
    with lk.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(%s, %s)", advisory_lock(3))
        if not cur.fetchone()[0]:
            lk.close()
            raise RuntimeError("another publication is in progress (advisory lock 7411/3 held)")
    return lk


def publish(conn, schema, build_id, begin, swap_fn, dsn=None, budget=None, hooks=None, post_verify=True):
    """the publication transaction. swap_fn(conn) must do the atomic swap using conn (it runs inside T_pub).
    hooks: {name: callable} for fault injection at 'before_d1', 'after_d1', 'before_swap', 'before_commit', 'after_commit', 'after_post'.
    -> dict(version_id, snapshot_xmax, changed_during_build, post_publish_changes, budget). Raises PublicationBlocked (nothing published)."""
    hooks = hooks or {}

    def hook(name):
        if name in hooks:
            hooks[name]()

    tables, specs, d0, wm = begin["tables"], begin["specs"], begin["digests"], begin["obs_watermark"]
    lk = _acquire_lock(dsn) if dsn else None
    try:
        conn.rollback()
        conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        try:
            with conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '15s'")
                s1, x1 = fr.snapshot_info(cur)                      # S1: the snapshot of the recheck AND the swap
                hook("before_d1")
                d1 = digest_vector(cur, schema, tables, specs)
                hook("after_d1")
                for t in tables:
                    spec = specs[t]
                    if spec.get("mutable", True):
                        old = d0[t]["windows"] or {}
                        new = d1[t]["windows"] or {}
                        changed = sorted(int(w) for w in set(old) | set(new) if old.get(w) != new.get(w))
                    else:
                        ctr0, ctr1 = d0[t]["counters"], d1[t]["counters"]
                        same = ctr0 and ctr1 and ctr0["upd"] == ctr1["upd"] and ctr0["dele"] == ctr1["dele"]
                        changed = [] if same else sorted(fr.window_digests(cur, schema, t, spec))
                    if changed:
                        fr.verify_in_txn(cur, schema, t, spec, changed, s1, x1, source="publication")
                cur.execute(f"""SELECT DISTINCT source_table, article_id FROM {schema}.article_content_version
                                 WHERE obs_id > %s AND source_table = ANY(%s)""", (wm, list(tables)))
                changed_articles = [(_val(r, "source_table", 0), _val(r, "article_id", 1)) for r in cur.fetchall()]
                bud = budget if budget is not None else budget_for(cur, schema)
                if len(changed_articles) > bud:
                    raise PublicationBlocked(len(changed_articles), bud, changed_articles)
                hook("before_swap")
                swap_fn(conn)
                cur.execute(f"""INSERT INTO {schema}.publication_version
                                (build_id, status, snapshot, snapshot_xmax, digest_vector_hash, n_eligible, n_changed_during_build, budget, detail)
                                VALUES (%s, 'published', %s, %s, %s, %s, %s, %s, %s::jsonb) RETURNING version_id""",
                            (build_id, s1, x1, _vector_hash(d1), eligible_estimate(cur, schema), len(changed_articles), bud,
                             json.dumps(dict(digests=d1, begin_version_id=begin["version_id"]))))
                vid = _val(cur.fetchone(), "version_id")
                for st, aid in changed_articles:
                    cur.execute(f"""INSERT INTO {schema}.publication_change (version_id, phase, source_table, article_id)
                                    VALUES (%s, 'during_build', %s, %s)""", (vid, st, aid))
                hook("before_commit")
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    finally:
        if lk is not None:
            lk.close()
    hook("after_commit")
    post = account_post_publish(conn, schema, vid, tables, specs) if post_verify else []
    hook("after_post")
    return dict(version_id=vid, snapshot_xmax=x1, changed_during_build=changed_articles, post_publish_changes=post, budget=bud)


def account_post_publish(conn, schema, version_id, tables=None, specs=None):
    """compare the LIVE source with the digest vector D1 recorded for version V (and freshen): every article whose source changed
    after V's snapshot gets an observation (its old label becomes ineligible) and a publication_change(phase='post_publish') row.
    Idempotent. -> [(source_table, article_id)]"""
    conn.rollback()
    with conn.cursor() as cur:
        cur.execute(f"SELECT snapshot_xmax, detail FROM {schema}.publication_version WHERE version_id = %s", (version_id,))
        row = cur.fetchone()
    x1, detail = int(_val(row, "snapshot_xmax", 0)), _val(row, "detail", 1)
    detail = detail if isinstance(detail, dict) else json.loads(detail)
    tables = tables or list(detail["digests"])
    specs = specs or {t: fr.source_spec(t) for t in tables}
    for t in tables:
        fr.reconcile(conn, schema, t, spec=specs[t], source="post_publish")
    conn.rollback()
    with conn.cursor() as cur:
        cur.execute(f"""SELECT DISTINCT o.source_table, o.article_id FROM {schema}.article_content_version o
                         WHERE o.snapshot_xmax > %s AND o.source_table = ANY(%s)""", (x1, list(tables)))
        after = [(_val(r, "source_table", 0), _val(r, "article_id", 1)) for r in cur.fetchall()]
        for st, aid in after:
            cur.execute(f"""INSERT INTO {schema}.publication_change (version_id, phase, source_table, article_id)
                            SELECT %s, 'post_publish', %s, %s
                             WHERE NOT EXISTS (SELECT 1 FROM {schema}.publication_change c WHERE c.version_id = %s AND c.phase = 'post_publish'
                                                  AND c.source_table = %s AND c.article_id = %s)""", (version_id, st, aid, version_id, st, aid))
    conn.commit()
    return after
