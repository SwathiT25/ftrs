"""Stage 4 -- hybrid_geo_hour: the per-(grain, key, hour) series everything time-based reads.

Carries BOTH an event count and a story count per hour. That pairing is what lets the
authoritative metrics run on stories (so they measure reported happenings) while the
operational current-window block can still report raw event volume (so it matches what an
analyst sees in the source system) -- without either one redefining the other.

Two different clocks, deliberately:
  * events bucket on DATEADDED  -- when GDELT coded the event.
  * mentions bucket on their own MENTIONTIMEDATE -- the tone series is the tone of mentions
    OBSERVED in hour t, not the tone of events coded in hour t.

A FULL OUTER JOIN keeps hours that have mentions but no newly-coded events (the long tail of
an ongoing story) rather than dropping them.
"""

import time

from tmc.metrics.hybrid.metric_weights import GRAINS
from tmc.metrics.hybrid.hsettings import DOMAIN_RE, FILTERED_SRC, get_logger, qualified
from tmc.metrics.hybrid import hschema as schema
from tmc.metrics.hybrid.hconn import execute

log = get_logger("geo_hour")


GEO_HOUR_SQL = f"""
WITH ev AS (
    SELECT {{key}} AS geo_key, hour_bucket,
           count(*)::int                                AS n_events,
           count(*) FILTER (WHERE {{story}})::int        AS n_stories,
           count(*) FILTER (WHERE quadclass = 1)::int   AS n1,
           count(*) FILTER (WHERE quadclass = 2)::int   AS n2,
           count(*) FILTER (WHERE quadclass = 3)::int   AS n3,
           count(*) FILTER (WHERE quadclass = 4)::int   AS n4
      FROM {qualified('story_base')}
     WHERE {{filt}}
     GROUP BY 1, 2
), mn AS (
    -- n_sources is the outlet DOMAIN count: the source table has no mentionsourcename column,
    -- mentionidentifier is a URL, and DOMAIN_RE parses its domain.
    SELECT b.geo_key,
           date_trunc('hour', m.mentiontimedate) AS hour_bucket,
           count(*)::int AS n_mentions,
           count(DISTINCT substring(m.mentionidentifier from '{DOMAIN_RE}')) FILTER (
               WHERE m.mentionidentifier <> '')::int AS n_sources,
           sum(m.mentiondoctone)::real AS tone_sum
      FROM {FILTERED_SRC} m
      JOIN (SELECT globaleventid, {{key}} AS geo_key
              FROM {qualified('story_base')} WHERE {{filt}}) b
        ON b.globaleventid = m.globaleventid
     WHERE m.mentiontimedate IS NOT NULL
     GROUP BY 1, 2
)
INSERT INTO {qualified('geo_hour')}
SELECT %(grain)s,
       coalesce(ev.geo_key, mn.geo_key),
       coalesce(ev.hour_bucket, mn.hour_bucket),
       coalesce(ev.n_events, 0),
       coalesce(ev.n_stories, 0),
       coalesce(mn.n_mentions, 0),
       coalesce(mn.n_sources, 0),
       mn.tone_sum,
       (mn.tone_sum / nullif(mn.n_mentions, 0))::real,
       coalesce(ev.n1, 0), coalesce(ev.n2, 0), coalesce(ev.n3, 0), coalesce(ev.n4, 0)
  FROM ev FULL OUTER JOIN mn
    ON ev.geo_key = mn.geo_key AND ev.hour_bucket = mn.hour_bucket
 ON CONFLICT (grain, geo_key, hour_bucket) DO NOTHING;
"""


def build(conn, grains):
    """Create and populate hybrid_geo_hour for each requested grain."""
    t0 = time.time()
    log.info("stage 4/6  geo_hour: per-hour event/story/mention series")

    execute(conn, schema.GEO_HOUR_DDL)
    total = 0
    for grain in grains:
        key, filt, story, _sub = GRAINS[grain]
        sql = GEO_HOUR_SQL.format(key=key, filt=filt, story=story)
        n = execute(conn, sql, {"grain": grain}, label=f"geo_hour[{grain}]")
        log.info("    %-8s %10s hourly rows", grain, f"{n:,}")
        total += n
    execute(conn, f"ANALYZE {qualified('geo_hour')}")
    conn.commit()

    log.info("  geo_hour     %12s rows  in %.1fs", f"{total:,}", time.time() - t0)
    return total
