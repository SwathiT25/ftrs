"""Stage 5 -- hybrid_geo_metrics: the assembled per-key table.

This is where the hybrid actually happens. One row per (grain, geo_key) carrying:

    [identity]          name, hierarchy, coordinates -- parsed from ActionGeo_Fullname
    [SET 2 core]        the authoritative eight, spec v1.3   (pipeline.metrics.core_set2)
    [SET 1 current]     the operational window block          (pipeline.metrics.current_set1)

The two blocks are computed in one pass over the same story base, so they cannot disagree
about what events exist -- but they are never blended. There is no averaging of a SET 1
number with a SET 2 number anywhere in this project: each column comes from exactly one
methodology and the column name says which.

A key with no events in the current window still gets a row, with cur_n_events = 0. That is
a real answer ("this place is quiet today"), unlike a NULL harm score which means "not
enough evidence to say".

The geographic hierarchy is parsed from ActionGeo_Fullname rather than a lookup file:
GDELT formats it "City, State, Country" (types 3/4), "State, Country" (2/5) or "Country"
(1), so the last comma-part is always the country and the second-to-last the state. mode()
picks the dominant spelling per code. (ref.cameo_country is 3-char CAMEO and does NOT join
the 2-char FIPS actiongeo_countrycode, so it is no help here.)
"""

import time

from tmc.metrics.hybrid.metric_weights import (
    ADM1_FILTER, CORE_METHODOLOGY, CURRENT_METHODOLOGY, GRAINS, HYBRID_SPEC_VERSION,
)
from tmc.metrics.hybrid.hsettings import get_logger, qualified
from tmc.metrics.hybrid import hschema as schema
from tmc.metrics.hybrid.hconn import execute
from tmc.metrics.hybrid import core_set2, current_set1

log = get_logger("geo_metrics")


# Identity per grain. country/adm1 take the modal name seen at that code; loc takes the
# place name and a representative coordinate.
_IDENTITY = {
    "country": """
        SELECT countrycode AS geo_key,
               mode() WITHIN GROUP (ORDER BY country_name) AS name,
               mode() WITHIN GROUP (ORDER BY country_name) AS full_name,
               NULL::text AS parent_grain, NULL::text AS parent_key,
               countrycode AS country_code,
               mode() WITHIN GROUP (ORDER BY country_name) AS country_name,
               NULL::text AS adm1_code, NULL::text AS adm1_name,
               avg(lat)::real AS lat, avg(lon)::real AS lon
          FROM named WHERE countrycode <> '' GROUP BY countrycode""",
    "adm1": f"""
        SELECT adm1code AS geo_key,
               mode() WITHIN GROUP (ORDER BY adm1_name) AS name,
               mode() WITHIN GROUP (ORDER BY adm1_name) || ', '
                 || mode() WITHIN GROUP (ORDER BY country_name) AS full_name,
               'country' AS parent_grain, max(countrycode) AS parent_key,
               max(countrycode) AS country_code,
               mode() WITHIN GROUP (ORDER BY country_name) AS country_name,
               adm1code AS adm1_code,
               mode() WITHIN GROUP (ORDER BY adm1_name) AS adm1_name,
               avg(lat)::real AS lat, avg(lon)::real AS lon
          FROM named WHERE {ADM1_FILTER} GROUP BY adm1code""",
    # Grouped by loc_key ALONE. Grouping by (loc_key, adm1code) would emit two identity rows
    # for any featureid GDELT has filed under two adm1 codes, and the LEFT JOIN below would
    # then multiply that key's metric row -- silently losing one to ON CONFLICT DO NOTHING
    # and keeping an arbitrary identity. The modal adm1code is the parent instead.
    "loc": f"""
        SELECT loc_key AS geo_key,
               mode() WITHIN GROUP (ORDER BY place_name) AS name,
               mode() WITHIN GROUP (ORDER BY fullname)   AS full_name,
               'adm1' AS parent_grain,
               mode() WITHIN GROUP (
                   ORDER BY CASE WHEN {ADM1_FILTER} THEN adm1code END) AS parent_key,
               mode() WITHIN GROUP (ORDER BY countrycode) AS country_code,
               mode() WITHIN GROUP (ORDER BY country_name) AS country_name,
               mode() WITHIN GROUP (ORDER BY adm1code) AS adm1_code,
               mode() WITHIN GROUP (ORDER BY adm1_name) AS adm1_name,
               avg(lat)::real AS lat, avg(lon)::real AS lon
          FROM named WHERE featureid <> '' GROUP BY loc_key""",
}


def _sql_for_grain(grain):
    key, filt, story, _sub = GRAINS[grain]
    return f"""
WITH parts AS (
    SELECT b.*, string_to_array(b.fullname, ', ') AS p
      FROM {qualified('story_base')} b
), named AS (
    SELECT parts.*,
           p[array_length(p, 1)] AS country_name,
           CASE WHEN array_length(p, 1) >= 2
                THEN p[array_length(p, 1) - 1] END AS adm1_name,
           p[1] AS place_name
      FROM parts
), ident AS ({_IDENTITY[grain]}
), {core_set2.core_cte_sql().format(key=key, filt=filt, story=story)},
{current_set1.CURRENT_CTE_SQL.format(key=key, filt=filt, story=story)}
INSERT INTO {qualified('geo_metrics')}
SELECT %(grain)s, a.geo_key,
       ident.name, ident.full_name, ident.parent_grain, ident.parent_key,
       ident.country_code, ident.country_name, ident.adm1_code, ident.adm1_name,
       ident.lat, ident.lon, a.is_point_location,
{core_set2.core_select_sql()},
{current_set1.current_select_sql()},
       %(core_methodology)s, %(current_methodology)s, %(spec)s, now()
  FROM agg a
  CROSS JOIN win
  LEFT JOIN ident USING (geo_key)
  LEFT JOIN hr    USING (geo_key)
  LEFT JOIN src   USING (geo_key)
  LEFT JOIN accel ac  USING (geo_key)
  LEFT JOIN zagg  z   USING (geo_key)
  LEFT JOIN dec       USING (geo_key)
  LEFT JOIN cur       USING (geo_key)
 ON CONFLICT (grain, geo_key) DO NOTHING;
"""


def build(conn, grains, horizon, cur_start, cur_hours):
    """Create and populate hybrid_geo_metrics for each requested grain."""
    t0 = time.time()
    log.info("stage 5/6  geo_metrics: SET 2 core + SET 1 current-window, per key")

    execute(conn, schema.GEO_METRICS_DDL)
    total = 0
    for grain in grains:
        gt = time.time()
        n = execute(
            conn, _sql_for_grain(grain),
            {
                "grain": grain,
                "horizon": horizon,
                "cur_start": cur_start,
                "cur_hours": cur_hours,
                "core_methodology": CORE_METHODOLOGY,
                "current_methodology": CURRENT_METHODOLOGY,
                "spec": HYBRID_SPEC_VERSION,
            },
            label=f"geo_metrics[{grain}]",
        )
        conn.commit()
        log.info("    %-8s %10s keys  (%.1fs)", grain, f"{n:,}", time.time() - gt)
        total += n

    for ddl in schema.GEO_METRICS_INDEXES:
        execute(conn, ddl)
    execute(conn, f"ANALYZE {qualified('geo_metrics')}")
    conn.commit()

    log.info("  geo_metrics  %12s rows  in %.1fs", f"{total:,}", time.time() - t0)
    return total
