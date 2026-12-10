"""Stage 1 -- hybrid_story_base: one typed row per geolocated GDELT event.

[tmc port] Reads tmc.m_mention_src (built from raw.gdelt_* for taxonomy-labelled events by tmc.metrics.mention_src)
and writes only to tmc.m_story_base__build; the event's taxonomy label (category/topic/domain) is carried through.
Original text: Reads filtered_ecv2_prod.filtered_table (read-only) and writes only to
hybrid_metrics.hybrid_story_base. That table is EC_Production_Pipeline's classified output:
one row per (event x mention), CAMEO roots 01-12 reclassified onto the extended 21-39 taxonomy
by cosine similarity, roots 13-20 passed through unrelabelled. It already carries what a
separate raw.mentions / raw.gkg join used to supply here -- per-mention text/tone/time and
V1COUNTS -- so nothing in this module reads raw.* at all.

BUILT IN FOUR PASSES, NOT ONE STATEMENT. The obvious single INSERT ... SELECT aggregates every
mention row for every event in the source table before it applies the date window, because the
window lives on the far end of a per-event DISTINCT. Each pass here narrows to the windowed
event set first (via a JOIN back to hybrid_story_base), so the mention-level work is
proportional to the window rather than to the whole corpus.

  pass 1  windowed events                           -> rows exist, geo/typing done
  pass 2  mention aggregates (count, tone, outlets) -> joined to pass 1's ids only
  pass 3  primary document (earliest mention)       -> the basis of the story key
  pass 4  casualty readings from V1COUNTS            -> only for documents that mention them

Three things established here that everything downstream depends on:

1. TIMESTAMPS COME FROM DATEADDED, never from the Day column. Day is the date the article
   says the event happened and reaches back years; a rolling window built on it would
   scatter one day's news across a decade.

2. CASUALTY READINGS are clipped to plausibility ceilings PER READING (a value above its
   ceiling is UNKNOWN, not 0, so one garbage number cannot erase a plausible one in the same
   document), then reduced to ONE document per event -- the one the source table itself
   already resolved GKG to (verified constant across every mention row of an event: see
   Gdelt/build_filtered_metrics.py's doc_counts comment). Never summed: V1COUNTS is
   document-grain and one casualty document is attributed to several events.

3. PRIMARY_DOC is the event's earliest mention document. Deliberately distinct from the
   casualty document (which is NULL for most events), and exactly one per event.
"""

import time

from tmc.metrics.hybrid.metric_weights import CEILINGS
from tmc.metrics.hybrid.hsettings import DOMAIN_RE, FILTERED_SRC, get_logger, qualified
from tmc.metrics.hybrid import hschema as schema
from tmc.metrics.hybrid.hconn import execute
from tmc.metrics.hybrid.source import DATEADDED_FMT

log = get_logger("normalize")

_SB = qualified("story_base")


# --- pass 1: the windowed event rows -------------------------------------------------------
# alteredeventcode/alteredeventrootcode are the source table's classifier output: unchanged
# CAMEO for roots 13-20, reclassified onto roots 21-39 for what was originally 01-12. Every
# other column here is untouched GDELT data, unaffected by classification.
PASS1_EVENTS_SQL = f"""
INSERT INTO {_SB} (
    globaleventid, dateadded_ts, hour_bucket, event_day, geo_type, featureid, loc_key,
    adm1code, countrycode, fullname, lat, lon, is_point_location,
    actor1code, actor2code, eventcode, eventrootcode, quadclass, goldsteinscale,
    category_id, topic_id, domain_id, label_agreement, label_in_scope_articles,
    n_mentions, observation_hours, is_censored_24h
)
SELECT DISTINCT ON (e.globaleventid)
       e.globaleventid,
       to_timestamp(e.dateadded::text, '{DATEADDED_FMT}'),
       date_trunc('hour', to_timestamp(e.dateadded::text, '{DATEADDED_FMT}')),
       to_date(e.day::text, 'YYYYMMDD'),
       e.actiongeo_type::text,
       e.actiongeo_featureid,
       e.actiongeo_type::text || '|' || e.actiongeo_featureid,
       -- empty GDELT fields land as NULL; normalise to '' so the grain filters and the name
       -- parser can use plain string comparisons.
       coalesce(e.actiongeo_adm1code, ''),
       coalesce(e.actiongeo_countrycode, ''),
       coalesce(e.actiongeo_fullname, ''),
       e.actiongeo_lat::real,
       e.actiongeo_long::real,
       e.actiongeo_type::text IN ('3', '4'),
       nullif(e.actor1code, ''),
       nullif(e.actor2code, ''),
       e.alteredeventcode,
       e.alteredeventrootcode,
       e.quadclass::smallint,
       e.goldsteinscale::real,
       e.category_id, e.topic_id, e.domain_id, e.label_agreement, e.label_in_scope_articles,
       0,
       (extract(epoch FROM %(horizon)s::timestamptz
                - to_timestamp(e.dateadded::text, '{DATEADDED_FMT}')) / 3600.0)::real,
       (extract(epoch FROM %(horizon)s::timestamptz
                - to_timestamp(e.dateadded::text, '{DATEADDED_FMT}')) / 3600.0) < 24
  FROM {FILTERED_SRC} e
 -- type 0 carries no location at all; nothing location-grain can use it.
 WHERE e.actiongeo_type::text <> '0'
   AND e.actiongeo_featureid <> ''
   AND e.dateadded <= %(horizon_str)s
   AND (%(start_str)s::bigint IS NULL OR e.dateadded >= %(start_str)s)
 ORDER BY e.globaleventid
 ON CONFLICT (globaleventid) DO NOTHING;
"""

# --- pass 2: mention aggregates, restricted to the windowed events -------------------------
# n_sources is the outlet DOMAIN count -- the source table has no mentionsourcename column
# (mentionidentifier is a URL; DOMAIN_RE parses its domain, same regex EC_Production_
# Pipeline's own metrics builder uses).
PASS2_MENTIONS_SQL = f"""
WITH agg AS (
    SELECT m.globaleventid AS globaleventid,
           count(*)::int                AS n_mentions,
           avg(m.mentiondoctone)::real  AS tone_mean,
           count(DISTINCT substring(m.mentionidentifier from '{DOMAIN_RE}')) FILTER (
               WHERE m.mentionidentifier <> '')::int AS n_sources
      FROM {FILTERED_SRC} m
      JOIN {_SB} b ON b.globaleventid = m.globaleventid
     GROUP BY 1
)
UPDATE {_SB} b
   SET n_mentions = agg.n_mentions,
       tone_mean  = agg.tone_mean,
       n_sources  = agg.n_sources
  FROM agg
 WHERE agg.globaleventid = b.globaleventid;
"""

# --- pass 3: the primary document -----------------------------------------------------------
PASS3_PRIMARY_DOC_SQL = f"""
WITH prim AS (
    SELECT DISTINCT ON (m.globaleventid)
           m.globaleventid     AS globaleventid,
           m.mentionidentifier AS primary_doc
      FROM {FILTERED_SRC} m
      JOIN {_SB} b ON b.globaleventid = m.globaleventid
     WHERE m.mentionidentifier <> ''
     ORDER BY m.globaleventid, m.mentiontimedate, m.mentionidentifier
)
UPDATE {_SB} b
   SET primary_doc = prim.primary_doc
  FROM prim
 WHERE prim.globaleventid = b.globaleventid;
"""

# --- pass 4: casualty readings ---------------------------------------------------------------
# V1COUNTS is TYPE#COUNT#OBJ#LOCTYPE#LOCNAME#CC#ADM1#LAT#LON#FEATUREID, ';'-separated, and is
# already resolved to one GKG document per event by the source table (verified constant across
# every mention row of an event), so there is no "pick the best of several documents" step
# needed here -- one DISTINCT-ON pick per event is enough.
PASS4_CASUALTY_SQL = f"""
WITH per_event AS (
    SELECT DISTINCT ON (m.globaleventid)
           m.globaleventid AS globaleventid, m.v1counts, m.v2documentidentifier
      FROM {FILTERED_SRC} m
      JOIN {_SB} b ON b.globaleventid = m.globaleventid
     ORDER BY m.globaleventid
), doc_counts AS (
    SELECT pe.globaleventid, pe.v2documentidentifier,
           max(x.n) FILTER (WHERE x.kind = 'KILL'   AND x.n <= %(kill)s)   AS cas_kill,
           max(x.n) FILTER (WHERE x.kind = 'WOUND'  AND x.n <= %(wound)s)  AS cas_wound,
           max(x.n) FILTER (WHERE x.kind = 'ARREST' AND x.n <= %(arrest)s) AS cas_arrest,
           max(x.n) FILTER (WHERE x.kind = 'AFFECT' AND x.n <= %(affect)s) AS cas_affect
      FROM per_event pe
      CROSS JOIN LATERAL unnest(string_to_array(pe.v1counts, ';')) AS blk
      CROSS JOIN LATERAL (
          SELECT split_part(blk, '#', 1) AS kind,
                 CASE WHEN split_part(blk, '#', 2) ~ '^[0-9]+$'
                      THEN split_part(blk, '#', 2)::bigint END AS n
      ) x
     WHERE pe.v1counts IS NOT NULL
       AND x.kind IN ('KILL', 'WOUND', 'ARREST', 'AFFECT')
       AND x.n IS NOT NULL
     GROUP BY pe.globaleventid, pe.v2documentidentifier
)
UPDATE {_SB} b
   -- cas_doc must be NULL when no reading survived the ceiling filter -- it is not simply a
   -- copy of the GKG document id (see Gdelt/build_filtered_metrics.py's own bug-fix note: an
   -- unconditional cas_doc silently made cas_doc_share a constant 1.0 downstream).
   SET cas_doc    = CASE WHEN dc.cas_kill IS NOT NULL OR dc.cas_wound IS NOT NULL
                            OR dc.cas_arrest IS NOT NULL OR dc.cas_affect IS NOT NULL
                          THEN nullif(dc.v2documentidentifier, '') END,
       cas_kill   = dc.cas_kill,
       cas_wound  = dc.cas_wound,
       cas_arrest = dc.cas_arrest,
       cas_affect = dc.cas_affect
  FROM doc_counts dc
 WHERE dc.globaleventid = b.globaleventid;
"""


def build(conn, horizon, window_start=None):
    """Create and populate hybrid_story_base in four narrowing passes. Returns row count."""
    t0 = time.time()
    log.info("stage 1/6  story_base: normalizing %s -> typed event rows", FILTERED_SRC)

    execute(conn, schema.CREATE_SCHEMA)
    execute(conn, schema.STORY_BASE_DDL)
    conn.commit()

    # The window is applied as a bigint comparison on the source's native DATEADDED column so
    # its btree index is usable; YYYYMMDDHHMMSS as bigint sorts identically to the zero-padded
    # text form it used to be compared against on raw.events.
    horizon_str = int(horizon.strftime("%Y%m%d%H%M%S"))
    start_str = int(window_start.strftime("%Y%m%d%H%M%S")) if window_start else None

    t = time.time()
    n = execute(conn, PASS1_EVENTS_SQL,
                {"horizon": horizon, "horizon_str": horizon_str, "start_str": start_str},
                label="pass 1 events")
    conn.commit()
    log.info("    pass 1  events        %10s rows  (%.1fs)", f"{n:,}", time.time() - t)

    # Index before the enrichment passes: each one joins the source table back to these ids.
    execute(conn, f"ANALYZE {_SB}")
    conn.commit()

    t = time.time()
    m = execute(conn, PASS2_MENTIONS_SQL, label="pass 2 mentions")
    conn.commit()
    log.info("    pass 2  mentions      %10s enriched  (%.1fs)", f"{m:,}", time.time() - t)

    t = time.time()
    p = execute(conn, PASS3_PRIMARY_DOC_SQL, label="pass 3 primary doc")
    conn.commit()
    log.info("    pass 3  primary docs  %10s set  (%.1fs)", f"{p:,}", time.time() - t)

    t = time.time()
    c = execute(conn, PASS4_CASUALTY_SQL,
                {"kill": CEILINGS["KILL"], "wound": CEILINGS["WOUND"],
                 "arrest": CEILINGS["ARREST"], "affect": CEILINGS["AFFECT"]},
                label="pass 4 casualty")
    conn.commit()
    log.info("    pass 4  casualty      %10s events carry a reading  (%.1fs)",
             f"{c:,}", time.time() - t)

    for ddl in schema.STORY_BASE_INDEXES:
        execute(conn, ddl)
    execute(conn, f"ANALYZE {_SB}")
    conn.commit()

    log.info("  story_base   %12s rows  in %.1fs", f"{n:,}", time.time() - t0)
    return n
