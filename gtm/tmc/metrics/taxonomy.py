"""New taxonomy metrics (PIPELINE.md stage 6), built from the hybrid build tables of the same build:

  m_event_base        one row per labelled, geolocated event in the build window: GDELT identity, location and CAMEO
                      fields, the taxonomy label (category/topic/domain) with its VOTE statistics (label_agreement =
                      winning category's share of the in-scope confidence weight; label_support_articles = in-scope
                      articles that voted; neither is a classifier probability, and the legacy names label_confidence /
                      n_articles carry the same values), labelled_at (when the event first had a label, from
                      event_label.first_labelled_at), observation_hours / is_censored_24h / cas_doc from story_base,
                      attention (mentions, outlets, tone) and the hybrid severity w(e) / band / tier (event_metrics),
                      plus the per-grain story flags.
  m_geo_taxonomy_metrics  per (grain, geo_key, level, taxon_id) for level in domain/topic/category, counted on STORIES
                      (the hybrid story-dedup flag of that grain): n_events, n_stories, share (of the key's stories),
                      harm_mean (mean w(e) over the stories), harm_p95, tone_mean (mention-weighted), n_mentions,
                      first/last hour bucket.
Both are written as <table>__build and swapped in with the hybrid tables (tmc.metrics.swap).
"""

import time

from config.settings import MODEL_VERSION
from tmc.metrics import event_map
from tmc.metrics.hybrid.hsettings import BUILD_SUFFIX, HYBRID_SCHEMA, get_logger, qualified
from tmc.metrics.hybrid.metric_weights import GRAINS

log = get_logger("taxonomy")
EVENT_BASE = f"{HYBRID_SCHEMA}.m_event_base{BUILD_SUFFIX}"
GEO_TAX = f"{HYBRID_SCHEMA}.m_geo_taxonomy_metrics{BUILD_SUFFIX}"
LEVELS = ("domain_id", "topic_id", "category_id")

def event_base_sql(target=None, story=None, metrics=None, schema=None, model_version=MODEL_VERSION):
    """DDL+CTAS for m_event_base. Parameters exist so the statement can be tested on small synthetic tables (see
    tests/test_event_base_build.py); the defaults are the real build tables. The statement contains no percent sign."""
    target = target or EVENT_BASE
    story = story or qualified('story_base')
    metrics = metrics or qualified('event_metrics')
    schema = schema or HYBRID_SCHEMA
    t = target.split(".")[-1]               # index names follow the table name; swap.py strips "__build" from both on the swap
    return f"""
DROP TABLE IF EXISTS {target};
CREATE TABLE {target} AS
SELECT b.globaleventid, b.dateadded_ts, b.hour_bucket, b.event_day,
       b.countrycode, b.adm1code, b.loc_key, b.featureid, b.fullname, b.lat, b.lon, b.is_point_location, b.geo_type,
       b.actor1code, b.actor2code, b.eventcode, b.eventrootcode, b.quadclass, b.goldsteinscale,
       b.domain_id, b.topic_id, b.category_id,
       b.label_agreement, b.label_in_scope_articles AS label_support_articles,
       b.label_agreement AS label_confidence, b.label_in_scope_articles AS n_articles,
       el.first_labelled_at AS labelled_at,
       b.n_mentions, b.n_sources, b.tone_mean, b.primary_doc,
       b.observation_hours, b.is_censored_24h, b.cas_doc,
       b.cas_kill, b.cas_wound, b.cas_arrest, b.cas_affect,
       em.w_pre_dedup AS w, em.severity_tier, em.severity_band, em.half_life_hours, em.decay_state,
       b.story_ok_country, b.story_ok_adm1, b.story_ok_loc
  FROM {story} b
  LEFT JOIN {metrics} em USING (globaleventid)
  LEFT JOIN {schema}.event_label el ON el.globaleventid = b.globaleventid AND el.model_version = '{model_version}'
                                   AND el.gate_version = (SELECT gate_version FROM {schema}.gate_config WHERE is_active);
ALTER TABLE {target} ADD PRIMARY KEY (globaleventid);
CREATE INDEX {t}_country_idx ON {target} (countrycode);
CREATE INDEX {t}_category_idx ON {target} (category_id);
CREATE INDEX {t}_hour_idx ON {target} (hour_bucket);
COMMENT ON COLUMN {target}.category_id IS 'Taxonomy label of the EVENT: the winning category of a confidence-weighted vote over the labels the A0r model gave to its in-scope linked articles. Not an event-level classification.';
COMMENT ON COLUMN {target}.label_agreement IS 'Winning category share of the in-scope article confidence weight (0..1). A vote agreement measure, NOT a classifier probability and NOT classifier provenance.';
COMMENT ON COLUMN {target}.label_support_articles IS 'Number of in-scope linked articles that voted for this event label (the supporting article count).';
COMMENT ON COLUMN {target}.label_confidence IS 'LEGACY NAME of label_agreement (same value). It is a vote agreement share, not a model confidence.';
COMMENT ON COLUMN {target}.n_articles IS 'LEGACY NAME of label_support_articles (same value): in-scope articles behind the label, not all linked articles.';
COMMENT ON COLUMN {target}.labelled_at IS 'When the event first had a taxonomy label (event_label.first_labelled_at, processing time UTC). Not the time of the event.';
COMMENT ON COLUMN {target}.observation_hours IS 'Hours between the event dateadded and the build horizon; changes with every build.';
COMMENT ON COLUMN {target}.is_censored_24h IS 'TRUE when the event was observed for less than 24 hours at the build horizon.';
COMMENT ON COLUMN {target}.cas_doc IS 'The document the casualty reading came from; NULL when the event has no casualty reading.';
"""


EVENT_BASE_SQL = event_base_sql()

GEO_TAX_DDL = f"""
DROP TABLE IF EXISTS {GEO_TAX};
CREATE TABLE {GEO_TAX} (
    grain        TEXT    NOT NULL,
    geo_key      TEXT    NOT NULL,
    level        TEXT    NOT NULL,      -- domain | topic | category
    taxon_id     TEXT    NOT NULL,
    n_events     INTEGER NOT NULL,
    n_stories    INTEGER NOT NULL,
    share        REAL,                  -- n_stories / all labelled stories at (grain, geo_key)
    harm_mean    REAL,                  -- mean w(e) over the stories
    harm_p95     REAL,
    tone_mean    REAL,                  -- mention-weighted mean tone over the stories
    n_mentions   BIGINT,
    first_bucket TIMESTAMPTZ,
    last_bucket  TIMESTAMPTZ,
    built_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (grain, geo_key, level, taxon_id)
);
"""

GEO_TAX_SQL = """
WITH b AS (
    SELECT {key} AS geo_key, {lvl} AS taxon_id, {story} AS is_story, e.globaleventid, e.hour_bucket, e.n_mentions, e.tone_mean, e.w
      FROM {eb} e WHERE {filt}
), tot AS (SELECT geo_key, count(*) FILTER (WHERE is_story) AS n_st FROM b GROUP BY 1)
INSERT INTO {gt} (grain, geo_key, level, taxon_id, n_events, n_stories, share, harm_mean, harm_p95, tone_mean, n_mentions, first_bucket, last_bucket)
SELECT %(grain)s, b.geo_key, %(level)s, b.taxon_id, count(*), count(*) FILTER (WHERE b.is_story),
       (count(*) FILTER (WHERE b.is_story))::real / nullif(t.n_st, 0),
       avg(b.w) FILTER (WHERE b.is_story),
       percentile_cont(0.95) WITHIN GROUP (ORDER BY b.w) FILTER (WHERE b.is_story AND b.w IS NOT NULL),
       sum(b.tone_mean * b.n_mentions) FILTER (WHERE b.is_story AND b.tone_mean IS NOT NULL)
         / nullif(sum(b.n_mentions) FILTER (WHERE b.is_story AND b.tone_mean IS NOT NULL), 0),
       sum(b.n_mentions), min(b.hour_bucket), max(b.hour_bucket)
  FROM b JOIN tot t USING (geo_key)
 GROUP BY b.geo_key, b.taxon_id, t.n_st
"""


def validate(conn, event_base=None, story=None):
    """Post-build invariants of m_event_base (run before the swap; a violation fails the build). -> dict of measured counts"""
    event_base = event_base or EVENT_BASE
    story = story or qualified('story_base')
    with conn.cursor() as cur:
        cur.execute(f"""SELECT (SELECT count(*) FROM {event_base}) AS eb, (SELECT count(*) FROM {story}) AS sb,
              count(*) FILTER (WHERE e.labelled_at IS NULL) AS labelled_at_null,
              count(*) FILTER (WHERE e.observation_hours IS NULL OR e.is_censored_24h IS NULL) AS obs_null,
              count(*) FILTER (WHERE e.is_censored_24h IS DISTINCT FROM (e.observation_hours < 24)) AS censored_inconsistent,
              count(*) FILTER (WHERE (e.cas_doc IS NULL) = (e.cas_kill IS NOT NULL OR e.cas_wound IS NOT NULL OR e.cas_arrest IS NOT NULL OR e.cas_affect IS NOT NULL)) AS cas_doc_inconsistent,
              count(*) FILTER (WHERE e.observation_hours IS DISTINCT FROM s.observation_hours OR e.is_censored_24h IS DISTINCT FROM s.is_censored_24h
                                  OR e.cas_doc IS DISTINCT FROM s.cas_doc) AS propagation_mismatch,
              count(*) FILTER (WHERE e.label_agreement IS NULL OR e.label_agreement <= 0 OR e.label_agreement > 1.000001
                                  OR e.label_support_articles IS NULL OR e.label_support_articles < 1
                                  OR e.label_agreement IS DISTINCT FROM e.label_confidence OR e.label_support_articles IS DISTINCT FROM e.n_articles) AS label_fields_invalid
         FROM {event_base} e JOIN {story} s USING (globaleventid)""")
        names = [d.name for d in cur.description]
        r = dict(zip(names, cur.fetchone()))
    problems = []
    if r["eb"] != r["sb"]:
        problems.append(f"m_event_base has {r['eb']} rows but story_base {r['sb']}")
    problems += [f"{k} = {r[k]}" for k in names[2:] if r[k]]
    if problems:
        raise RuntimeError(f"m_event_base validation failed: {problems}")
    return r


def build(conn, grains):
    """Build both taxonomy tables in the caller's transaction (caller commits). -> counts"""
    t0 = time.time()
    with conn.cursor() as cur:
        cur.execute(EVENT_BASE_SQL)
        cur.execute(f"SELECT count(*) AS n FROM {EVENT_BASE}")
        n_eb = cur.fetchone()[0]
        cur.execute(GEO_TAX_DDL)
        n_gt = 0
        for g in grains:
            key, filt, story, _ = GRAINS[g]
            for lvl in LEVELS:
                cur.execute(GEO_TAX_SQL.format(key=key, filt=filt, story=story, lvl=lvl, eb=EVENT_BASE, gt=GEO_TAX),
                            dict(grain=g, level=lvl.replace("_id", "")))
                n_gt += cur.rowcount
        cur.execute(f"CREATE INDEX m_gtm_share_idx{BUILD_SUFFIX} ON {GEO_TAX} (grain, level, share DESC NULLS LAST)")
        cur.execute(f"ANALYZE {EVENT_BASE}; ANALYZE {GEO_TAX}")
    checks = validate(conn)                          # fails the whole build (before the swap) when a field is missing or inconsistent
    em = event_map.build(conn, EVENT_BASE)           # article x place placement table (tmc/metrics/event_map.py)
    log.info("taxonomy: event_base %d rows, geo_taxonomy_metrics %d rows, event_map %d rows (%.1fs)", n_eb, n_gt, em["rows"], time.time() - t0)
    return dict(event_base=n_eb, geo_taxonomy_metrics=n_gt, event_map=em["rows"], event_map_articles=em["articles"],
                event_base_checks={k: v for k, v in checks.items() if k not in ("eb", "sb")})
