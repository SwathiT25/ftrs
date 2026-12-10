"""Stage 3 -- hybrid_event_metrics: per-event severity and attention decay.

Two things per event, both at event grain:

  * w(e) PRE-DEDUP and its parts (type floor, casualty term, tier, band). Pre-dedup because
    the grain-scoped casualty dedup only has meaning across a whole geo key -- the aggregate
    in hybrid_geo_metrics applies it, this table does not, and the column name says so.

  * The fitted attention decay: ln(1 + mentions) regressed on hours since the event's FIRST
    MENTION, giving lambda, half-life = ln(2)/lambda, and an r2 for the fit.

Methodology: SET 2 v1.3 fix 7, adopted unchanged. Three properties matter:

  (a) t = 0 is the first MENTION, not DATEADDED. A series that starts at its own detection
      time can only ever look like decay -- which is why 71.2% of v1.2 fits came back
      "decaying". The rise phase was being truncated by construction.

  (b) Zero-mention hours are INCLUDED, on a grid ending at the last observation. Fitting only
      non-empty hours drops the decaying tail, biasing lambda down and half-life up. The grid
      stops at the last observation and not at the horizon: inventing zeros past the last
      real data point would manufacture decay that was never observed.

  (c) At least 6 non-empty buckets are required. v1.2 accepted 3, where r2 carries no
      information at all (1,148 of its 13,141 fits were exactly three points).

ln(1 + n) rather than ln(n) is what admits the zeros; it is a model change, not a
transformation of the same model. A Poisson GLM would be the correct estimator and is out of
scope -- which is why half_life is treated as an indicator and always published next to its r2.
"""

import time

from tmc.metrics.hybrid.metric_weights import (
    MIN_BUCKETS_DECAY, MIN_MENTIONS_DECAY, MIN_OBS_HOURS_DECAY,
)
from tmc.metrics.hybrid.hsettings import FILTERED_SRC, get_logger, qualified
from tmc.metrics.hybrid import hschema as schema
from tmc.metrics.hybrid.hconn import execute
from tmc.metrics.hybrid import severity

log = get_logger("decay")

_W = severity.w_sql("b")
_FLOOR = severity.type_floor_sql("b")
_CAS = severity.casualty_term_sql("b")

EVENT_METRICS_SQL = f"""
WITH t0 AS (
    SELECT m.globaleventid AS globaleventid,
           min(m.mentiontimedate) AS t_zero,
           max(m.mentiontimedate) AS t_last
      FROM {FILTERED_SRC} m
      JOIN {qualified('story_base')} sb ON sb.globaleventid = m.globaleventid
     WHERE m.mentiontimedate IS NOT NULL
     GROUP BY 1
), nz AS (
    SELECT m.globaleventid AS globaleventid,
           floor(extract(epoch FROM m.mentiontimedate - t0.t_zero) / 3600.0)::int AS h,
           count(*) AS n
      FROM {FILTERED_SRC} m
      JOIN t0 ON t0.globaleventid = m.globaleventid
     WHERE m.mentiontimedate IS NOT NULL
     GROUP BY 1, 2
), grid AS (
    -- Zero hours materialised, up to the LAST OBSERVATION only.
    SELECT t0.globaleventid, gs.h, coalesce(nz.n, 0) AS n
      FROM t0
      CROSS JOIN LATERAL generate_series(
             0, floor(extract(epoch FROM t0.t_last - t0.t_zero) / 3600.0)::int) AS gs(h)
      LEFT JOIN nz ON nz.globaleventid = t0.globaleventid AND nz.h = gs.h
), fit AS (
    SELECT globaleventid,
           count(*) FILTER (WHERE n > 0)::int         AS n_buckets,
           count(*)::int                              AS n_buckets_fitted,
           sum(n)::int                                AS mention_count,
           regr_slope(ln(1 + n::double precision), h) AS slope,
           regr_r2(ln(1 + n::double precision), h)    AS r2
      FROM grid
     GROUP BY 1
    HAVING count(*) FILTER (WHERE n > 0) >= {MIN_BUCKETS_DECAY}
       AND max(h) >= {MIN_BUCKETS_DECAY}
       AND sum(n) >= {MIN_MENTIONS_DECAY}
)
INSERT INTO {qualified('event_metrics')}
SELECT b.globaleventid,
       ({_W})::real                       AS w_pre_dedup,
       ({_FLOOR})::real                   AS w_type_floor,
       ({_CAS})::real                     AS cas_term,
       CASE WHEN b.cas_kill IS NOT NULL OR b.cas_wound IS NOT NULL
                 OR b.cas_arrest IS NOT NULL OR b.cas_affect IS NOT NULL
            THEN 'A' ELSE 'B' END         AS severity_tier,
       {severity.severity_band_sql(_W)}   AS severity_band,
       -- decay: only where the fit was eligible AND the event has been observed long enough
       CASE WHEN ok.globaleventid IS NOT NULL THEN (-ok.slope)::real END,
       CASE WHEN ok.globaleventid IS NOT NULL AND -ok.slope > 0
            THEN (ln(2.0) / (-ok.slope))::real END,
       CASE WHEN ok.globaleventid IS NOT NULL THEN ok.r2::real END,
       ok.n_buckets,
       ok.n_buckets_fitted,
       ok.mention_count,
       CASE WHEN ok.globaleventid IS NULL THEN NULL
            WHEN -ok.slope > 0 THEN 'decaying' ELSE 'growing' END
  FROM {qualified('story_base')} b
  LEFT JOIN (
      SELECT f.* FROM fit f
        JOIN {qualified('story_base')} sb ON sb.globaleventid = f.globaleventid
       WHERE f.slope IS NOT NULL
         AND sb.observation_hours >= {MIN_OBS_HOURS_DECAY}
  ) ok ON ok.globaleventid = b.globaleventid
 ON CONFLICT (globaleventid) DO NOTHING;
"""

SUMMARY_SQL = f"""
SELECT count(*)                                              AS n_rows,
       count(*) FILTER (WHERE severity_tier = 'A')           AS n_tier_a,
       count(*) FILTER (WHERE decay_state = 'decaying')      AS n_decaying,
       count(*) FILTER (WHERE decay_state = 'growing')       AS n_growing,
       count(*) FILTER (WHERE severity_band = 'green')       AS n_green,
       count(*) FILTER (WHERE severity_band = 'yellow')      AS n_yellow,
       count(*) FILTER (WHERE severity_band = 'red')         AS n_red,
       avg(fit_r2) FILTER (WHERE fit_r2 IS NOT NULL)         AS mean_fit_r2
  FROM {qualified('event_metrics')}
"""


def build(conn):
    """Create and populate hybrid_event_metrics. Returns a summary dict."""
    t0 = time.time()
    log.info("stage 3/6  event_metrics: per-event w(e) and attention decay")

    execute(conn, schema.EVENT_METRICS_DDL)
    n = execute(conn, EVENT_METRICS_SQL, label="event_metrics insert")
    for ddl in schema.EVENT_METRICS_INDEXES:
        execute(conn, ddl)
    execute(conn, f"ANALYZE {qualified('event_metrics')}")
    conn.commit()

    with conn.cursor() as cur:
        cur.execute(SUMMARY_SQL)
        cols = [d[0] for d in cur.description]
        summary = dict(zip(cols, cur.fetchone()))

    total_band = (summary["n_green"] or 0) + (summary["n_yellow"] or 0) + (summary["n_red"] or 0)
    log.info("  event_metrics %11s rows  in %.1fs", f"{n:,}", time.time() - t0)
    log.info("    tier A (casualty evidence): %s of %s",
             f"{summary['n_tier_a']:,}", f"{summary['n_rows']:,}")
    if total_band:
        log.info("    severity bands: green %.1f%% / yellow %.1f%% / red %.1f%%",
                 100 * summary["n_green"] / total_band,
                 100 * summary["n_yellow"] / total_band,
                 100 * summary["n_red"] / total_band)
    log.info("    decay fitted: %s decaying, %s growing (mean r2 %.2f)",
             f"{summary['n_decaying']:,}", f"{summary['n_growing']:,}",
             summary["mean_fit_r2"] or 0.0)
    return summary
