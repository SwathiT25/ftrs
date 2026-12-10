"""Stage 3a: classified article -> GDELT events (tmc.article_event_map) and GKG documents (tmc.article_gkg_map).

Links (PIPELINE.md "Linking OpenSearch articles to GDELT"):
  * mention:          article url = raw.gdelt_mentions.mentionidentifier -> one row per (article, event). An article
                      usually mentions several events, so its label propagates to each of them.
  * os_globaleventid: the OpenSearch doc's gdelt.globaleventid, only for articles with NO mention row.
  * GKG:              article url = raw.gdelt_gkg.v2documentidentifier (all matches).

raw.* is read on a read-only connection; rows are bulk-loaded into tmc through a temp table and inserted with
ON CONFLICT DO NOTHING, so a re-run is idempotent. Every raw.* column is TEXT: values that do not parse are NULL.
GDELT timestamps (YYYYMMDDHHMMSS) are UTC.
"""

from datetime import datetime, timezone

from config.settings import MODEL_VERSION, get_logger
from tmc import db

log = get_logger("map")

TS_RE = r"^[0-9]{14}$"
NUM_RE = r"^-?[0-9]+(\.[0-9]+)?([eE]-?[0-9]+)?$"
ID_RE = r"^[0-9]{1,18}$"

MENTION_SQL = f"""
SELECT DISTINCT ON (l.source_table, l.article_id, m.globaleventid::bigint)
       l.source_table, l.article_id, m.globaleventid::bigint AS globaleventid, m.mentionidentifier,
       (SELECT min(g.gkgrecordid) FROM raw.gdelt_gkg g WHERE g.v2documentidentifier = l.url) AS gkgrecordid,
       CASE WHEN m.mentiondoctone ~ '{NUM_RE}' THEN m.mentiondoctone::real END AS mentiondoctone,
       CASE WHEN m.mentiontimedate ~ '{TS_RE}' THEN m.mentiontimedate END AS mentiontimedate,
       CASE WHEN m.eventtimedate ~ '{TS_RE}' THEN m.eventtimedate END AS eventtimedate
  FROM {{s}}.v_article_label_all l
  JOIN raw.gdelt_mentions m ON m.mentionidentifier = l.url
 WHERE l.run_id = %(run)s AND l.model_version = %(mv)s AND m.globaleventid ~ '{ID_RE}'
 ORDER BY l.source_table, l.article_id, m.globaleventid::bigint, m.mentiontimedate
"""

UNLINKED_SQL = """
SELECT l.source_table, l.article_id, l.url
  FROM {s}.v_article_label_all l
 WHERE l.run_id = %(run)s AND l.model_version = %(mv)s
   AND NOT EXISTS (SELECT 1 FROM raw.gdelt_mentions m WHERE m.mentionidentifier = l.url)
"""

EVENT_DATES_SQL = f"""
SELECT globaleventid::bigint AS globaleventid,
       CASE WHEN dateadded ~ '{TS_RE}' THEN dateadded END AS dateadded
  FROM raw.gdelt_events WHERE globaleventid = ANY(%(ids)s)
"""

GKG_SQL = f"""
SELECT l.source_table, l.article_id, g.gkgrecordid,
       CASE WHEN g.v2_1date ~ '{TS_RE}' THEN g.v2_1date END AS gkg_date
  FROM {{s}}.v_article_label_all l
  JOIN raw.gdelt_gkg g ON g.v2documentidentifier = l.url
 WHERE l.run_id = %(run)s AND l.model_version = %(mv)s AND g.gkgrecordid IS NOT NULL
"""

EVENT_COLS = ("source_table", "article_id", "globaleventid", "mentionidentifier", "link_kind", "gkgrecordid",
              "mentiondoctone", "mentiontimedate", "eventtimedate")
GKG_COLS = ("source_table", "article_id", "gkgrecordid", "gkg_date")


def gdelt_ts(s):
    """'YYYYMMDDHHMMSS' (UTC) -> aware datetime, else None"""
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def os_event_ids(client, index, keys, chunk=500):
    """{(source_table, article_id): set(globaleventid)} from the OpenSearch docs' gdelt.globaleventid"""
    out = {}
    by_table = {}
    for t, a in keys:
        by_table.setdefault(t, []).append(str(a))
    for t, ids in by_table.items():
        for i in range(0, len(ids), chunk):
            part = ids[i:i + chunk]
            hits = client.search(index=index, request_timeout=240, body={
                "size": 3 * len(part), "_source": ["source_table", "article_id", "gdelt.globaleventid"],
                "query": {"bool": {"filter": [{"term": {"source_table": t}}, {"terms": {"article_id": part}}]}}})
            for h in hits["hits"]["hits"]:
                src = h["_source"]
                g = (src.get("gdelt") or {}).get("globaleventid")
                for v in (g if isinstance(g, list) else [g]):
                    if v is not None and str(v).isdigit() and len(str(v)) <= 18:
                        out.setdefault((t, int(src["article_id"])), set()).add(int(v))
    return out


def collect(dsn, schema, run_id, client=None, index=None, model_version=MODEL_VERSION):
    """Read everything for one classify run (read-only). -> (event_rows, gkg_rows, stats)"""
    p = dict(run=run_id, mv=model_version)
    ev = [dict(r, link_kind="mention", mentiontimedate=gdelt_ts(r["mentiontimedate"]), eventtimedate=gdelt_ts(r["eventtimedate"]))
          for r in db.fetch(dsn, MENTION_SQL.replace("{s}", schema), p)]
    unlinked = db.fetch(dsn, UNLINKED_SQL.replace("{s}", schema), p)
    os_rows = []
    if client is not None and unlinked:
        ids = os_event_ids(client, index, [(r["source_table"], r["article_id"]) for r in unlinked])
        if ids:
            dates = {r["globaleventid"]: gdelt_ts(r["dateadded"]) for r in db.fetch(
                dsn, EVENT_DATES_SQL, dict(ids=[str(x) for v in ids.values() for x in v]))}
            gkg_of = {(r["source_table"], r["article_id"]): r["gkgrecordid"] for r in db.fetch(dsn, f"""
                SELECT l.source_table, l.article_id, min(g.gkgrecordid) AS gkgrecordid FROM {schema}.v_article_label_all l
                  JOIN raw.gdelt_gkg g ON g.v2documentidentifier = l.url
                 WHERE l.run_id = %(run)s AND l.model_version = %(mv)s GROUP BY 1, 2""", p)}
            for (t, a), evs in ids.items():
                for e in sorted(evs):
                    os_rows.append(dict(source_table=t, article_id=a, globaleventid=e, mentionidentifier="", link_kind="os_globaleventid",
                                        gkgrecordid=gkg_of.get((t, a)), mentiondoctone=None, mentiontimedate=None, eventtimedate=dates.get(e)))
    gkg = [dict(r, gkg_date=gdelt_ts(r["gkg_date"])) for r in db.fetch(dsn, GKG_SQL.replace("{s}", schema), p)]
    n_run = db.fetch_one(dsn, f"SELECT count(*) AS n FROM {schema}.v_article_label_all WHERE run_id = %(run)s AND model_version = %(mv)s", p)["n"]
    stats = dict(articles=n_run, event_rows_mention=len(ev), event_rows_os_fallback=len(os_rows),
                 articles_with_mention_link=len({(r["source_table"], r["article_id"]) for r in ev}),
                 articles_with_os_link_only=len({(r["source_table"], r["article_id"]) for r in os_rows}),
                 articles_without_mention_row=len(unlinked), os_fallback_checked=client is not None,
                 gkg_rows=len(gkg), articles_with_gkg=len({(r["source_table"], r["article_id"]) for r in gkg}),
                 distinct_events=len({r["globaleventid"] for r in ev + os_rows}))
    return ev + os_rows, gkg, stats


def _copy_insert(conn, table, cols, rows, conflict_cols):
    tmp = f"_tmp_{table.split('.')[-1]}"
    with conn.cursor() as cur:
        cur.execute(f"CREATE TEMP TABLE {tmp} (LIKE {table} INCLUDING DEFAULTS) ON COMMIT DROP")
        with cur.copy(f"COPY {tmp} ({', '.join(cols)}) FROM STDIN") as cp:
            for r in rows:
                cp.write_row([r[c] for c in cols])
        cur.execute(f"INSERT INTO {table} ({', '.join(cols)}) SELECT {', '.join(cols)} FROM {tmp} "
                    f"ON CONFLICT ({', '.join(conflict_cols)}) DO NOTHING")
        return cur.rowcount


def store(conn, schema, event_rows, gkg_rows):
    """Insert into the caller's transaction (caller commits). -> (new event rows, new gkg rows)"""
    ne = _copy_insert(conn, f"{schema}.article_event_map", EVENT_COLS, event_rows,
                      ("source_table", "article_id", "globaleventid", "mentionidentifier"))
    ng = _copy_insert(conn, f"{schema}.article_gkg_map", GKG_COLS, gkg_rows, ("source_table", "article_id", "gkgrecordid"))
    return ne, ng
