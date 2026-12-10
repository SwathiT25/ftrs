"""Stage 6 -- hybrid_situation_metrics: the volume-orthogonal metric family (SET 2 v2).

WHY THIS TABLE EXISTS. Even after every v1.3 repair, most of the eight core metrics still
largely RESTATE VOLUME: acceleration correlates ~+0.89 with raw event count and velocity
+1.000 (it is n_events over a near-constant denominator). The v1.3 fixes made the eight
honest; they did not make them informative about anything beyond "how much news happened
here". Everything in this table was selected by measuring its rank correlation against
n_events FIRST and keeping only what came back clean.

Kept, with the correlation against n_events that earned it a place:
    pie_subloc      +0.055     diffusion; the strongest new metric
    kill_doc_share  +0.020     deadliness by reporting frequency
    viol_share      +0.025     violence on the CAMEO ladder
    growth_slope    -0.236     phase

Deliberately NOT ranked on, and stored as context only:
    n_subloc (+0.503), kill_doc_count (+0.752), syndication (+0.403..0.607) -- these are the
    COUNT forms of the same ideas, and every count is n_events wearing a hat. They remain in
    the table because they explain a share; they are never a score.

Rejected outright after measurement: dyad HHI / Shannon (a naive concentration index carries
an n-bias the other way, E[HHI] falls as N rises); dyad PIE (saturates -- mean 0.951, min
0.815, so it cannot tell one government from nine armed groups); max escalation rung (396 of
406 keys top out at root 19/20 -- measured dead).

Every metric here is computed over STORIES, not raw event rows. Using rows would reintroduce
exactly the volume dependence the table exists to escape.
"""

import time

from tmc.metrics.hybrid.metric_weights import (
    GRAINS, GROWTH_BUCKETS, HYBRID_SPEC_VERSION, INDEPENDENT_MIN_OUTLETS, GATE_MIN_OUTLETS,
    MIN_STORIES_SITUATION, MIN_SUBLOC_PIE, PHASE_EPS, VIOLENCE_ROOTS, VIOLENCE_ROOTS_WIDE,
)
from tmc.metrics.hybrid.hsettings import get_logger, qualified
from tmc.metrics.hybrid import hschema as schema
from tmc.metrics.hybrid.hconn import execute

log = get_logger("situation")

_VIOL = ", ".join(f"'{r}'" for r in VIOLENCE_ROOTS)
_VIOL18 = ", ".join(f"'{r}'" for r in VIOLENCE_ROOTS_WIDE)


def _sql_for_grain(grain):
    key, filt, story, sub = GRAINS[grain]
    return f"""
WITH s AS (
    -- The unit is a STORY. n_sources is the event's distinct outlet count from stage 1.
    SELECT {key} AS geo_key, {sub} AS sub_key,
           globaleventid, hour_bucket, eventrootcode, primary_doc, n_sources,
           cas_doc, cas_kill, cas_wound, cas_arrest, cas_affect
      FROM {qualified('story_base')}
     WHERE {filt} AND {story}
), tot AS (
    SELECT geo_key,
           count(*)::int                                       AS n_stories,
           count(*) FILTER (WHERE n_sources >= {GATE_MIN_OUTLETS})::int AS n_stories_gated,
           count(DISTINCT primary_doc)::int                    AS n_docs,
           count(*) FILTER (WHERE n_sources = 1)::int          AS n_echo,
           count(*) FILTER (
               WHERE n_sources >= {INDEPENDENT_MIN_OUTLETS})::int AS n_independent,
           min(hour_bucket)                                    AS first_story_bucket
      FROM s GROUP BY 1
), ev_all AS (
    SELECT {key} AS geo_key, count(*)::int AS n_events
      FROM {qualified('story_base')} WHERE {filt} GROUP BY 1
), sub AS (
    SELECT geo_key, sub_key,
           count(*)::double precision AS c,
           count(*) FILTER (
               WHERE n_sources >= {GATE_MIN_OUTLETS})::double precision AS c_gated
      FROM s WHERE sub_key IS NOT NULL GROUP BY 1, 2
), subtot AS (
    SELECT geo_key,
           sum(c)                                              AS n_tot,
           sum(c) FILTER (WHERE c >= {MIN_SUBLOC_PIE})          AS n_tot3,
           sum(c_gated)                                        AS n_tot_g,
           count(*)::int                                       AS n_subloc,
           count(*) FILTER (WHERE c >= {MIN_SUBLOC_PIE})::int   AS n_subloc_ge3
      FROM sub GROUP BY 1
), pie AS (
    -- Hurlbert's PIE: (N/(N-1)) * (1 - sum p_i^2). The (N/(N-1)) factor is what makes this
    -- comparable across keys of different size; a plain Simpson/HHI drifts with N.
    -- nullif on every denominator: an aggregate inside a CASE is still evaluated for every
    -- row in the group, so `CASE WHEN n_tot3 > 1` alone does not protect the division.
    SELECT st.geo_key, st.n_subloc, st.n_subloc_ge3,
           CASE WHEN st.n_tot > 1 THEN
               (st.n_tot / (st.n_tot - 1))
               * (1 - sum((sub.c / nullif(st.n_tot, 0)) ^ 2)) END AS pie_subloc,
           CASE WHEN st.n_tot3 > 1 THEN
               (st.n_tot3 / (st.n_tot3 - 1))
               * (1 - sum((sub.c / nullif(st.n_tot3, 0)) ^ 2)
                        FILTER (WHERE sub.c >= {MIN_SUBLOC_PIE})) END AS pie_subloc_ge3,
           CASE WHEN st.n_tot_g > 1 THEN
               (st.n_tot_g / (st.n_tot_g - 1))
               * (1 - sum((sub.c_gated / nullif(st.n_tot_g, 0)) ^ 2)) END AS pie_subloc_gated
      FROM sub JOIN subtot st USING (geo_key)
     GROUP BY st.geo_key, st.n_subloc, st.n_subloc_ge3, st.n_tot, st.n_tot3, st.n_tot_g
), kd AS (
    -- Numerator and denominator must count the SAME objects or the "share" is not one:
    -- both sides count distinct primary_doc. (Counting distinct cas_doc over distinct
    -- primary_doc mixes two document populations and can exceed 1.0.)
    SELECT geo_key,
           count(DISTINCT cas_doc) FILTER (WHERE cas_kill > 0)::int AS kill_doc_count,
           count(DISTINCT primary_doc) FILTER (WHERE cas_kill > 0)::real
             / nullif(count(DISTINCT primary_doc), 0)               AS kill_doc_share,
           count(DISTINCT primary_doc) FILTER (WHERE cas_doc IS NOT NULL)::real
             / nullif(count(DISTINCT primary_doc), 0)               AS cas_doc_share,
           count(DISTINCT primary_doc) FILTER (
               WHERE cas_kill > 0 AND n_sources >= {GATE_MIN_OUTLETS})::real
             / nullif(count(DISTINCT primary_doc) FILTER (
               WHERE n_sources >= {GATE_MIN_OUTLETS}), 0)           AS kill_doc_share_gated
      FROM s GROUP BY 1
), vi AS (
    SELECT geo_key,
           count(*) FILTER (WHERE eventrootcode IN ({_VIOL}))::real
             / nullif(count(*), 0)                                  AS viol_share,
           count(*) FILTER (WHERE eventrootcode IN ({_VIOL18}))::real
             / nullif(count(*), 0)                                  AS viol18_share,
           count(*) FILTER (WHERE eventrootcode IN ({_VIOL})
                              AND n_sources >= {GATE_MIN_OUTLETS})::real
             / nullif(count(*) FILTER (
                 WHERE n_sources >= {GATE_MIN_OUTLETS}), 0)         AS viol_share_gated,
           min(hour_bucket) FILTER (
               WHERE eventrootcode IN ({_VIOL}))                    AS first_viol_bucket
      FROM s GROUP BY 1
), gwin AS (
    -- date_trunc is load-bearing: geo_hour.hour_bucket is truncated to the hour, but the
    -- horizon is the newest mention timestamp (e.g. :45). Generating from the raw horizon
    -- yields stamps matching no bucket, every n comes back 0 and every slope is exactly 0.
    -- Ends one hour BEFORE the truncated horizon, not at it: date_trunc('hour', horizon)
    -- names the hour bucket the horizon falls inside, which is only ever partially observed
    -- (horizon 12:15 -> bucket 12:00 holds 15 minutes of data, not 60). Fit through that
    -- bucket as a full hour and it reads as a cliff at the series' last point -- the one an
    -- OLS slope weights most -- which is what pinned nearly every key's phase at 'decaying'
    -- (56,746 of 56,749 keys, one build measured) regardless of any real trend.
    SELECT generate_series(
               date_trunc('hour', %(horizon)s::timestamptz) - interval '{GROWTH_BUCKETS} hours',
               date_trunc('hour', %(horizon)s::timestamptz) - interval '1 hour',
               interval '1 hour') AS b
), gtot AS (
    -- The grain-wide story total per hour: the DIURNAL NULL MODEL. Grain-wide story volume
    -- swings ~2.1x across a day on US/EU publishing hours alone, so a fixed 24-bucket window
    -- inherits whatever phase of that cycle the horizon lands in.
    SELECT hour_bucket, sum(n_stories)::double precision AS tot
      FROM {qualified('geo_hour')} WHERE grain = %(grain)s GROUP BY 1
), gser AS (
    -- Zero buckets MATERIALISED; ln(stories + 0.5) is the continuity correction that admits
    -- them at all.
    SELECT t.geo_key, gwin.b,
           coalesce(gh.n_stories, 0)::double precision AS n,
           coalesce(gt.tot, 0)::double precision       AS tot,
           extract(epoch FROM gwin.b - (date_trunc('hour', %(horizon)s::timestamptz)
                   - interval '{GROWTH_BUCKETS} hours')) / 3600.0 AS t
      FROM tot t CROSS JOIN gwin
      LEFT JOIN {qualified('geo_hour')} gh
             ON gh.grain = %(grain)s AND gh.geo_key = t.geo_key AND gh.hour_bucket = gwin.b
      LEFT JOIN gtot gt ON gt.hour_bucket = gwin.b
), gr AS (
    SELECT geo_key,
           regr_slope(ln(n + 0.5), t) AS slope,
           regr_r2(ln(n + 0.5), t)    AS r2,
           -- Detrended: the slope of the key's SHARE of the hour, so any component common to
           -- every key -- the diurnal cycle above all -- cancels exactly. `phase` reads THIS.
           regr_slope(ln(n + 0.5) - ln(tot + 0.5), t) AS slope_rel,
           regr_r2  (ln(n + 0.5) - ln(tot + 0.5), t)  AS r2_rel,
           sum(n) FILTER (WHERE t >= {GROWTH_BUCKETS} / 2) AS last12,
           sum(n) FILTER (WHERE t <  {GROWTH_BUCKETS} / 2) AS prev12
      FROM gser GROUP BY 1
)
INSERT INTO {qualified('situation')}
SELECT %(grain)s, t.geo_key,
       e.n_events, t.n_stories, t.n_docs,
       -- 1 growth. Doubling/halving/phase all read slope_rel, never the raw slope: the raw
       -- one answers "is GDELT publishing more right now", the detrended one answers "is
       -- this place growing relative to everywhere else" -- the question actually asked.
       gr.slope::real, gr.r2::real, gr.slope_rel::real, gr.r2_rel::real,
       CASE WHEN gr.slope_rel >  {PHASE_EPS} THEN (ln(2.0) /  gr.slope_rel)::real END,
       CASE WHEN gr.slope_rel < -{PHASE_EPS} THEN (ln(2.0) / -gr.slope_rel)::real END,
       CASE WHEN gr.slope_rel >  {PHASE_EPS} THEN 'growing'
            WHEN gr.slope_rel < -{PHASE_EPS} THEN 'decaying' ELSE 'flat' END,
       ((gr.last12 + 0.5) / (gr.prev12 + 0.5))::real,
       -- 2 diffusion
       pie.pie_subloc::real, pie.pie_subloc_ge3::real, pie.n_subloc, pie.n_subloc_ge3,
       -- 3 deadliness
       kd.kill_doc_share::real, kd.kill_doc_count, kd.cas_doc_share::real,
       -- 4 violence
       vi.viol_share::real, vi.viol18_share::real,
       CASE WHEN vi.first_viol_bucket IS NOT NULL
            THEN (extract(epoch FROM vi.first_viol_bucket - t.first_story_bucket)
                  / 3600.0)::real END,
       -- 5 source independence
       (t.n_echo::real        / nullif(t.n_stories, 0))::real,
       (t.n_independent::real / nullif(t.n_stories, 0))::real,
       -- gated recomputes
       t.n_stories_gated, pie.pie_subloc_gated::real,
       kd.kill_doc_share_gated::real, vi.viol_share_gated::real,
       -- percentile ranks within this grain, above the minimum sample only
       CASE WHEN t.n_stories >= {MIN_STORIES_SITUATION}
            THEN percent_rank() OVER (ORDER BY pie.pie_subloc NULLS FIRST)::real END,
       CASE WHEN t.n_stories >= {MIN_STORIES_SITUATION}
            THEN percent_rank() OVER (ORDER BY kd.kill_doc_share NULLS FIRST)::real END,
       CASE WHEN t.n_stories >= {MIN_STORIES_SITUATION}
            THEN percent_rank() OVER (ORDER BY vi.viol_share NULLS FIRST)::real END,
       CASE WHEN t.n_stories >= {MIN_STORIES_SITUATION}
            THEN percent_rank() OVER (ORDER BY gr.slope_rel NULLS FIRST)::real END,
       -- harm_k_score: mean of two percentile ranks, x100 to sit on harm_score's 0-100
       -- scale. Both inputs are DOCUMENT-FREQUENCY based, so unlike a Goldstein/quadclass
       -- score this cannot saturate on CAMEO event-code composition. Percentile ranks rather
       -- than raw shares because the two shares sit on different scales (means 0.153 vs
       -- 0.076) and averaging raw values would just weight toward the larger.
       CASE WHEN t.n_stories >= {MIN_STORIES_SITUATION}
            THEN (50.0 * (percent_rank() OVER (ORDER BY kd.kill_doc_share NULLS FIRST)
                          + percent_rank() OVER (ORDER BY vi.viol_share NULLS FIRST)))::real
       END,
       %(spec)s, now()
  FROM tot t
  JOIN ev_all e USING (geo_key)
  LEFT JOIN pie USING (geo_key)
  LEFT JOIN kd  USING (geo_key)
  LEFT JOIN vi  USING (geo_key)
  LEFT JOIN gr  USING (geo_key)
 ON CONFLICT (grain, geo_key) DO NOTHING;
"""


def build(conn, grains, horizon):
    """Create and populate hybrid_situation_metrics for each requested grain."""
    t0 = time.time()
    log.info("stage 6/6  situation: volume-orthogonal metrics (phase, diffusion, violence)")

    execute(conn, schema.SITUATION_DDL)
    total = 0
    for grain in grains:
        gt = time.time()
        n = execute(conn, _sql_for_grain(grain),
                    {"grain": grain, "horizon": horizon, "spec": HYBRID_SPEC_VERSION},
                    label=f"situation[{grain}]")
        conn.commit()
        log.info("    %-8s %10s keys  (%.1fs)", grain, f"{n:,}", time.time() - gt)
        total += n

    for ddl in schema.SITUATION_INDEXES:
        execute(conn, ddl)
    execute(conn, f"ANALYZE {qualified('situation')}")
    conn.commit()

    with conn.cursor() as cur:
        cur.execute(f"""SELECT phase, count(*) FROM {qualified('situation')}
                        WHERE phase IS NOT NULL GROUP BY 1 ORDER BY 1""")
        phases = cur.fetchall()
    if phases:
        log.info("    phase split: %s", ", ".join(f"{p}={c:,}" for p, c in phases))
    log.info("  situation    %12s rows  in %.1fs", f"{total:,}", time.time() - t0)
    return total
