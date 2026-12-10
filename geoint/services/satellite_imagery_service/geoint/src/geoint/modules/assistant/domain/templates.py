"""Fixed, parameterized SQL templates for the analytics (Flow 2) pipeline.

Anti-hallucination core, same discipline as Flow 1's db.py: **no SQL string is
ever assembled from LLM output.** The LLM only chooses an intent and fills typed
params; the (intent, params) -> SQL mapping happens here, in hand-written,
unit-tested templates with bound :params.

DATA SOURCE (deliberately NOT the alerts table)
------------------------------------------------
`alerts` is a notification side-effect (is_read / email_sent / alert_config) and
is NOT 1:1 with detections (schema: change_detection=961 rows, alerts=960). Using
it for analytics would silently drop data and conflate "we emailed about it" with
"the model detected it". So analytics reads the authoritative record instead:

  - change_detection : one row per before/after CD run (the event anchor).
  - feature_shapes   : the detected geometry. source_type='change' rows carry the
                       changed area (area_sq_m) per feature, linked by change_id.
                       source_type='preprocess' rows are cloud/snow coverage.
  - mosaics          : acquisition_date + total_area_sq_m, joined on
                       (location_id, mosaic_no) -- mosaic_no is per-location, so
                       BOTH keys are always required in the join.
  - locations        : AOI master (name; and the full list, for no-change).

Derived facts (all computed in SQL, never by the LLM):
  - changed area of an event = SUM(feature_shapes.area_sq_m WHERE source_type='change'
                                   AND change_id = event) ; 0 if no change shapes.
  - dates of an event        = acquisition_date of its before/after mosaics.
  - "year" of a change       = year of the AFTER mosaic's acquisition_date.
  - change %                 = changed_area / after-mosaic.total_area_sq_m * 100.
  - cloud/snow coverage      = SUM(feature_shapes.area_sq_m WHERE source_type='preprocess').

Every template shares the same BASE_CTE so the joins live in exactly one place.
Numbers leave this layer already in display units (km2, real %).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional


class TemplateError(ValueError):
    """Validated params can't be turned into a runnable template (e.g. missing arg)."""


@dataclass
class SQLPlan:
    intent: str
    sql: str
    params: Dict[str, Any]
    description: str


# One row per change_detection event, with changed area, dates, after-year, and
# the after-mosaic total area (denominator for %). Reused by every change-based
# template. feature_shapes 'change' rows are pre-aggregated per change_id so the
# JOIN below stays 1:1 with change_detection (no row fan-out inflating areas).
BASE_CTE = """
WITH change_area AS (
    SELECT change_id, SUM(area_sq_m) AS changed_area_sq_m
    FROM geoint_feature_shapes
    WHERE source_type = 'change' AND change_id IS NOT NULL
    GROUP BY change_id
),
loc_area AS (
    -- A region's true monitored area is constant regardless of which events are
    -- being summed: some individual mosaic captures only cover part of the AOI
    -- (cloud cover/tiling), so use the largest total_area_sq_m ever recorded for
    -- the location -- same convention alerts.py and trend_analysis.py use --
    -- instead of each event's own after-mosaic total.
    SELECT location_id, MAX(total_area_sq_m) AS max_total_area_sq_m
    FROM geoint_mosaics
    GROUP BY location_id
),
base AS (
    SELECT
        cd.change_id                                        AS change_id,
        cd.location_id                                      AS location_id,
        l.location_name                                     AS location_name,
        l.center_lat                                        AS center_lat,
        l.center_lon                                         AS center_lon,
        cd.before_date                                      AS before_date,
        cd.after_date                                       AS after_date,
        CAST(strftime(ma.acquisition_date, '%Y') AS INTEGER) AS after_year,
        COALESCE(ca.changed_area_sq_m, cd.changed_area_sq_m, 0.0) AS changed_area_sq_m,
        ma.total_area_sq_m                                  AS after_total_area_sq_m,
        la.max_total_area_sq_m                              AS location_total_area_sq_m
    FROM geoint_change_events cd
    JOIN geoint_locations l  ON l.location_id = cd.location_id
    JOIN geoint_mosaics  mb  ON mb.location_id = cd.location_id AND mb.acquisition_date = cd.before_date
    JOIN geoint_mosaics  ma  ON ma.location_id = cd.location_id AND ma.acquisition_date = cd.after_date
    JOIN loc_area la  ON la.location_id = cd.location_id
    LEFT JOIN change_area ca ON ca.change_id = cd.change_id
)
"""

# Per-region change % is changed area over the region's own total monitored area.
# The denominator is MAX(location_total_area_sq_m), not a SUM across events -- a
# region's total area is constant per location, so summing it once per event
# would inflate it by the event count (25 events => 25x the true monitored area).
_PCT_EXPR = "ROUND(SUM(b.changed_area_sq_m) / NULLIF(MAX(b.location_total_area_sq_m), 0) * 100.0, 4)"
_KM2_EXPR = "ROUND(SUM(b.changed_area_sq_m) / 1000000.0, 6)"
_SQM_EXPR = "ROUND(SUM(b.changed_area_sq_m), 2)"
# Total monitored area behind the percentage (denominator of _PCT_EXPR): the
# region's own max total area, taken once per group -- safe as long as the query
# groups by a single location (rank_regions, region_detail, region_trend). Queries
# that combine MULTIPLE regions in one group (time_aggregate, compare_periods)
# must NOT reuse this -- they dedupe per-location totals in their own CTE instead.
_TOTAL_KM2_EXPR = "ROUND(MAX(b.location_total_area_sq_m) / 1000000.0, 6)"


def rank_regions(order: str = "desc", limit: Optional[int] = None, year: Optional[int] = None,
                 min_area_km2: Optional[float] = None, min_pct: Optional[float] = None,
                 bbox: Optional[Dict[str, float]] = None,
                 month: Optional[int] = None) -> SQLPlan:
    """Rank regions by total changed area (km2), summed across their CD events.
    Covers max/least/top-N/rank-all and threshold variants (>0.1 km2, >1%)."""
    if order not in ("asc", "desc"):
        raise TemplateError(f"rank_regions: invalid order {order!r}")
    params: Dict[str, Any] = {}
    where = []
    if year is not None:
        where.append("b.after_year = :year"); params["year"] = int(year)
    if month is not None:
        where.append("CAST(strftime(b.after_date, '%m') AS INTEGER) = :month")
        params["month"] = int(month)
    if bbox:
        where.extend([
            "b.center_lat BETWEEN :min_lat AND :max_lat",
            "b.center_lon BETWEEN :min_lon AND :max_lon",
        ])
        params.update({key: float(bbox[key]) for key in ("min_lat", "max_lat", "min_lon", "max_lon")})
    where_sql = ("WHERE " + " AND ".join(where)) if where else ""
    having = []
    if min_area_km2 is not None:
        having.append("SUM(b.changed_area_sq_m) / 1000000.0 >= :min_area_km2")
        params["min_area_km2"] = float(min_area_km2)
    if min_pct is not None:
        having.append("SUM(b.changed_area_sq_m) / NULLIF(MAX(b.location_total_area_sq_m),0) * 100.0 >= :min_pct")
        params["min_pct"] = float(min_pct)
    having_sql = ("HAVING " + " AND ".join(having)) if having else ""
    limit_sql = ""
    if limit is not None:
        params["limit"] = int(limit); limit_sql = "LIMIT :limit"
    sql = BASE_CTE + f"""
    SELECT b.location_name AS location_name,
           MAX(b.center_lat) AS center_lat,
           MAX(b.center_lon) AS center_lon,
           COUNT(*)        AS event_count,
           {_KM2_EXPR}     AS total_changed_km2,
           {_SQM_EXPR}     AS total_changed_sq_m,
           {_TOTAL_KM2_EXPR} AS total_area_km2,
           {_PCT_EXPR}     AS changed_pct,
           MIN(b.before_date) AS first_before_date,
           MAX(b.after_date)  AS last_after_date
    FROM base b
    {where_sql}
    GROUP BY b.location_name
    {having_sql}
    ORDER BY total_changed_km2 {order.upper()}
    {limit_sql}
    """
    desc = ("Rank regions by total changed area (" + order
            + (f", top {limit}" if limit else ", all")
            + (f", year={year}" if year else "")
            + (f", month={month}" if month else "")
            + (" within the requested geographic group" if bbox else "")
            + (f", >= {min_area_km2} km2" if min_area_km2 is not None else "")
            + (f", >= {min_pct}%" if min_pct is not None else "") + ").")
    return SQLPlan("rank_regions", sql, params, desc)


def rank_regions_in_bbox(order: str = "desc", limit: Optional[int] = None,
                         year: Optional[int] = None, month: Optional[int] = None,
                         min_lat: float = -90.0, max_lat: float = 90.0,
                         min_lon: float = -180.0, max_lon: float = 180.0) -> SQLPlan:
    return rank_regions(
        order=order, limit=limit, year=year, month=month,
        bbox={"min_lat": min_lat, "max_lat": max_lat,
              "min_lon": min_lon, "max_lon": max_lon},
    )


def max_change_event(order: str = "desc", year: Optional[int] = None) -> SQLPlan:
    """The SINGLE change-detection event (one before/after run) with the largest
    (order='desc') or smallest ('asc') changed area. Returns exactly one row: the
    region it belongs to plus THAT event's own figures -- its before/after dates,
    its changed area, and its own percentage (changed / that event's after-mosaic
    area). No summing across events.

    This is what "which region has the maximum change" means when the user wants
    the single biggest detected change, not the region with the biggest cumulative
    total (that's rank_regions). Ranked by changed_area_sq_m only."""
    if order not in ("asc", "desc"):
        raise TemplateError(f"max_change_event: invalid order {order!r}")
    params: Dict[str, Any] = {}
    where = ""
    if year is not None:
        where = "WHERE b.after_year = :year"; params["year"] = int(year)
    sql = BASE_CTE + f"""
    SELECT b.location_name AS location_name,
           b.center_lat    AS center_lat,
           b.center_lon    AS center_lon,
           b.change_id     AS change_id,
           ROUND(b.changed_area_sq_m / 1000000.0, 6) AS changed_km2,
           ROUND(b.changed_area_sq_m, 2)             AS changed_sq_m,
           ROUND(b.after_total_area_sq_m / 1000000.0, 6) AS event_area_km2,
           ROUND(b.changed_area_sq_m / NULLIF(b.after_total_area_sq_m, 0) * 100.0, 4) AS changed_pct,
           b.before_date   AS before_date,
           b.after_date    AS after_date
    FROM base b
    {where}
    ORDER BY b.changed_area_sq_m {order.upper()}
    LIMIT 1
    """
    sup = "largest" if order == "desc" else "smallest"
    return SQLPlan("max_change_event", sql, params,
                   f"Single change-detection event with the {sup} changed area"
                   + (f" in {year}" if year else "") + ".")


def time_aggregate(year: Optional[int] = None, group_by_year: bool = False) -> SQLPlan:
    """Totals over time. group_by_year=True -> per-year totals (highest first,
    covers 'which year had the most change'); else a grand total, optional year.

    This spans MULTIPLE regions in one group, so the monitored-area denominator
    can't just MAX(location_total_area_sq_m) like the single-region templates --
    that would only capture one region's area. Instead, per_loc(_year) first
    collapses each region down to ONE row (its own max total area), then the
    outer query sums those per-region totals -- each region's area is counted
    exactly once, no matter how many change events it had."""
    params: Dict[str, Any] = {}
    if group_by_year:
        sql = BASE_CTE + """
        , per_loc_year AS (
            SELECT b.after_year AS year, b.location_id,
                   COUNT(*) AS event_count,
                   SUM(b.changed_area_sq_m) AS loc_changed_sq_m,
                   MAX(b.location_total_area_sq_m) AS loc_total_sq_m
            FROM base b GROUP BY b.after_year, b.location_id
        )
        SELECT year, SUM(event_count) AS event_count,
               ROUND(SUM(loc_changed_sq_m) / 1000000.0, 6) AS total_changed_km2,
               ROUND(SUM(loc_changed_sq_m) / NULLIF(SUM(loc_total_sq_m), 0) * 100.0, 4) AS changed_pct
        FROM per_loc_year GROUP BY year ORDER BY total_changed_km2 DESC
        """
        return SQLPlan("time_aggregate", sql, params, "Total changed area per year, highest first.")
    where = ""
    if year is not None:
        where = "WHERE b.after_year = :year"; params["year"] = int(year)
    sql = BASE_CTE + f"""
    , per_loc AS (
        SELECT b.location_id,
               COUNT(*) AS event_count,
               SUM(b.changed_area_sq_m) AS loc_changed_sq_m,
               MAX(b.location_total_area_sq_m) AS loc_total_sq_m
        FROM base b {where}
        GROUP BY b.location_id
    )
    SELECT SUM(event_count) AS event_count, COUNT(*) AS region_count,
           ROUND(SUM(loc_changed_sq_m) / 1000000.0, 6) AS total_changed_km2,
           ROUND(SUM(loc_changed_sq_m) / NULLIF(SUM(loc_total_sq_m), 0) * 100.0, 4) AS changed_pct
    FROM per_loc
    """
    return SQLPlan("time_aggregate", sql, params,
                   "Grand total changed area" + (f" in {year}." if year else " across all data."))


def region_detail(location_id: int, location_name: str, year: Optional[int] = None) -> SQLPlan:
    """Total change for ONE resolved region, optionally in one year."""
    params: Dict[str, Any] = {"location_id": int(location_id), "name_out": location_name}
    where = ["b.location_id = :location_id"]
    if year is not None:
        where.append("b.after_year = :year"); params["year"] = int(year)
    sql = BASE_CTE + f"""
    SELECT :name_out AS location_name,
           MAX(b.center_lat) AS center_lat, MAX(b.center_lon) AS center_lon,
           COUNT(*) AS event_count,
           {_KM2_EXPR} AS total_changed_km2, {_SQM_EXPR} AS total_changed_sq_m,
           {_TOTAL_KM2_EXPR} AS total_area_km2,
           {_PCT_EXPR} AS changed_pct,
           MIN(b.before_date) AS first_before_date, MAX(b.after_date) AS last_after_date
    FROM base b WHERE {" AND ".join(where)}
    """
    return SQLPlan("region_detail", sql, params,
                   f"Total change for {location_name!r}" + (f" in {year}." if year else "."))


def region_trend(location_id: int, location_name: str,
                 year_from: Optional[int] = None, year_to: Optional[int] = None) -> SQLPlan:
    """Per-year change series for ONE region (covers 'trend from A to B')."""
    params: Dict[str, Any] = {"location_id": int(location_id)}
    where = ["b.location_id = :location_id"]
    if year_from is not None:
        where.append("b.after_year >= :year_from"); params["year_from"] = int(year_from)
    if year_to is not None:
        where.append("b.after_year <= :year_to"); params["year_to"] = int(year_to)
    sql = BASE_CTE + f"""
    SELECT b.after_year AS year, COUNT(*) AS event_count,
           {_KM2_EXPR} AS total_changed_km2, {_PCT_EXPR} AS changed_pct
    FROM base b WHERE {" AND ".join(where)}
    GROUP BY b.after_year ORDER BY b.after_year ASC
    """
    span = f" {year_from or ''}-{year_to or ''}".rstrip("-").rstrip()
    return SQLPlan("region_trend", sql, params, f"Per-year change trend for {location_name!r}{span}.")


def no_change(year: Optional[int] = None, year_from: Optional[int] = None,
              year_to: Optional[int] = None) -> SQLPlan:
    """Regions with NO detected change in a window. Anti-join against the full
    `locations` master so a region with zero CD events is correctly surfaced
    (invisible if you only scan change_detection). 'No change' here means 'no CD
    event whose after-year falls in the window'."""
    params: Dict[str, Any] = {}
    sub_where = ["cd.location_id IS NOT NULL"]  # NOT IN + NULL => empty result; guard it
    if year is not None or year_from is not None or year_to is not None:
        if year is not None:
            sub_where.append("CAST(strftime(cd.after_date, '%Y') AS INTEGER) = :year")
            params["year"] = int(year)
        if year_from is not None:
            sub_where.append("CAST(strftime(cd.after_date, '%Y') AS INTEGER) >= :year_from")
            params["year_from"] = int(year_from)
        if year_to is not None:
            sub_where.append("CAST(strftime(cd.after_date, '%Y') AS INTEGER) <= :year_to")
            params["year_to"] = int(year_to)
    sql = f"""
    SELECT l.location_id, l.location_name, l.center_lat, l.center_lon
    FROM geoint_locations l
    WHERE l.location_id IS NOT NULL
      AND l.location_id NOT IN (
          SELECT DISTINCT cd.location_id
          FROM geoint_change_events cd
          WHERE {" AND ".join(sub_where)}
      )
    ORDER BY l.location_name ASC
    """
    if year is not None:
        win = f" in {year}"
    elif year_from is not None or year_to is not None:
        win = f" during {year_from or '?'}-{year_to or '?'}"
    else:
        win = " (all time)"
    return SQLPlan("no_change", sql, params, f"Regions with no detected change{win}.")


def compare_periods(year_a: int, year_b: int) -> SQLPlan:
    """Two single-year totals side by side (covers 'compare A vs B'). Same
    per-region dedup as time_aggregate -- each region's total area is counted
    once per year, not once per event."""
    sql = BASE_CTE + """
    , per_loc_year AS (
        SELECT b.after_year AS year, b.location_id,
               COUNT(*) AS event_count,
               SUM(b.changed_area_sq_m) AS loc_changed_sq_m,
               MAX(b.location_total_area_sq_m) AS loc_total_sq_m
        FROM base b WHERE b.after_year IN (:year_a, :year_b)
        GROUP BY b.after_year, b.location_id
    )
    SELECT year, SUM(event_count) AS event_count,
           ROUND(SUM(loc_changed_sq_m) / 1000000.0, 6) AS total_changed_km2,
           ROUND(SUM(loc_changed_sq_m) / NULLIF(SUM(loc_total_sq_m), 0) * 100.0, 4) AS changed_pct
    FROM per_loc_year GROUP BY year ORDER BY year ASC
    """
    return SQLPlan("compare_periods", sql, {"year_a": int(year_a), "year_b": int(year_b)},
                   f"Compare total change: {year_a} vs {year_b}.")


def compare_locations(location_a_id: int, location_a_name: str,
                      location_b_id: int, location_b_name: str,
                      year: Optional[int] = None) -> SQLPlan:
    """Compare two resolved regions without exposing the full catalog to the LLM."""
    params: Dict[str, Any] = {
        "location_a_id": int(location_a_id), "location_b_id": int(location_b_id),
        "location_a_name": location_a_name, "location_b_name": location_b_name,
    }
    where = ""
    if year is not None:
        where = "WHERE b.after_year = :year"
        params["year"] = int(year)
    sql = BASE_CTE + f"""
    SELECT b.location_id,
           CASE WHEN b.location_id = :location_a_id THEN :location_a_name ELSE :location_b_name END AS location_name,
           MAX(b.center_lat) AS center_lat, MAX(b.center_lon) AS center_lon,
           COUNT(*) AS event_count,
           {_KM2_EXPR} AS total_changed_km2,
           {_TOTAL_KM2_EXPR} AS total_area_km2,
           {_PCT_EXPR} AS changed_pct,
           MIN(b.before_date) AS first_before_date,
           MAX(b.after_date) AS last_after_date
    FROM base b
    {where}{' AND ' if where else 'WHERE '}b.location_id IN (:location_a_id, :location_b_id)
    GROUP BY b.location_id
    ORDER BY total_changed_km2 DESC
    """
    return SQLPlan("compare_locations", sql, params,
                   f"Compare cumulative change for {location_a_name!r} and {location_b_name!r}"
                   + (f" in {year}." if year else "."))


def total_monitored_area() -> SQLPlan:
    """Total unique monitored area across all known locations."""
    sql = """
    WITH per_location AS (
        SELECT l.location_id, MAX(m.total_area_sq_m) AS total_area_sq_m
        FROM geoint_locations l
        LEFT JOIN geoint_mosaics m ON m.location_id = l.location_id
        GROUP BY l.location_id
    )
    SELECT COUNT(*) AS region_count,
           ROUND(SUM(total_area_sq_m) / 1000000.0, 6) AS total_monitored_km2
    FROM per_location
    WHERE total_area_sq_m IS NOT NULL
    """
    return SQLPlan("total_monitored_area", sql, {}, "Total monitored area across all locations.")


def coverage_rank(order: str = "desc", limit: Optional[int] = None) -> SQLPlan:
    """Rank regions by cloud/snow ('preprocess') coverage area. The ONE family
    that doesn't use change_detection -- coverage lives in feature_shapes
    (source_type='preprocess'), joined to locations for the name."""
    if order not in ("asc", "desc"):
        raise TemplateError(f"coverage_rank: invalid order {order!r}")
    params: Dict[str, Any] = {}
    limit_sql = ""
    if limit is not None:
        params["limit"] = int(limit); limit_sql = "LIMIT :limit"
    sql = f"""
    SELECT f.location_name AS location_name,
           MAX(f.center_lat) AS center_lat, MAX(f.center_lon) AS center_lon,
           SUM(f.shape_count) AS shape_count,
           ROUND(SUM(f.coverage_sq_m) / 1000000.0, 6) AS coverage_km2,
           ROUND(SUM(f.coverage_sq_m), 2) AS coverage_sq_m
    FROM geoint_coverage f
    GROUP BY f.location_name
    ORDER BY coverage_km2 {order.upper()}
    {limit_sql}
    """
    return SQLPlan("coverage_rank", sql, params,
                   f"Rank regions by cloud/snow coverage ({order}"
                   + (f", top {limit}" if limit else "") + ").")


# ============================================================================
# DATE-SPECIFIC (per-event, NOT summed) templates
# ----------------------------------------------------------------------------
# When the user asks "on date dd-mm-yyyy", each qualifying change event is an
# individual row -- NO summing across events. The date filter is on the AFTER
# mosaic's acquisition_date (the "date of the change"), matched exactly; the
# router snaps to the nearest real date first (either direction) so a slightly-off
# day still resolves. These return one row PER EVENT (per region, since a region
# has at most one event on a given after-date).
# ============================================================================

# Per-EVENT expressions (no SUM -- one change event per row).
_EV_KM2 = "ROUND(b.changed_area_sq_m / 1000000.0, 6)"
_EV_SQM = "ROUND(b.changed_area_sq_m, 2)"
_EV_TOTAL_KM2 = "ROUND(b.after_total_area_sq_m / 1000000.0, 6)"
_EV_PCT = "ROUND(b.changed_area_sq_m / NULLIF(b.after_total_area_sq_m, 0) * 100.0, 4)"


def rank_regions_on_date(resolved_date: str, order: str = "desc",
                         limit: Optional[int] = None,
                         min_area_km2: Optional[float] = None,
                         min_pct: Optional[float] = None) -> SQLPlan:
    """Per-event ranking of the change on ONE specific after-date. Covers:
    "which region has the highest change on 11-01-2021", "rank all regions by
    changed area on <date>", "top 5 regions with more than 0.1 km2 change on
    <date>", "highest percentage change on <date>". No summing -- each row is one
    region's single event on that date. `resolved_date` is a real, snapped date."""
    if order not in ("asc", "desc"):
        raise TemplateError(f"rank_regions_on_date: invalid order {order!r}")
    params: Dict[str, Any] = {"on_date": resolved_date}
    where = ["b.after_date = CAST(:on_date AS DATE)"]
    if min_area_km2 is not None:
        where.append("b.changed_area_sq_m / 1000000.0 >= :min_area_km2")
        params["min_area_km2"] = float(min_area_km2)
    if min_pct is not None:
        where.append("b.changed_area_sq_m / NULLIF(b.after_total_area_sq_m,0) * 100.0 >= :min_pct")
        params["min_pct"] = float(min_pct)
    limit_sql = ""
    if limit is not None:
        params["limit"] = int(limit); limit_sql = "LIMIT :limit"
    # Order by percentage when the question is about percentage; else by area.
    order_col = "changed_pct" if min_pct is not None else "changed_km2"
    sql = BASE_CTE + f"""
    SELECT b.location_name AS location_name,
           b.center_lat    AS center_lat,
           b.center_lon    AS center_lon,
           b.change_id     AS change_id,
           {_EV_KM2}       AS changed_km2,
           {_EV_SQM}       AS changed_sq_m,
           {_EV_TOTAL_KM2} AS total_area_km2,
           {_EV_PCT}       AS changed_pct,
           b.before_date   AS before_date,
           b.after_date    AS after_date
    FROM base b
    WHERE {" AND ".join(where)}
    ORDER BY {order_col} {order.upper()}
    {limit_sql}
    """
    desc = (f"Per-event ranking of change on {resolved_date} ({order}"
            + (f", top {limit}" if limit else "")
            + (f", >= {min_area_km2} km2" if min_area_km2 is not None else "")
            + (f", >= {min_pct}%" if min_pct is not None else "") + ").")
    return SQLPlan("rank_regions_on_date", sql, params, desc)


def region_detail_on_date(location_id: int, location_name: str, resolved_date: str) -> SQLPlan:
    """One region's single change event ON a specific date (per-event, not summed).
    Used when region_detail is asked with a specific day rather than a year."""
    params: Dict[str, Any] = {"location_id": int(location_id), "on_date": resolved_date,
                              "name_out": location_name}
    sql = BASE_CTE + f"""
    SELECT :name_out AS location_name,
           b.center_lat AS center_lat, b.center_lon AS center_lon,
           b.change_id AS change_id,
           {_EV_KM2} AS changed_km2, {_EV_SQM} AS changed_sq_m,
           {_EV_TOTAL_KM2} AS total_area_km2, {_EV_PCT} AS changed_pct,
           b.before_date AS before_date, b.after_date AS after_date
    FROM base b
    WHERE b.location_id = :location_id AND b.after_date = CAST(:on_date AS DATE)
    ORDER BY b.after_date DESC
    """
    return SQLPlan("region_detail_on_date", sql, params,
                   f"Change for {location_name!r} on {resolved_date} (single event).")


def zero_change_on_date(resolved_date: str) -> SQLPlan:
    """Regions with zero detected change ON a specific date: they had a change
    event on that after-date but its changed area is 0 (nothing detected). This
    is per-event (individual rows), distinct from `no_change` which is about
    regions absent from a whole period."""
    params: Dict[str, Any] = {"on_date": resolved_date}
    sql = BASE_CTE + f"""
    SELECT b.location_name AS location_name,
           b.center_lat AS center_lat, b.center_lon AS center_lon,
           b.change_id AS change_id,
           {_EV_KM2} AS changed_km2, b.before_date AS before_date, b.after_date AS after_date
    FROM base b
    WHERE b.after_date = CAST(:on_date AS DATE) AND b.changed_area_sq_m = 0.0
    ORDER BY b.location_name ASC
    """
    return SQLPlan("zero_change_on_date", sql, params,
                   f"Regions with zero detected change on {resolved_date}.")


def coverage_detail(location_id: int, location_name: str, resolved_date: str) -> SQLPlan:
    """Cloud/snow coverage for one region/date from the unified historical
    preprocess shapes and live scan cloud statistics."""
    params: Dict[str, Any] = {"location_id": int(location_id), "on_date": resolved_date,
                              "name_out": location_name}
    sql = """
    SELECT :name_out AS location_name,
           MAX(f.center_lat) AS center_lat,
           MAX(f.center_lon) AS center_lon,
           SUM(f.shape_count) AS shape_count,
           ROUND(SUM(f.coverage_sq_m) / 1000000.0, 6) AS coverage_km2,
           ROUND(SUM(f.coverage_sq_m), 2) AS coverage_sq_m,
           f.acquisition_date AS acquisition_date
    FROM geoint_coverage f
    WHERE f.location_id = :location_id
      AND f.acquisition_date = CAST(:on_date AS DATE)
    GROUP BY f.acquisition_date
    """
    return SQLPlan("coverage_detail", sql, params,
                   f"Cloud/snow coverage for {location_name!r} on {resolved_date}.")


def location_by_name(location_id: int, location_name: str,
                     center_lat: float, center_lon: float) -> SQLPlan:
    """Trivial 'what/where is this location' lookup -- echoes the resolved AOI's
    canonical name and center. Used by the coordinate->location query so the answer
    is built from real DB values, not the raw user input."""
    sql = "SELECT :name AS location_name, :lat AS center_lat, :lon AS center_lon"
    return SQLPlan("location_lookup", sql,
                   {"name": location_name, "lat": center_lat, "lon": center_lon},
                   f"Location lookup -> {location_name!r}.")
