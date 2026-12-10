"""Stage 3b: article labels -> one taxonomy label per GDELT event (tmc.event_label).

Rule (PIPELINE.md stage 4): confidence-weighted vote over the event's IN-SCOPE articles under the active gate
(v_article_scoped). Each in-scope article adds its category_confidence to its category; the winner is the category
with the largest weight (ties: more articles, then the smaller category id). topic/domain = the winner's parents.
  n_articles      classified articles linked to the event (any scope)
  n_in_scope      of those, in scope under the gate
  agreement_share winner weight / total in-scope weight
  label_entropy   Shannon entropy (nats) of the in-scope category weight shares
first_labelled_at = the earliest classified_at (processing time, UTC) among the event's in-scope articles: deterministic
from immutable article labels, set when the row is first inserted and NEVER updated by later re-votes.
Events whose linked articles are all out of scope get NO row (they carry no label and are excluded from metrics).
Rows are keyed by (globaleventid, model_version, gate_version) and recomputed from ALL mapped articles of the event,
so a later run that adds articles to an event updates its label.
"""

import math
from collections import defaultdict

from config.settings import MODEL_VERSION

UPSERT_SQL = """
WITH ev AS (
    SELECT DISTINCT m.globaleventid
      FROM {s}.article_event_map m JOIN {s}.v_article_label_all l USING (source_table, article_id)
     WHERE l.run_id = ANY(%(runs)s) AND l.model_version = %(mv)s
), arts AS (
    SELECT m.globaleventid, v.source_table, v.article_id, v.category_id, v.category_confidence::float8 AS w, v.in_scope, v.gate_version, v.classified_at
      FROM {s}.article_event_map m
      JOIN ev USING (globaleventid)
      JOIN {s}.v_article_scoped v ON v.source_table = m.source_table AND v.article_id = m.article_id AND v.model_version = %(mv)s
), tot AS (
    SELECT globaleventid, max(gate_version) AS gate_version, count(*) AS n_articles,
           count(*) FILTER (WHERE in_scope) AS n_in_scope, sum(w) FILTER (WHERE in_scope) AS wsum,
           min(classified_at) FILTER (WHERE in_scope) AS first_labelled_at
      FROM arts GROUP BY 1
), cat AS (
    SELECT globaleventid, category_id, sum(w) AS cw, count(*) AS cn FROM arts WHERE in_scope GROUP BY 1, 2
), win AS (
    SELECT DISTINCT ON (globaleventid) globaleventid, category_id, cw
      FROM cat ORDER BY globaleventid, cw DESC, cn DESC, category_id
), ent AS (
    SELECT c.globaleventid, -sum((c.cw / t.wsum) * ln(c.cw / t.wsum)) AS h
      FROM cat c JOIN tot t USING (globaleventid) WHERE t.wsum > 0 GROUP BY 1
)
INSERT INTO {s}.event_label (globaleventid, model_version, gate_version, category_id, topic_id, domain_id,
                             n_articles, n_in_scope, agreement_share, label_entropy, first_labelled_at)
SELECT w.globaleventid, %(mv)s, t.gate_version, w.category_id, left(w.category_id, 7), left(w.category_id, 3),
       t.n_articles, t.n_in_scope, (w.cw / t.wsum)::real, greatest(coalesce(e.h, 0), 0)::real, t.first_labelled_at
  FROM win w JOIN tot t USING (globaleventid) LEFT JOIN ent e USING (globaleventid)
 WHERE t.wsum > 0
ON CONFLICT (globaleventid, model_version, gate_version) DO UPDATE
   SET category_id = EXCLUDED.category_id, topic_id = EXCLUDED.topic_id, domain_id = EXCLUDED.domain_id,
       n_articles = EXCLUDED.n_articles, n_in_scope = EXCLUDED.n_in_scope,
       agreement_share = EXCLUDED.agreement_share, label_entropy = EXCLUDED.label_entropy, computed_at = now()
"""

TOUCHED_SQL = """
SELECT count(DISTINCT m.globaleventid) AS events_touched
  FROM {s}.article_event_map m JOIN {s}.v_article_label_all l USING (source_table, article_id)
 WHERE l.run_id = ANY(%(runs)s) AND l.model_version = %(mv)s
"""


def upsert(conn, schema, run_ids, model_version=MODEL_VERSION):
    """Recompute the labels of every event linked to an article of run_ids (caller commits). -> rows upserted"""
    with conn.cursor() as cur:
        cur.execute(UPSERT_SQL.format(s=schema), dict(runs=list(run_ids), mv=model_version))
        return cur.rowcount


def vote(articles):
    """Pure-Python reference of UPSERT_SQL for one event. articles: [(category_id, confidence, in_scope)].
    -> dict(category_id, topic_id, domain_id, n_articles, n_in_scope, agreement_share, label_entropy) or None"""
    w, n = defaultdict(float), defaultdict(int)
    for c, conf, ins in articles:
        if ins:
            w[c] += conf
            n[c] += 1
    tot = sum(w.values())
    if not w or tot <= 0:
        return None
    best = sorted(w, key=lambda c: (-w[c], -n[c], c))[0]
    h = -sum((x / tot) * math.log(x / tot) for x in w.values() if x > 0)
    return dict(category_id=best, topic_id=best[:7], domain_id=best[:3], n_articles=len(articles), n_in_scope=sum(n.values()),
                agreement_share=w[best] / tot, label_entropy=max(h, 0.0))


def first_labelled_at(articles):
    """Pure reference of the first_labelled_at rule. articles: [(in_scope, classified_at)] -> the earliest classified_at of the
    in-scope articles, or None when the event has no in-scope article (such an event gets no label row at all)."""
    times = [t for ins, t in articles if ins and t is not None]
    return min(times) if times else None


# ---------------------------------------------------------------------------------------------------------------------------
# Refresh for articles whose ELIGIBILITY changed (a stale label left v_article_scoped, a revision label took over, a plane conflict
# was recorded ...). Same vote as UPSERT_SQL, but the events are chosen by article key instead of by classify run, and an event whose
# eligible in-scope articles are all gone loses its label row (event_label is a derived table, so deleting its rows is allowed).
EV_BY_RUN = """WITH ev AS (
    SELECT DISTINCT m.globaleventid
      FROM {s}.article_event_map m JOIN {s}.v_article_label_all l USING (source_table, article_id)
     WHERE l.run_id = ANY(%(runs)s) AND l.model_version = %(mv)s
), arts AS ("""
EV_BY_KEY = """WITH ev AS (
    SELECT DISTINCT m.globaleventid
      FROM {s}.article_event_map m
      JOIN unnest(%(st)s::text[], %(aid)s::bigint[]) AS k(source_table, article_id) USING (source_table, article_id)
), arts AS ("""
assert EV_BY_RUN.split("\n")[1] in UPSERT_SQL, "aggregate.UPSERT_SQL changed; update EV_BY_RUN"
UPSERT_BY_KEY_SQL = UPSERT_SQL.replace(UPSERT_SQL[UPSERT_SQL.index("WITH ev AS ("):UPSERT_SQL.index("), arts AS (") + len("), arts AS (")], EV_BY_KEY, 1)

# Set-based and bounded to the TOUCHED events: the eligibility view is evaluated ONCE (MATERIALIZED), not once per event_label row. (The first
# version probed it per event in a correlated NOT EXISTS: about 1-2 s per event at production scale, i.e. hours for a recovery.)
TOUCHED_BY_KEY = """touched AS (
    SELECT DISTINCT m.globaleventid FROM {s}.article_event_map m
      JOIN unnest(%(st)s::text[], %(aid)s::bigint[]) AS k(source_table, article_id) USING (source_table, article_id)
), supported AS MATERIALIZED (
    SELECT DISTINCT m.globaleventid FROM {s}.article_event_map m
      JOIN touched t ON t.globaleventid = m.globaleventid
      JOIN {s}.v_article_scoped v ON v.source_table = m.source_table AND v.article_id = m.article_id AND v.model_version = %(mv)s
     WHERE v.in_scope
)"""
DELETE_UNSUPPORTED_SQL = "WITH " + TOUCHED_BY_KEY + """
DELETE FROM {s}.event_label e USING touched t
 WHERE e.model_version = %(mv)s AND e.gate_version = (SELECT gate_version FROM {s}.gate_config WHERE is_active) AND e.globaleventid = t.globaleventid
   AND NOT EXISTS (SELECT 1 FROM supported u WHERE u.globaleventid = e.globaleventid)
"""
UNSUPPORTED_FOR_KEYS_SQL = "WITH " + TOUCHED_BY_KEY + """
SELECT count(*) AS n FROM {s}.event_label e JOIN touched t ON t.globaleventid = e.globaleventid
 WHERE e.model_version = %(mv)s AND e.gate_version = (SELECT gate_version FROM {s}.gate_config WHERE is_active) AND NOT EXISTS (SELECT 1 FROM supported u WHERE u.globaleventid = e.globaleventid)
"""

# Set-based: ONE pass over the eligible in-scope labels, joined once to the event links, anti-joined to event_label. (The first version probed
# the eligibility view once per event: correlated, hours at production scale. This is a hash join.)
UNSUPPORTED_SQL = """
WITH supported AS (
    SELECT DISTINCT m.globaleventid
      FROM {s}.v_article_scoped v
      JOIN {s}.article_event_map m ON m.source_table = v.source_table AND m.article_id = v.article_id
     WHERE v.in_scope AND v.model_version = %(mv)s)
SELECT count(*) AS n FROM {s}.event_label e
 WHERE e.model_version = %(mv)s AND e.gate_version = (SELECT gate_version FROM {s}.gate_config WHERE is_active)
   AND NOT EXISTS (SELECT 1 FROM supported s WHERE s.globaleventid = e.globaleventid)
"""


def refresh_for_articles(conn, schema, keys, model_version=MODEL_VERSION):
    """Recompute (and where nothing eligible remains, delete) the labels of every event linked to one of KEYS [(source_table, article_id)].
    Caller commits. -> dict(events_touched, upserted, deleted)"""
    keys = sorted(set(keys))
    p = dict(st=[k[0] for k in keys], aid=[k[1] for k in keys], mv=model_version)
    with conn.cursor() as cur:
        cur.execute(f"""SELECT count(DISTINCT m.globaleventid) AS n FROM {schema}.article_event_map m
                          JOIN unnest(%(st)s::text[], %(aid)s::bigint[]) AS k(source_table, article_id) USING (source_table, article_id)""", p)
        r = cur.fetchone()
        touched = r["n"] if isinstance(r, dict) else r[0]
        cur.execute(UPSERT_BY_KEY_SQL.format(s=schema), p)
        upserted = cur.rowcount
        cur.execute(DELETE_UNSUPPORTED_SQL.format(s=schema), p)
        deleted = cur.rowcount
    return dict(events_touched=touched, upserted=upserted, deleted=deleted)


def unsupported_event_labels(conn, schema, model_version=MODEL_VERSION):
    """event_label rows with no eligible in-scope article behind them (must be 0 after a refresh)"""
    with conn.cursor() as cur:
        cur.execute(UNSUPPORTED_SQL.format(s=schema), dict(mv=model_version))
        r = cur.fetchone()
    return r["n"] if isinstance(r, dict) else r[0]


def parity_sample(conn, schema, run_ids, n=300, seed=0, model_version=MODEL_VERSION):
    """SQL event_label vs the pure-Python vote on a random sample of the events touched by RUN_IDS. Uses the CALLER'S connection (so it
    sees the caller's uncommitted stage writes and never ends its transaction). -> dict(events_checked, mismatches, examples)"""
    import random

    def rows(sql, params):
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()

    ev = [r["globaleventid"] for r in rows(f"""
        SELECT DISTINCT m.globaleventid FROM {schema}.article_event_map m JOIN {schema}.v_article_label_all l USING (source_table, article_id)
         WHERE l.run_id = ANY(%(r)s) AND l.model_version = %(mv)s""", dict(r=list(run_ids), mv=model_version))]
    random.Random(seed).shuffle(ev)
    ev = ev[:n]
    arts = defaultdict(list)
    for r in rows(f"""SELECT m.globaleventid, v.category_id, v.category_confidence, v.in_scope
                        FROM {schema}.article_event_map m JOIN {schema}.v_article_scoped v USING (source_table, article_id)
                       WHERE m.globaleventid = ANY(%(e)s) AND v.model_version = %(mv)s""", dict(e=ev, mv=model_version)):
        arts[r["globaleventid"]].append((r["category_id"], float(r["category_confidence"]), r["in_scope"]))
    stored = {r["globaleventid"]: r for r in rows(f"""SELECT * FROM {schema}.event_label e
        WHERE e.globaleventid = ANY(%(e)s) AND e.model_version = %(mv)s
          AND e.gate_version = (SELECT gate_version FROM {schema}.gate_config WHERE is_active)""", dict(e=ev, mv=model_version))}
    bad = []
    for e in ev:
        ref, got = vote(arts[e]), stored.get(e)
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


def unsupported_for_keys(conn, schema, keys, model_version=MODEL_VERSION):
    """event_label rows of the events linked to KEYS that have no eligible in-scope article behind them. This is the property a refresh
    must establish (0 after it); the GLOBAL count (unsupported_event_labels) also contains rows that pre-date this work, so it is reported as a
    before/after comparison, not used as the gate."""
    keys = sorted(set(keys))
    if not keys:
        return 0
    with conn.cursor() as cur:
        cur.execute(UNSUPPORTED_FOR_KEYS_SQL.format(s=schema), dict(st=[k[0] for k in keys], aid=[k[1] for k in keys], mv=model_version))
        r = cur.fetchone()
    return r["n"] if isinstance(r, dict) else r[0]
