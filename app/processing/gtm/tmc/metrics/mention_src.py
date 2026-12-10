"""tmc.m_mention_src: the mention-grain input of the vendored hybrid metrics (PIPELINE.md stage 6: "Input is a
mention-grain table with the columns hybrid expects, rebuilt from tmc.* joined to raw.gdelt_events").

One row per (taxonomy-labelled event x distinct mention document), with exactly the columns and types the hybrid
stages read from filtered_ecv2_prod.filtered_table:
  event:    globaleventid, dateadded (bigint YYYYMMDDHHMMSS, UTC), day, actiongeo_*, actor1/2code,
            alteredeventcode / alteredeventrootcode (= the RAW CAMEO codes: Goldstein, quad and the CAMEO violence
            ladder keep using raw event values, PIPELINE.md default), quadclass, goldsteinscale
  label:    category_id, topic_id, domain_id, label_agreement, label_in_scope_articles (tmc.event_label, active gate)
  mention:  mentionidentifier, mentiondoctone, mentiontimedate (timestamptz) -- ALL of the event's GDELT mentions,
            de-duplicated to one row per (event, document) keeping the earliest mention (raw.gdelt_mentions has no key)
  GKG:      v1counts, v2documentidentifier of the event's primary document (earliest mention), constant per event --
            the one-document-per-event casualty source the hybrid casualty pass expects.
Events: labelled for model_version under the active gate, present in raw.gdelt_events, with dateadded in
[start, horizon]. raw.* is read on a read-only connection and streamed with COPY into tmc (rebuilt each build).
"""

import time

from config.settings import MODEL_VERSION, get_logger

log = get_logger("metrics.mention_src")

TS = "^[0-9]{14}$"
NUM = r"^-?[0-9]+(\.[0-9]+)?([eE][-+]?[0-9]+)?$"
COLS = [("globaleventid", "BIGINT NOT NULL"), ("dateadded", "BIGINT NOT NULL"), ("day", "INTEGER"),
        ("actiongeo_type", "TEXT"), ("actiongeo_featureid", "TEXT"), ("actiongeo_adm1code", "TEXT"), ("actiongeo_countrycode", "TEXT"),
        ("actiongeo_fullname", "TEXT"), ("actiongeo_lat", "REAL"), ("actiongeo_long", "REAL"), ("actor1code", "TEXT"), ("actor2code", "TEXT"),
        ("alteredeventcode", "TEXT"), ("alteredeventrootcode", "TEXT"), ("quadclass", "SMALLINT"), ("goldsteinscale", "REAL"),
        ("category_id", "TEXT NOT NULL"), ("topic_id", "TEXT NOT NULL"), ("domain_id", "TEXT NOT NULL"), ("label_agreement", "REAL"),
        ("label_in_scope_articles", "INTEGER"),
        ("mentionidentifier", "TEXT NOT NULL"), ("mentiondoctone", "REAL"), ("mentiontimedate", "TIMESTAMPTZ"),
        ("v1counts", "TEXT"), ("v2documentidentifier", "TEXT")]


def horizon_sql(s):
    return f"""
SELECT max(r.dateadded) AS horizon, min(r.dateadded) AS earliest, count(*) AS n
  FROM {s}.event_label l JOIN raw.gdelt_events r ON r.globaleventid = l.globaleventid::text
 WHERE l.model_version = %(mv)s AND l.gate_version = (SELECT gate_version FROM {s}.gate_config WHERE is_active)
   AND r.dateadded ~ '{TS}'"""


def extract_sql(s):
    num = lambda c, t: f"CASE WHEN {c} ~ '{NUM}' THEN {c}::{t} END"
    return f"""
WITH ev AS (
    SELECT l.globaleventid::text AS gid, l.category_id, l.topic_id, l.domain_id, l.agreement_share, l.n_in_scope
      FROM {s}.event_label l
     WHERE l.model_version = %(mv)s AND l.gate_version = (SELECT gate_version FROM {s}.gate_config WHERE is_active)
), e AS (
    SELECT r.*, ev.category_id, ev.topic_id, ev.domain_id, ev.agreement_share, ev.n_in_scope
      FROM raw.gdelt_events r JOIN ev ON r.globaleventid = ev.gid
     WHERE r.dateadded ~ '{TS}' AND r.dateadded >= %(start)s AND r.dateadded <= %(horizon)s AND r.globaleventid ~ '^[0-9]{{1,18}}$'
), m AS (
    SELECT DISTINCT ON (m.globaleventid, m.mentionidentifier)
           m.globaleventid, coalesce(m.mentionidentifier, '') AS mentionidentifier, m.mentiondoctone, m.mentiontimedate
      FROM raw.gdelt_mentions m
     WHERE m.globaleventid IN (SELECT globaleventid FROM e)
     ORDER BY m.globaleventid, m.mentionidentifier, m.mentiontimedate
), prim AS (
    SELECT DISTINCT ON (globaleventid) globaleventid, mentionidentifier AS doc
      FROM m WHERE mentionidentifier <> '' AND mentiontimedate ~ '{TS}'
     ORDER BY globaleventid, mentiontimedate, mentionidentifier
), g AS (
    SELECT p.globaleventid, gk.v1counts, gk.v2documentidentifier
      FROM prim p
      LEFT JOIN LATERAL (SELECT v1counts, v2documentidentifier FROM raw.gdelt_gkg
                          WHERE v2documentidentifier = p.doc ORDER BY gkgrecordid LIMIT 1) gk ON true
)
SELECT e.globaleventid::bigint, e.dateadded::bigint, CASE WHEN e.day ~ '^[0-9]{{8}}$' THEN e.day::int END,
       e.actiongeo_type, e.actiongeo_featureid, e.actiongeo_adm1code, e.actiongeo_countrycode, e.actiongeo_fullname,
       {num('e.actiongeo_lat', 'real')}, {num('e.actiongeo_long', 'real')}, e.actor1code, e.actor2code,
       e.eventcode, e.eventrootcode, CASE WHEN e.quadclass ~ '^[1-4]$' THEN e.quadclass::smallint END, {num('e.goldsteinscale', 'real')},
       e.category_id, e.topic_id, e.domain_id, e.agreement_share, e.n_in_scope,
       coalesce(m.mentionidentifier, ''), {num('m.mentiondoctone', 'real')},
       CASE WHEN m.mentiontimedate ~ '{TS}' THEN to_timestamp(m.mentiontimedate, 'YYYYMMDDHH24MISS') END,
       g.v1counts, g.v2documentidentifier
  FROM e LEFT JOIN m ON m.globaleventid = e.globaleventid LEFT JOIN g ON g.globaleventid = e.globaleventid
"""


def ddl(s):
    return (f"DROP TABLE IF EXISTS {s}.m_mention_src; CREATE TABLE {s}.m_mention_src ("
            + ", ".join(f"{c} {t}" for c, t in COLS) + ");")


INDEXES = ["CREATE INDEX m_mention_src_event_idx ON {s}.m_mention_src (globaleventid)",
           "CREATE INDEX m_mention_src_dateadded_idx ON {s}.m_mention_src (dateadded)"]


def window(ro_conn, s, days, model_version=MODEL_VERSION):
    """(horizon_str, start_str, n_labelled_events_with_raw_row) from the labelled events' dateadded"""
    with ro_conn.cursor() as cur:
        cur.execute(horizon_sql(s), dict(mv=model_version))
        r = cur.fetchone()
    ro_conn.commit()           # end the read transaction: the server kills sessions idle in a transaction (5 min)
    if not r or not r["horizon"]:
        raise RuntimeError("no taxonomy-labelled event with a raw.gdelt_events row: run scripts/map_events.py first")
    from datetime import datetime, timedelta, timezone
    h = datetime.strptime(r["horizon"], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    start = (h - timedelta(days=days)).strftime("%Y%m%d%H%M%S") if days else r["earliest"]
    return r["horizon"], max(start, r["earliest"]), r["n"]


def build(ro_conn, rw_conn, s, horizon, start, model_version=MODEL_VERSION):
    """Rebuild tmc.m_mention_src inside rw_conn's transaction (caller commits). -> stats"""
    t0 = time.time()
    with rw_conn.cursor() as w:
        w.execute(ddl(s))
    rw_conn.commit()           # DDL in its own short transaction (releases the lock; no idle-in-transaction while the extract runs)
    with ro_conn.cursor() as r, rw_conn.cursor() as w:
        with r.copy(f"COPY ({extract_sql(s)}) TO STDOUT", dict(mv=model_version, start=start, horizon=horizon)) as out, \
             w.copy(f"COPY {s}.m_mention_src ({', '.join(c for c, _ in COLS)}) FROM STDIN") as inp:
            for chunk in out:
                inp.write(chunk)
    with rw_conn.cursor() as w:
        for ix in INDEXES:
            w.execute(ix.format(s=s))
        w.execute(f"ANALYZE {s}.m_mention_src")
        w.execute(f"""SELECT count(*) AS rows, count(DISTINCT globaleventid) AS events,
                             count(*) FILTER (WHERE mentionidentifier <> '') AS mention_rows,
                             count(DISTINCT globaleventid) FILTER (WHERE v1counts IS NOT NULL) AS events_with_gkg_counts
                        FROM {s}.m_mention_src""")
        st = dict(w.fetchone())
    st.update(horizon=horizon, start=start, seconds=round(time.time() - t0))
    log.info("m_mention_src: %s", st)
    return st
