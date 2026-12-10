"""Aggregate/analytical tools - the kind of question semantic+keyword *content*
search can't answer on its own ("how did mentions of X trend over time", "which
platform had the most volume on this topic"). These run a raw
COUNT(*)/date_trunc aggregate against the same tsvector index used for keyword
search, no embedding involved.

Two things matter here:

* **The trend result is metadata, never a scored evidence item.** The previous
  design folded it into the evidence list as a synthetic row with a hardcoded
  `relevance_score: 1.0`, so it always sorted above every real post and always
  consumed one of the per-subquery evidence slots regardless of how relevant the
  trend actually was. It now travels beside the evidence, not inside it.

* **It matches with `build_min_cooccurrence_tsquery()`, not `keyword_search`'s
  plain OR-joined `build_tsquery()`.** A ranked search can afford to OR every term
  together - `ts_rank` still favors documents matching more of them, so a
  single-term match just sorts low. A raw boolean `COUNT(*)` has no ranking to fall
  back on: a row matching only one generic word ("scandal") would count toward the
  total exactly as much as a row matching every term, so a trend keyed on a
  multi-word phrase would silently include years of unrelated rows. Requiring at
  least `min(2, word_count)` terms to co-occur is the same fix keyword_search needed
  for its OR-join, applied here to a count instead of a ranked list - see
  `tsquery.py::build_min_cooccurrence_tsquery` for the mechanics.
"""
import logging
from collections import defaultdict


from social_media_service.modules.social.domain.platforms import PLATFORMS
from social_media_service.modules.social.infrastructure.db import dict_cursor, get_connection
from social_media_service.modules.social.infrastructure.keyword_search import _tsconfig_sql
from social_media_service.modules.social.pipeline.tsquery import build_min_cooccurrence_tsquery

logger = logging.getLogger(__name__)

MAX_DAILY_BUCKETS_RETURNED = 60


def _volume_for_table(cur, table: str, tsquery: str,
                       start_date: str | None, end_date: str | None) -> list[dict]:
    spec = PLATFORMS[table]
    if spec.timestamp_col is None:
        return []
    cfg = _tsconfig_sql(spec)
    conditions = [f"{spec.text_search_col} @@ websearch_to_tsquery({cfg}, %s)"]
    params: list = [tsquery]
    if start_date:
        conditions.append(f"{spec.timestamp_col} >= %s")
        params.append(start_date)
    if end_date:
        conditions.append(f"{spec.timestamp_col} < %s::date + interval '1 day'")
        params.append(end_date)
    where = " AND ".join(conditions)
    sql = f"""
        SELECT date_trunc('day', {spec.timestamp_col})::date AS day, count(*) AS n
        FROM {table}
        WHERE {where}
        GROUP BY day
        ORDER BY day
    """
    cur.execute(sql, params)
    return [{"date": str(row["day"]), "count": row["n"]} for row in cur.fetchall()]


def get_volume_trend(keyword_query: str, platform: str | None = None,
                      start_date: str | None = None, end_date: str | None = None,
                      subquery_id: str | None = None) -> dict:
    """Daily post-count trend for a keyword query, optionally scoped to one
    platform table and/or a date range (ISO 'YYYY-MM-DD' strings).
    """
    if platform and platform not in PLATFORMS:
        return {"error": f"unknown platform '{platform}', valid: {list(PLATFORMS.keys())}"}

    tsquery = build_min_cooccurrence_tsquery(keyword_query)
    if not tsquery:
        return {"error": f"no searchable terms in keyword_query {keyword_query!r}",
                "keyword_query": keyword_query, "total_matches": 0,
                "daily_totals": [], "by_platform": {}}

    tables = [platform] if platform else list(PLATFORMS.keys())

    per_table: dict[str, list[dict]] = {}
    totals_by_day: dict[str, int] = defaultdict(int)

    conn = get_connection()
    try:
        with dict_cursor(conn) as cur:
            for table in tables:
                try:
                    rows = _volume_for_table(cur, table, tsquery, start_date, end_date)
                except Exception as e:  # noqa: BLE001 - one table must not sink the trend
                    logger.warning("volume trend failed for %s: %s", table, e)
                    continue
                if rows:
                    per_table[table] = rows
                    for r in rows:
                        totals_by_day[r["date"]] += r["count"]
    finally:
        conn.close()

    combined = [{"date": d, "count": n} for d, n in sorted(totals_by_day.items())]
    return {
        "keyword_query": keyword_query,
        "tsquery_used": tsquery,
        "subquery_id": subquery_id,
        "total_matches": sum(totals_by_day.values()),
        "daily_totals": combined[-MAX_DAILY_BUCKETS_RETURNED:] if combined else [],
        "daily_bucket_count": len(combined),
        "by_platform": per_table,
        # Consumed as metadata alongside the evidence pack, never ranked against posts.
        "result_kind": "analytics",
    }


def compute_growth_rate_pct(daily_totals: list[dict]) -> float | None:
    """Percent change between the first and second half of the returned date range.

    Not a general-purpose trend statistic - it's a first-half-vs-second-half split of
    whatever window `daily_totals` actually spans, which is usually the window the
    keyword's real activity is concentrated in (see tsquery.py: OR-joined matching still
    ranks concentrated event coverage highest). Returns None when there's too little data
    (<2 day-buckets) or the first half has zero matches, since a percentage against zero
    is meaningless rather than "infinite growth".
    """
    if len(daily_totals) < 2:
        return None
    counts = [d["count"] for d in daily_totals]
    mid = len(counts) // 2
    first_half = sum(counts[:mid])
    second_half = sum(counts[mid:])
    if first_half == 0:
        return None
    return round(100.0 * (second_half - first_half) / first_half, 1)


# REMOVED: `format_trend_summary()` and `build_analytics_tools()`.
#
# Both had zero call sites anywhere in the repo. `build_analytics_tools` constructed
# a model-visible `Tool` for get_volume_trend - including a careful "requires at
# least 2 of the words to co-occur" description - that no agent could ever see,
# because `orchestrator.py::_build_volume_trend` imports `get_volume_trend`
# directly and computes the trend unconditionally instead. ARCHITECTURE.md already
# documented the tool as removed; the surface just outlived the documentation.
# `format_trend_summary` rendered a summary line for an evidence-block ANALYTICS
# section the orchestrator never populates. Recover either from git history if the
# trend is ever put back on an agent's tool surface.
