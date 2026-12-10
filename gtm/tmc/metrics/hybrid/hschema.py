"""DDL for the hybrid_metrics schema.

Every table here is new and owned solely by this project. Nothing in this module names a
table outside hybrid_metrics except in a comment. Each stage drops and recreates its own
table, so a build is always reproducible from filtered_ecv2_prod.filtered_table (see
config.settings.FILTERED_SRC) and never edited in place.

Column naming carries the architecture:
  * bare names  (harm_score, velocity_mean, acceleration_peak, ...) are SET 2 v1.3 --
    the authoritative definition, and the ONLY definition of those quantities here.
  * cur_*       are the SET 1 operational current-window figures. They are counts and
    rates over a recent window, never a competing severity model: cur_severity_* is cut
    from SET 2's w(e).
"""

from tmc.metrics.hybrid.hsettings import HYBRID_SCHEMA, qualified

CREATE_SCHEMA = f"CREATE SCHEMA IF NOT EXISTS {HYBRID_SCHEMA}"


STORY_BASE_DDL = f"""
DROP TABLE IF EXISTS {qualified('story_base')} CASCADE;
CREATE TABLE {qualified('story_base')} (
    globaleventid     BIGINT      PRIMARY KEY,
    dateadded_ts      TIMESTAMPTZ NOT NULL,
    hour_bucket       TIMESTAMPTZ NOT NULL,
    event_day         DATE,
    geo_type          TEXT        NOT NULL,
    featureid         TEXT        NOT NULL,
    loc_key           TEXT        NOT NULL,
    adm1code          TEXT        NOT NULL,
    countrycode       TEXT        NOT NULL,
    fullname          TEXT        NOT NULL,
    lat               REAL,
    lon               REAL,
    is_point_location BOOLEAN     NOT NULL,
    actor1code        TEXT,
    actor2code        TEXT,
    eventcode         TEXT,   -- raw GDELT CAMEO eventcode (tmc source keeps CAMEO unchanged; the taxonomy is in category_id)
    eventrootcode     TEXT,   -- alteredeventrootcode
    -- taxonomy v4.1 label of the event (tmc.event_label: confidence-weighted vote of its in-scope articles)
    category_id       TEXT        NOT NULL,
    topic_id          TEXT        NOT NULL,
    domain_id         TEXT        NOT NULL,
    label_agreement   REAL,
    label_in_scope_articles INTEGER,
    quadclass         SMALLINT,
    goldsteinscale    REAL,
    n_mentions        INTEGER     NOT NULL DEFAULT 0,
    n_sources         INTEGER,
    tone_mean         REAL,
    observation_hours REAL,
    is_censored_24h   BOOLEAN,
    -- casualty readings: per-event, ceiling-clipped, strongest document only. NEVER summed.
    cas_doc           TEXT,
    cas_kill          INTEGER,
    cas_wound         INTEGER,
    cas_arrest        INTEGER,
    cas_affect        INTEGER,
    -- story identity (SET 2 v1.3 fix 1): the event's earliest mention document, plus one
    -- representative-event flag per grain, since the story key is grain-scoped.
    primary_doc       TEXT,
    story_ok_country  BOOLEAN NOT NULL DEFAULT FALSE,
    story_ok_adm1     BOOLEAN NOT NULL DEFAULT FALSE,
    story_ok_loc      BOOLEAN NOT NULL DEFAULT FALSE
);
"""

STORY_BASE_INDEXES = [
    f"CREATE INDEX m_story_loc_idx__build     ON {qualified('story_base')} (loc_key)",
    f"CREATE INDEX m_story_adm1_idx__build    ON {qualified('story_base')} (adm1code)",
    f"CREATE INDEX m_story_country_idx__build ON {qualified('story_base')} (countrycode)",
    f"CREATE INDEX m_story_hour_idx__build    ON {qualified('story_base')} (hour_bucket)",
    f"CREATE INDEX m_story_category_idx__build ON {qualified('story_base')} (category_id)",
]


GEO_HOUR_DDL = f"""
DROP TABLE IF EXISTS {qualified('geo_hour')} CASCADE;
CREATE TABLE {qualified('geo_hour')} (
    grain       TEXT        NOT NULL,
    geo_key     TEXT        NOT NULL,
    hour_bucket TIMESTAMPTZ NOT NULL,
    n_events    INTEGER     NOT NULL DEFAULT 0,
    n_stories   INTEGER     NOT NULL DEFAULT 0,
    n_mentions  INTEGER     NOT NULL DEFAULT 0,
    n_sources   INTEGER     NOT NULL DEFAULT 0,
    tone_sum    REAL,
    tone_mean   REAL,
    n1 INTEGER NOT NULL DEFAULT 0,
    n2 INTEGER NOT NULL DEFAULT 0,
    n3 INTEGER NOT NULL DEFAULT 0,
    n4 INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (grain, geo_key, hour_bucket)
);
"""


EVENT_METRICS_DDL = f"""
DROP TABLE IF EXISTS {qualified('event_metrics')} CASCADE;
CREATE TABLE {qualified('event_metrics')} (
    globaleventid    BIGINT PRIMARY KEY,
    -- SET 2 v1.3 w(e), PRE-DEDUP: computed per event without the grain-scoped casualty
    -- document dedup, which only has meaning across a whole geo key. The deduped form is
    -- what hybrid_geo_metrics aggregates; this column is for inspecting single events.
    w_pre_dedup      REAL,
    w_type_floor     REAL,     -- w_B: the Goldstein+quadclass floor, before casualty lift
    cas_term         REAL,     -- c: the casualty term, NULL when the event carries no reading
    severity_tier    TEXT,     -- 'A' = has casualty evidence, 'B' = type severity only
    severity_band    TEXT,     -- green / yellow / red, cut from w_pre_dedup
    -- per-event attention decay (SET 2 v1.3 fix 7)
    lambda           REAL,
    half_life_hours  REAL,
    fit_r2           REAL,
    n_buckets        INTEGER,
    n_buckets_fitted INTEGER,
    mention_count    INTEGER,
    decay_state      TEXT      -- decaying | growing | NULL when not fitted
);
"""

EVENT_METRICS_INDEXES = [
    f"CREATE INDEX m_evm_tier_idx__build ON {qualified('event_metrics')} (severity_tier)",
    f"CREATE INDEX m_evm_w_idx__build    ON {qualified('event_metrics')} (w_pre_dedup DESC NULLS LAST)",
]


GEO_METRICS_DDL = f"""
DROP TABLE IF EXISTS {qualified('geo_metrics')} CASCADE;
CREATE TABLE {qualified('geo_metrics')} (
    grain   TEXT NOT NULL,
    geo_key TEXT NOT NULL,

    -- identity / hierarchy
    name         TEXT,
    full_name    TEXT,
    parent_grain TEXT,
    parent_key   TEXT,
    country_code TEXT,
    country_name TEXT,
    adm1_code    TEXT,
    adm1_name    TEXT,
    lat REAL,
    lon REAL,
    is_point_location BOOLEAN,

    -- volume context
    n_events          INTEGER NOT NULL,
    n_stories         INTEGER,
    story_ratio       REAL,      -- events per story: GDELT's multi-parse inflation at this key
    n_mentions        BIGINT,
    n_sources         INTEGER,
    syndication_ratio REAL,
    observation_hours REAL,
    is_censored_24h   BOOLEAN,
    first_bucket      TIMESTAMPTZ,
    last_bucket       TIMESTAMPTZ,

    -- ===================== SET 2 CORE (authoritative, spec v1.3) =====================
    -- 1 velocity: ONE denominator (the whole build window) for every key, so keys are
    --   comparable. The per-key-lifetime variant is a labelled diagnostic, not the metric.
    velocity_mean        REAL,
    velocity_mean_active REAL,
    velocity_peak        REAL,
    velocity_story_mean  REAL,
    velocity_story_peak  REAL,
    -- 2 acceleration: trailing-only moving average, on the STORY series
    acceleration_peak   REAL,
    acceleration_trough REAL,
    -- 3 harm: a TAIL statistic (p95) within tier; tiers in separate columns so nothing can
    --   rank across them. NULL below MIN_TIER_A rather than a p95 of two events.
    harm_score                REAL,
    harm_mean_tier_a          REAL,
    harm_max_tier_a           REAL,
    type_severity_score       REAL,
    type_severity_mean        REAL,
    harm_component_g          REAL,
    harm_component_q          REAL,
    harm_component_c          REAL,
    severity_tier             TEXT,
    n_tier_a                  INTEGER,
    casualty_source_doc_count INTEGER,
    -- 4 events started
    started               INTEGER,
    started_deduped       INTEGER,
    started_deduped_cameo INTEGER,
    collapse_ratio        REAL,
    -- 5 tone
    tone_mean          REAL,
    tone_zscore_latest REAL,
    tone_zscore_peak   REAL,
    n_anomaly_buckets  INTEGER,
    -- 6 corr(tone, harm), within tier
    corr_tone_severity      REAL,
    corr_tone_severity_tier TEXT,
    n_events_corr           INTEGER,
    -- 7 half-life
    half_life_hours  REAL,
    lambda           REAL,
    fit_r2           REAL,
    n_events_fitted  INTEGER,
    n_events_growing REAL,
    -- 8 quad
    quad_score              REAL,
    conflict_share          REAL,
    material_conflict_share REAL,
    n1 INTEGER, n2 INTEGER, n3 INTEGER, n4 INTEGER,

    -- ============ SET 1 CONTRIBUTION: operational current-window view ================
    -- Counts and rates over a recent window only. cur_severity_* is cut from SET 2's
    -- w(e) -- this block never defines a second harm model.
    cur_window_hours        INTEGER,
    cur_window_start        TIMESTAMPTZ,
    cur_window_end          TIMESTAMPTZ,
    cur_n_events            INTEGER,
    cur_n_stories           INTEGER,
    cur_n_mentions          BIGINT,
    cur_events_per_hour     REAL,     -- operational activity rate, NOT spec velocity
    cur_stories_per_hour    REAL,
    cur_sev_green           INTEGER,
    cur_sev_yellow          INTEGER,
    cur_sev_red             INTEGER,
    cur_sev_red_share       REAL,
    cur_sev_mean            REAL,     -- mean w(e) in-window: an operational average, not harm_score
    cur_conflict_share      REAL,
    cur_material_conflict_share REAL,
    cur_tone_mean           REAL,

    core_methodology    TEXT NOT NULL,
    current_methodology TEXT NOT NULL,
    spec_version        TEXT NOT NULL,
    built_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (grain, geo_key)
);
"""

GEO_METRICS_INDEXES = [
    f"CREATE INDEX m_gm_harm_idx__build ON {qualified('geo_metrics')} "
    f"(grain, harm_score DESC NULLS LAST)",
    f"CREATE INDEX m_gm_vel_idx__build  ON {qualified('geo_metrics')} "
    f"(grain, velocity_mean DESC NULLS LAST)",
    f"CREATE INDEX m_gm_cur_idx__build  ON {qualified('geo_metrics')} "
    f"(grain, cur_n_events DESC NULLS LAST)",
    f"CREATE INDEX m_gm_name_idx__build ON {qualified('geo_metrics')} (lower(name))",
]


SITUATION_DDL = f"""
DROP TABLE IF EXISTS {qualified('situation')} CASCADE;
CREATE TABLE {qualified('situation')} (
    grain   TEXT NOT NULL,
    geo_key TEXT NOT NULL,

    n_events  INTEGER NOT NULL,
    n_stories INTEGER NOT NULL,
    n_docs    INTEGER,

    -- 1 growth / phase: measured on the key's SHARE of each hour, so the global diurnal
    --   publishing cycle cancels out and 'growing' means growing RELATIVE to everywhere else.
    growth_slope        REAL,
    growth_fit_r2       REAL,
    growth_slope_rel    REAL,
    growth_fit_r2_rel   REAL,
    doubling_time_hours REAL,
    halving_time_hours  REAL,
    phase               TEXT,
    growth_ratio_12h    REAL,

    -- 2 diffusion: Hurlbert PIE, unbiased in N (a plain HHI drifts with sample size and
    --   would smuggle volume back in).
    pie_subloc     REAL,
    pie_subloc_ge3 REAL,
    n_subloc       INTEGER,
    n_subloc_ge3   INTEGER,

    -- 3 deadliness: reporting FREQUENCY, not casualty magnitude -- sidesteps D-002/D-003.
    kill_doc_share REAL,
    kill_doc_count INTEGER,
    cas_doc_share  REAL,

    -- 4 violence on the CAMEO ladder: shares and timing, never the maximum rung reached.
    viol_share   REAL,
    viol18_share REAL,
    fpt19_hours  REAL,

    -- 5 source independence: the gate the rest of this table is checked against.
    echo_share              REAL,
    independent_story_share REAL,

    -- items 2-4 recomputed on the gated subset (stories carried by >= 2 outlets)
    n_stories_gated      INTEGER,
    pie_subloc_gated     REAL,
    kill_doc_share_gated REAL,
    viol_share_gated     REAL,

    -- percentile ranks within this grain, published beside the sub-scores
    pct_pie_subloc     REAL,
    pct_kill_doc_share REAL,
    pct_viol_share     REAL,
    pct_growth_slope   REAL,

    -- document-frequency severity: the mean of two percentile ranks, on a 0-100 scale so it
    -- sits beside harm_score. Cannot saturate on CAMEO event-code composition the way a
    -- Goldstein/quadclass score can.
    harm_k_score REAL,

    spec_version TEXT NOT NULL,
    built_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (grain, geo_key)
);
"""

SITUATION_INDEXES = [
    f"CREATE INDEX m_sit_pie_idx__build  ON {qualified('situation')} "
    f"(grain, pie_subloc DESC NULLS LAST)",
    f"CREATE INDEX m_sit_kill_idx__build ON {qualified('situation')} "
    f"(grain, kill_doc_share DESC NULLS LAST)",
    f"CREATE INDEX m_sit_hk_idx__build   ON {qualified('situation')} "
    f"(grain, harm_k_score DESC NULLS LAST)",
]


BUILD_LOG_DDL = f"""
CREATE TABLE IF NOT EXISTS {qualified('build_log')} (
    built_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    spec_version        TEXT NOT NULL,
    core_methodology    TEXT NOT NULL,
    current_methodology TEXT NOT NULL,
    horizon             TIMESTAMPTZ,
    window_start        TIMESTAMPTZ,
    days                INTEGER,
    current_window_hours INTEGER,
    stages              TEXT,
    grains              TEXT,
    counts              JSONB,
    runtime_s           REAL,
    PRIMARY KEY (built_at)
);
"""
