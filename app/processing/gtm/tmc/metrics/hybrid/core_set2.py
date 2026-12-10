"""SET 2 CORE: the authoritative eight metrics, spec v1.3.

This module holds the SQL for everything the hybrid treats as intelligence-grade. SET 1's
v1.2 forms of these quantities are not implemented anywhere in this project -- for each one
below, v1.2 had a measured defect that made it either incomparable across keys or actively
misleading. docs/METHODOLOGY.md carries the full table with the numbers.

  1 velocity      one common denominator (the whole build window) for every key
  2 acceleration  trailing-only moving average, on the STORY series
  3 harm          p95 WITHIN tier, tiers in separate columns, NULL below MIN_TIER_A
  4 started       story-key dedup (the CAMEO-tuple form is kept only as an audit column)
  5 tone z-score  24 trailing buckets excluding the current one, sigma-floored
  6 correlation   computed within one tier, above a minimum sample
  7 half-life     median of per-event fits, published with its r2
  8 quad          net cooperation/conflict lean and the two conflict shares

Convention throughout: a metric below its minimum sample emits NULL, never 0. A zero means
"measured, and it was zero"; a NULL means "not enough evidence to answer".
"""

from tmc.metrics.hybrid.metric_weights import (
    ALPHA, BETA, GAMMA, MIN_ACCEL_RUN, MIN_EVENTS_ACCEL, MIN_EVENTS_CORR, MIN_MENTIONS_BUCKET,
    MIN_TIER_A, SIGMA_FLOOR, Z_ANOMALY, Z_WINDOW, ACCEL_SMOOTH_BUCKETS,
)
from tmc.metrics.hybrid.hsettings import DOMAIN_RE, FILTERED_SRC, qualified
from tmc.metrics.hybrid import severity

# The casualty gate at KEY grain: a casualty document counts ONCE per key, even though it is
# attributed to ~7 events on average. Without this one report inflates a key's harm many
# times over. The survivor is the STRONGEST reading, matching what the per-event stage picks.
CAS_OK_SQL = """
    (cas_doc IS NOT NULL
     AND (cas_kill IS NOT NULL OR cas_wound IS NOT NULL
          OR cas_arrest IS NOT NULL OR cas_affect IS NOT NULL)
     AND row_number() OVER (
             PARTITION BY geo_key, cas_doc
             ORDER BY ( ln(1 + coalesce(cas_kill,   0))
                      + 0.50 * ln(1 + coalesce(cas_wound,  0))
                      + 0.25 * ln(1 + coalesce(cas_arrest, 0))
                      + 0.10 * ln(1 + coalesce(cas_affect, 0)) ) DESC,
                      globaleventid) = 1)
"""


def core_cte_sql():
    """The CTE chain computing every SET 2 core metric for one grain.

    Placeholders the caller must format: {key}, {filt}, {story}.
    Named parameters it expects: %(grain)s, %(horizon)s.
    """
    w_expr = severity.w_from_components_sql("w_b", "c")
    return f"""
ev AS (
    SELECT {{key}} AS geo_key, b.*
      FROM {qualified('story_base')} b
     WHERE {{filt}}
), ev_dedup AS (
    -- grain-scoped casualty dedup (see CAS_OK_SQL)
    SELECT ev.*, {CAS_OK_SQL} AS cas_ok
      FROM ev
), ev_w AS (
    SELECT geo_key, globaleventid, tone_mean, n_mentions, cas_doc, cas_ok,
           {{story}} AS story_ok,
           actor1code, actor2code, eventcode, geo_type, featureid, event_day,
           quadclass, is_point_location, observation_hours, is_censored_24h,
           greatest(0, -goldsteinscale) / 10.0 AS g,
           CASE quadclass WHEN 4 THEN 1.0 WHEN 3 THEN 0.6
                          WHEN 2 THEN 0.1 ELSE 0.0 END AS q,
           CASE WHEN cas_ok THEN least(1.0,
                  ( ln(1 + coalesce(cas_kill,   0))
                  + 0.50 * ln(1 + coalesce(cas_wound,  0))
                  + 0.25 * ln(1 + coalesce(cas_arrest, 0))
                  + 0.10 * ln(1 + coalesce(cas_affect, 0)) )
                  / {severity.CAS_LOG_DENOM} )
           END AS c
      FROM ev_dedup
), ev_score AS (
    SELECT *,
           CASE WHEN c IS NOT NULL THEN 'A' ELSE 'B' END AS tier,
           ({ALPHA} * g + {BETA} * q) / {ALPHA + BETA}    AS w_b,
           -- w = w_B + gamma*c*(1 - w_B): monotone in c, exactly w_B at c = 0.
           (({ALPHA} * g + {BETA} * q) / {ALPHA + BETA})
             + {GAMMA} * coalesce(c, 0)
               * (1 - ({ALPHA} * g + {BETA} * q) / {ALPHA + BETA}) AS w
      FROM ev_w
), agg AS (
    SELECT geo_key,
           count(*)::int                            AS n_events,
           count(*) FILTER (WHERE story_ok)::int    AS n_stories,
           sum(n_mentions)::bigint                  AS n_mentions,
           max(observation_hours)                   AS observation_hours,
           bool_or(is_censored_24h)                 AS is_censored_24h,
           bool_or(is_point_location)               AS is_point_location,
           -- 3 harm: severity of a situation is a TAIL property. A mean drops when a place
           -- gets diplomatically busy, so one massacre among 1,000 routine mentions scores
           -- near zero. p95 within tier; the tiers never share a column.
           (100.0 * percentile_cont(0.95) WITHIN GROUP (ORDER BY w)
                      FILTER (WHERE tier = 'A'))::real   AS harm_p95_a,
           (100.0 * avg(w) FILTER (WHERE tier = 'A'))::real AS harm_mean_a,
           (100.0 * max(w) FILTER (WHERE tier = 'A'))::real AS harm_max_a,
           (100.0 * percentile_cont(0.95) WITHIN GROUP (ORDER BY w)
                      FILTER (WHERE tier = 'B'))::real   AS type_sev_p95_b,
           (100.0 * avg(w) FILTER (WHERE tier = 'B'))::real AS type_sev_mean_b,
           avg(g)::real                             AS harm_component_g,
           avg(q)::real                             AS harm_component_q,
           avg(c)::real                             AS harm_component_c,
           count(*) FILTER (WHERE tier = 'A')::int  AS n_tier_a,
           count(DISTINCT cas_doc) FILTER (WHERE cas_ok)::int AS casualty_source_doc_count,
           count(DISTINCT globaleventid)::int       AS started,
           -- 4 started_deduped is the STORY count. The CAMEO tuple below collapses barely at
           -- all (it groups by the very fields the multi-parse varies), kept for audit only.
           count(*) FILTER (WHERE story_ok)::int    AS started_deduped,
           count(DISTINCT (actor1code, actor2code, eventcode,
                           geo_type, featureid, event_day))::int AS started_deduped_cameo,
           avg(tone_mean)::real                     AS tone_mean,
           count(*) FILTER (WHERE quadclass = 1)::int AS n1,
           count(*) FILTER (WHERE quadclass = 2)::int AS n2,
           count(*) FILTER (WHERE quadclass = 3)::int AS n3,
           count(*) FILTER (WHERE quadclass = 4)::int AS n4,
           -- 6 correlation WITHIN tier: a mixed-tier r partly measures which tier events
           -- fell into rather than the tone/harm relationship itself.
           corr(w, tone_mean) FILTER (WHERE tier = 'A') AS corr_a,
           corr(w, tone_mean) FILTER (WHERE tier = 'B') AS corr_b,
           count(*) FILTER (WHERE tier = 'A' AND tone_mean IS NOT NULL)::int AS n_corr_a,
           count(*) FILTER (WHERE tier = 'B' AND tone_mean IS NOT NULL)::int AS n_corr_b
      FROM ev_score
     GROUP BY geo_key
), hr AS (
    SELECT geo_key,
           min(hour_bucket) AS first_bucket,
           max(hour_bucket) AS last_bucket,
           max(n_events)::real  AS velocity_peak,
           sum(n_events)::real  AS ev_total,
           max(n_stories)::real AS velocity_story_peak,
           sum(n_stories)::real AS story_total
      FROM {qualified('geo_hour')}
     WHERE grain = %(grain)s
     GROUP BY geo_key
), win AS (
    -- 1 velocity: ONE denominator for every key in the build. Dividing each key by its own
    -- first-seen time makes a key first seen yesterday and one present all window into two
    -- different statistics sharing a column name.
    SELECT min(hour_bucket) AS w0 FROM {qualified('geo_hour')} WHERE grain = %(grain)s
), src AS (
    -- Distinct outlets do not sum across events or hours, so this needs its own aggregation.
    -- n_sources is the outlet DOMAIN count: the source table has no mentionsourcename
    -- column, mentionidentifier is a URL, and DOMAIN_RE parses its domain.
    SELECT b.geo_key,
           count(*)::bigint                                                      AS n_mentions_src,
           count(DISTINCT substring(m.mentionidentifier from '{DOMAIN_RE}'))::int AS n_sources
      FROM {FILTERED_SRC} m
      JOIN (SELECT globaleventid, {{key}} AS geo_key
              FROM {qualified('story_base')} WHERE {{filt}}) b
        ON b.globaleventid = m.globaleventid
     WHERE m.mentionidentifier <> ''
     GROUP BY 1
), elig AS (
    -- Gap-fill only where acceleration / z-score can legally be emitted.
    SELECT h.geo_key, h.first_bucket
      FROM hr h JOIN agg a USING (geo_key)
     WHERE a.n_events >= {MIN_EVENTS_ACCEL}
), filled AS (
    SELECT e.geo_key, gs.b AS hour_bucket,
           coalesce(gh.n_events, 0)::double precision  AS v,
           coalesce(gh.n_stories, 0)::double precision AS vst,
           coalesce(gh.n_mentions, 0) AS nm,
           gh.tone_mean
      FROM elig e
      CROSS JOIN LATERAL generate_series(e.first_bucket, %(horizon)s::timestamptz,
                                         interval '1 hour') AS gs(b)
      LEFT JOIN {qualified('geo_hour')} gh
             ON gh.grain = %(grain)s AND gh.geo_key = e.geo_key AND gh.hour_bucket = gs.b
), smoothed AS (
    -- 2 acceleration. TRAILING window, not centred: a centred average followed by lag()
    -- puts bucket t+1 into a(t), one hour of look-ahead -- fine retrospectively, invalid for
    -- a streaming loop. And the series is STORIES: on raw event rows, acceleration rises
    -- when GDELT's parser emits more tuples from one article, which is a property of the
    -- NLP pipeline, not of the world.
    SELECT geo_key, hour_bucket, vst AS v,
           avg(vst) OVER (PARTITION BY geo_key ORDER BY hour_bucket
                          ROWS BETWEEN {ACCEL_SMOOTH_BUCKETS - 1} PRECEDING
                                   AND CURRENT ROW) AS vs,
           count(*) FILTER (WHERE vst > 0) OVER (
                          PARTITION BY geo_key ORDER BY hour_bucket
                          ROWS BETWEEN {ACCEL_SMOOTH_BUCKETS - 1} PRECEDING
                                   AND CURRENT ROW) AS run3
      FROM filled
), accel AS (
    SELECT geo_key,
           max(vs - prev)::real AS acceleration_peak,
           min(vs - prev)::real AS acceleration_trough
      FROM (SELECT geo_key, vs, run3,
                   lag(vs) OVER (PARTITION BY geo_key ORDER BY hour_bucket) AS prev
              FROM smoothed) d
     WHERE prev IS NOT NULL
     GROUP BY geo_key
    HAVING max(run3) >= {MIN_ACCEL_RUN}
), zs AS (
    SELECT geo_key, hour_bucket, nm, tone_mean,
           avg(tone_mean)         OVER w AS mu,
           stddev_samp(tone_mean) OVER w AS sd,
           count(tone_mean)       OVER w AS nw
      FROM filled
    WINDOW w AS (PARTITION BY geo_key ORDER BY hour_bucket
                 ROWS BETWEEN {Z_WINDOW} PRECEDING AND 1 PRECEDING)
), zcalc AS (
    -- 5 the trailing window EXCLUDES the current bucket, so a point cannot inflate its own
    -- baseline. The sigma floor stops near-constant-tone keys producing |z| in the hundreds.
    SELECT geo_key, hour_bucket,
           (tone_mean - mu) / greatest(coalesce(sd, 0), {SIGMA_FLOOR}) AS z
      FROM zs
     WHERE tone_mean IS NOT NULL
       AND nm >= {MIN_MENTIONS_BUCKET}
       AND nw = {Z_WINDOW}
), zagg AS (
    SELECT geo_key,
           (array_agg(z ORDER BY hour_bucket DESC))[1]::real  AS tone_zscore_latest,
           max(abs(z))::real                                  AS tone_zscore_peak,
           count(*) FILTER (WHERE abs(z) >= {Z_ANOMALY})::int AS n_anomaly_buckets
      FROM zcalc
     GROUP BY geo_key
), dec AS (
    -- 7 half-life: median across this key's fitted events, published with its r2.
    SELECT e.geo_key,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY d.half_life_hours)
               FILTER (WHERE d.half_life_hours IS NOT NULL)     AS hl,
           avg(d.lambda) FILTER (WHERE d.decay_state = 'decaying') AS lam,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY d.fit_r2)
               FILTER (WHERE d.fit_r2 IS NOT NULL)              AS r2,
           count(*) FILTER (WHERE d.decay_state = 'decaying')::int AS n_fitted,
           count(*) FILTER (WHERE d.decay_state = 'growing')::int  AS n_growing
      FROM ev e
      JOIN {qualified('event_metrics')} d USING (globaleventid)
     GROUP BY e.geo_key
)"""


def core_select_sql():
    """The SELECT list producing the core columns, in hybrid_geo_metrics order."""
    return f"""
       a.n_events, a.n_stories,
       (a.n_events::real / nullif(a.n_stories, 0))::real,
       a.n_mentions, src.n_sources,
       (src.n_mentions_src::real / nullif(src.n_sources, 0))::real,
       a.observation_hours, a.is_censored_24h,
       hr.first_bucket, hr.last_bucket,
       -- 1 velocity (common window denominator), then v1.2's per-key form as a diagnostic
       (hr.ev_total / greatest(1, extract(epoch FROM %(horizon)s::timestamptz
                                          - win.w0) / 3600.0 + 1))::real,
       (hr.ev_total / greatest(1, extract(epoch FROM %(horizon)s::timestamptz
                                          - hr.first_bucket) / 3600.0 + 1))::real,
       hr.velocity_peak,
       (hr.story_total / greatest(1, extract(epoch FROM %(horizon)s::timestamptz
                                             - win.w0) / 3600.0 + 1))::real,
       hr.velocity_story_peak,
       -- 2 acceleration
       ac.acceleration_peak, ac.acceleration_trough,
       -- 3 harm: NULL below the minimum Tier-A sample, so a p95 of two events cannot rank
       CASE WHEN a.n_tier_a >= {MIN_TIER_A} THEN a.harm_p95_a END,
       a.harm_mean_a, a.harm_max_a,
       a.type_sev_p95_b, a.type_sev_mean_b,
       a.harm_component_g, a.harm_component_q, a.harm_component_c,
       CASE WHEN a.n_tier_a > 0 THEN 'A' ELSE 'B' END,
       a.n_tier_a, a.casualty_source_doc_count,
       -- 4 events started
       a.started, a.started_deduped, a.started_deduped_cameo,
       (a.started::real / nullif(a.started_deduped, 0))::real,
       -- 5 tone
       a.tone_mean, z.tone_zscore_latest, z.tone_zscore_peak,
       coalesce(z.n_anomaly_buckets, 0),
       -- 6 correlation: report the tier with more events, above the minimum sample only
       CASE WHEN a.n_corr_a >= a.n_corr_b AND a.n_corr_a >= {MIN_EVENTS_CORR}
            THEN a.corr_a::real
            WHEN a.n_corr_b >  a.n_corr_a AND a.n_corr_b >= {MIN_EVENTS_CORR}
            THEN a.corr_b::real END,
       CASE WHEN a.n_corr_a >= a.n_corr_b AND a.n_corr_a >= {MIN_EVENTS_CORR} THEN 'A'
            WHEN a.n_corr_b >  a.n_corr_a AND a.n_corr_b >= {MIN_EVENTS_CORR} THEN 'B' END,
       greatest(a.n_corr_a, a.n_corr_b),
       -- 7 half-life
       dec.hl::real, dec.lam::real, dec.r2::real,
       coalesce(dec.n_fitted, 0), coalesce(dec.n_growing, 0),
       -- 8 quad
       ((a.n1 + a.n2 - a.n3 - a.n4)::real
          / nullif(a.n1 + a.n2 + a.n3 + a.n4, 0))::real,
       ((a.n3 + a.n4)::real / nullif(a.n1 + a.n2 + a.n3 + a.n4, 0))::real,
       (a.n4::real / nullif(a.n1 + a.n2 + a.n3 + a.n4, 0))::real,
       a.n1, a.n2, a.n3, a.n4"""
