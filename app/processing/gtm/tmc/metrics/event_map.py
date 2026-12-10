"""tmc.m_event_map: the article-centric placement table behind the S2 map (one row per ARTICLE per PLACE).

A news article (its primary document URL) usually produces several GDELT events, and each event has up to three
places: its action location and the locations of actor 1 and actor 2. The S2 map used to place an event at its action
location only. Here an article is placed at EVERY point place of EVERY one of its events (types 3 = city, 4 = ADM1),
each place once -- no duplicates:

  * one row per (primary_doc, loc_key): the same place coming from several events, roles, or actors is kept once, the
    action location winning over actor 1 over actor 2 (place_role);
  * severity / label / attention are the article's REPRESENTATIVE event's -- the one with the highest hybrid severity w
    (ties: most mentions, then lowest id) -- so one article has one consistent colour, count and category everywhere;
  * the place columns (loc_key, lat, lon, countrycode, adm1code, fullname, geo_type) are the PLACE's own, so the
    country filter and the map position follow the place, while time (hour_bucket) and category follow the article.

The columns that S2 queries read keep the names they have in m_event_base, so the S2 taxonomy backend only swaps the
table name. place rows are a pure function of m_event_base + raw GDELT events, and the table is rebuilt (and swapped in
atomically with the other metrics tables) on every metrics build.
"""

import time

from tmc.metrics.hybrid.hsettings import BUILD_SUFFIX, HYBRID_SCHEMA, get_logger

log = get_logger("event_map")
EVENT_MAP = f"{HYBRID_SCHEMA}.m_event_map{BUILD_SUFFIX}"
NUM = r"^-?[0-9]+(\.[0-9]+)?$"

# attributes taken from the article's representative event (names as in m_event_base)
REP_COLS = ("globaleventid", "dateadded_ts", "hour_bucket", "event_day", "actor1code", "actor2code", "eventcode",
            "eventrootcode", "quadclass", "goldsteinscale", "domain_id", "topic_id", "category_id", "label_confidence",
            "n_articles", "n_mentions", "n_sources", "tone_mean", "primary_doc", "cas_kill", "cas_wound", "cas_arrest",
            "cas_affect", "w", "severity_tier", "severity_band", "half_life_hours", "decay_state")
PLACE_COLS = ("countrycode", "adm1code", "loc_key", "featureid", "fullname", "lat", "lon", "geo_type")


def build_sql(src, dst=EVENT_MAP):
    actor = lambda n, rank, role: f"""
    SELECT e.primary_doc, r.actor{n}geo_type AS geo_type, r.actor{n}geo_featureid AS featureid,
           CASE WHEN r.actor{n}geo_lat ~ '{NUM}' THEN r.actor{n}geo_lat::real END AS lat,
           CASE WHEN r.actor{n}geo_long ~ '{NUM}' THEN r.actor{n}geo_long::real END AS lon,
           coalesce(r.actor{n}geo_adm1code, '') AS adm1code, coalesce(r.actor{n}geo_countrycode, '') AS countrycode,
           coalesce(r.actor{n}geo_fullname, '') AS fullname, {rank} AS role_rank, '{role}' AS place_role
      FROM ev e JOIN raw.gdelt_events r ON r.globaleventid = e.globaleventid::text
     WHERE r.actor{n}geo_type IN ('3', '4') AND coalesce(r.actor{n}geo_featureid, '') <> ''"""
    rep = ", ".join(f"rep.{c}" for c in REP_COLS)
    return f"""
DROP TABLE IF EXISTS {dst};
CREATE TABLE {dst} AS
WITH ev AS (
    SELECT * FROM {src} WHERE primary_doc IS NOT NULL AND primary_doc <> ''
), rep AS (
    SELECT DISTINCT ON (primary_doc) * FROM ev
     ORDER BY primary_doc, w DESC NULLS LAST, n_mentions DESC NULLS LAST, globaleventid
), pl AS (
    SELECT e.primary_doc, e.geo_type, e.featureid, e.lat, e.lon, e.adm1code, e.countrycode, e.fullname,
           1 AS role_rank, 'action' AS place_role
      FROM ev e WHERE e.is_point_location AND e.lat IS NOT NULL AND e.lon IS NOT NULL AND e.featureid <> ''
    UNION ALL {actor(1, 2, 'actor1')}
    UNION ALL {actor(2, 3, 'actor2')}
), pl2 AS (
    SELECT * FROM pl WHERE lat IS NOT NULL AND lon IS NOT NULL
), places AS (
    SELECT DISTINCT ON (primary_doc, geo_type, featureid) * FROM pl2
     ORDER BY primary_doc, geo_type, featureid, role_rank
)
SELECT p.countrycode, p.adm1code, p.geo_type || '|' || p.featureid AS loc_key, p.featureid, p.fullname, p.lat, p.lon,
       p.geo_type, true AS is_point_location, p.place_role,
       (count(*) OVER (PARTITION BY p.primary_doc))::smallint AS n_places,
       {rep}
  FROM places p JOIN rep ON rep.primary_doc = p.primary_doc;
ALTER TABLE {dst} ADD PRIMARY KEY (primary_doc, loc_key);
CREATE INDEX m_event_map_hour_idx{BUILD_SUFFIX} ON {dst} (hour_bucket);
CREATE INDEX m_event_map_latlon_idx{BUILD_SUFFIX} ON {dst} (lat, lon);
CREATE INDEX m_event_map_category_idx{BUILD_SUFFIX} ON {dst} (category_id);
CREATE INDEX m_event_map_country_idx{BUILD_SUFFIX} ON {dst} (countrycode);
"""


def build(conn, src, dst=EVENT_MAP):
    """Build dst from the event table src in the caller's transaction (caller commits). -> stats"""
    t0 = time.time()
    with conn.cursor() as cur:
        cur.execute(build_sql(src, dst))
        cur.execute(f"ANALYZE {dst}")
        cur.execute(f"""SELECT count(*) AS rows, count(DISTINCT primary_doc) AS articles,
                               count(*) FILTER (WHERE place_role = 'action') AS action_rows,
                               count(*) FILTER (WHERE place_role = 'actor1') AS actor1_rows,
                               count(*) FILTER (WHERE place_role = 'actor2') AS actor2_rows,
                               max(n_places) AS max_places, round(avg(n_places)::numeric, 3) AS avg_places_per_row
                          FROM {dst}""")
        row = cur.fetchone()
        st = dict(zip(("rows", "articles", "action_rows", "actor1_rows", "actor2_rows", "max_places", "avg_places_per_row"), row))
        cur.execute(f"""SELECT (SELECT count(*) FROM (SELECT primary_doc, loc_key FROM {dst} GROUP BY 1, 2 HAVING count(*) > 1) d) AS dup_pairs""")
        st["duplicate_article_place_pairs"] = cur.fetchone()[0]
    st["seconds"] = round(time.time() - t0, 1)
    log.info("event_map: %s", st)
    return st
