"""SET 1 CONTRIBUTION: the operational current-window view.

What SET 1 contributes to this hybrid is a POINT OF VIEW, not a second metric model: the
"what is happening right now" slice that the authoritative SET 2 metrics deliberately do not
give you. SET 2's numbers are whole-window statistics (a p95 over months, a velocity divided
by the entire build window) -- excellent for ranking places, useless for answering "is
anything happening in this city today".

So this block supplies counts and rates over a recent window only, and nothing else:

    cur_n_events / cur_n_stories / cur_n_mentions   raw operational volume
    cur_events_per_hour / cur_stories_per_hour      activity rate in-window
    cur_sev_green / yellow / red / red_share        severity MIX in-window
    cur_sev_mean                                    mean w(e) in-window
    cur_conflict_share / cur_material_conflict_share
    cur_tone_mean

THE RULE THAT KEEPS THIS FROM BECOMING A SECOND METHODOLOGY:

  * Every severity figure here is cut from SET 2's w(e) (pipeline.metrics.severity), read
    straight out of hybrid_event_metrics. This block never re-derives harm.

  * Nothing here is called velocity, acceleration or harm. The activity rate is
    `cur_events_per_hour`, and it is an operational rate over a 24-hour window -- NOT the
    spec's velocity metric, which has one common denominator across the whole build and is
    the only thing in this project entitled to that name.

  * These columns are never ranked against SET 2's. A place with a high cur_events_per_hour
    is busy today; a place with a high harm_score is dangerous. They answer different
    questions and the API keeps them in separate blocks for exactly that reason.

Window width is config (CURRENT_WINDOW_HOURS, default 24), measured back from the build
horizon rather than wall-clock now(), so a rebuild of the same data gives the same answer.
"""

from tmc.metrics.hybrid.hsettings import qualified

# The severity band split is computed from hybrid_event_metrics.severity_band, which was
# itself cut from SET 2's w(e) -- see the module docstring. Bands are configuration
# (TIER_YELLOW / TIER_RED); the underlying weight is not.
CURRENT_CTE_SQL = f"""
cur AS (
    SELECT {{key}} AS geo_key,
           count(*)::int                                          AS cur_n_events,
           count(*) FILTER (WHERE {{story}})::int                  AS cur_n_stories,
           sum(b.n_mentions)::bigint                              AS cur_n_mentions,
           count(*) FILTER (WHERE em.severity_band = 'green')::int  AS cur_sev_green,
           count(*) FILTER (WHERE em.severity_band = 'yellow')::int AS cur_sev_yellow,
           count(*) FILTER (WHERE em.severity_band = 'red')::int    AS cur_sev_red,
           avg(em.w_pre_dedup)::real                              AS cur_sev_mean,
           avg(b.tone_mean)::real                                 AS cur_tone_mean,
           count(*) FILTER (WHERE b.quadclass IN (3, 4))::real
             / nullif(count(*) FILTER (WHERE b.quadclass BETWEEN 1 AND 4), 0)
                                                                  AS cur_conflict_share,
           count(*) FILTER (WHERE b.quadclass = 4)::real
             / nullif(count(*) FILTER (WHERE b.quadclass BETWEEN 1 AND 4), 0)
                                                        AS cur_material_conflict_share
      FROM {qualified('story_base')} b
      LEFT JOIN {qualified('event_metrics')} em USING (globaleventid)
     WHERE {{filt}}
       AND b.hour_bucket > %(cur_start)s::timestamptz
       AND b.hour_bucket <= %(horizon)s::timestamptz
     GROUP BY 1
)"""


def current_select_sql():
    """The SELECT list producing the cur_* columns, in hybrid_geo_metrics order.

    Keys absent from the current window are a legitimate, meaningful zero -- the place
    exists and nothing happened there today -- so the counts coalesce to 0 rather than NULL.
    The shares stay NULL, because "no events" gives no basis for a share.
    """
    return """
       %(cur_hours)s::int,
       %(cur_start)s::timestamptz,
       %(horizon)s::timestamptz,
       coalesce(cur.cur_n_events, 0),
       coalesce(cur.cur_n_stories, 0),
       coalesce(cur.cur_n_mentions, 0),
       (coalesce(cur.cur_n_events, 0)::real  / %(cur_hours)s::real)::real,
       (coalesce(cur.cur_n_stories, 0)::real / %(cur_hours)s::real)::real,
       coalesce(cur.cur_sev_green, 0),
       coalesce(cur.cur_sev_yellow, 0),
       coalesce(cur.cur_sev_red, 0),
       (cur.cur_sev_red::real / nullif(cur.cur_sev_green
                                       + cur.cur_sev_yellow
                                       + cur.cur_sev_red, 0))::real,
       cur.cur_sev_mean,
       cur.cur_conflict_share,
       cur.cur_material_conflict_share,
       cur.cur_tone_mean"""
