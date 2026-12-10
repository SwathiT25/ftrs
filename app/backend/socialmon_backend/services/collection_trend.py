"""Posts-collected-over-time series shared by every platform's Statistics page.

The statistics pages used to chart pipeline *runs* per period. What people
actually want to see is how much data was collected, so each service now adds
``collection.posts_trend``: one point per period, ``{"period": ISO string,
"posts": distinct items first stored in that period}``.

A source is ``(table, id_expr, ts_expr)`` or ``(table, id_expr, ts_expr,
clock)``; several sources are UNION-ed (e.g. Facebook keyword posts + profile
posts). ``ts_expr`` is the same "collected at" column the page's headline
total filters on. Periods without data are returned as 0 so the line does not
skip gaps. Any DB error yields an empty series instead of failing the whole
statistics response.

Each item is counted once, in the period it was FIRST stored inside the
selected range - the same "distinct items in range" rule the headline totals
use, so the series adds up to the headline. This matters where one item is
legitimately stored more than once (e.g. LinkedIn is unique on
(post_url, keyword), so a post found by several keywords gets several rows at
different times); counting distinct items per period would count that post in
every period a keyword found it again.

Time zone: the UI shows IST, so the series is built on the IST timeline.
Scrapers don't agree on what a stored timestamp means, so each source says how
its column must be read via ``clock``:

    "utc"  the column holds real UTC (the default)
    "ist"  the column holds IST wall-clock, whatever its SQL type says
           (naive columns, and timestamptz columns the scraper filled with
           IST wall-clock, e.g. Pinterest / Facebook posts)

Every timestamp is normalised to IST wall-clock before it is windowed and
bucketed, so the periods returned are IST labels and the series runs up to the
current IST moment. (Reading an IST column as UTC would put its newest ~5.5 h
"in the future" and drop it from the chart.) Reading the ``::timestamp`` of a
timestamptz relies on the session time zone being UTC, as the rest of the
statistics queries already do.
"""

from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30), "IST")
_UTC_TO_IST_SQL = "INTERVAL '5 hours 30 minutes'"

from sqlalchemy import text

_UNITS = {"hour", "day", "week", "month"}


def _truncate(value: datetime, unit: str) -> datetime:
    value = value.replace(tzinfo=None)
    if unit == "hour":
        return value.replace(minute=0, second=0, microsecond=0)
    value = value.replace(hour=0, minute=0, second=0, microsecond=0)
    if unit == "week":
        return value - timedelta(days=value.weekday())
    if unit == "month":
        return value.replace(day=1)
    return value


def _next(value: datetime, unit: str) -> datetime:
    if unit == "hour":
        return value + timedelta(hours=1)
    if unit == "week":
        return value + timedelta(weeks=1)
    if unit == "month":
        return (
            value.replace(year=value.year + 1, month=1)
            if value.month == 12
            else value.replace(month=value.month + 1)
        )
    return value + timedelta(days=1)


def ist_start(date_filter):
    """`date_filter` (naive server-local, as every statistics service builds it)
    as naive IST wall-clock, ready to bind to :date_filter below."""
    return date_filter.astimezone(IST).replace(tzinfo=None) if date_filter else None


def collected_since_sql(ts_expr: str, clock: str = "utc") -> str:
    """SQL condition "collected at or after :date_filter" for a headline total
    or distribution. It normalises ``ts_expr`` to IST wall-clock exactly like
    get_collection_trend() does, so the totals add up to the trend series.
    Bind :date_filter to ist_start(date_filter). ``clock`` is "utc" or "ist"
    (see the module docstring)."""
    if clock == "ist":
        return f"(({ts_expr})::timestamp) >= :date_filter"
    return f"(({ts_expr})::timestamp + {_UTC_TO_IST_SQL}) >= :date_filter"


def get_collection_trend(conn, sources, date_filter, group_by="day", filter_clock="server"):
    unit = group_by if group_by in _UNITS else "day"

    def ist_expr(ts_expr: str, clock: str) -> str:
        if clock == "ist":
            return f"(({ts_expr})::timestamp)"
        return f"(({ts_expr})::timestamp + {_UTC_TO_IST_SQL})"

    inner = " UNION ALL ".join(
        f"SELECT ({source[1]})::text AS _id, "
        f"{ist_expr(source[2], source[3] if len(source) > 3 else 'utc')} AS _ts "
        f"FROM {source[0]}"
        for source in sources
    )
    where = "_ts IS NOT NULL"
    params = {"unit": unit}

    # date_filter is a naive server-local datetime; express the same instant
    # as naive IST wall-clock to match the normalised _ts.
    # filter_clock="server": date_filter is naive server-local (the default);
    # "ist": it is already naive IST wall-clock (services that cut off on IST).
    if date_filter and filter_clock == "ist":
        start = date_filter
    else:
        start = date_filter.astimezone(IST).replace(tzinfo=None) if date_filter else None
    if start:
        where += " AND _ts >= :date_filter"
        params["date_filter"] = start

    try:
        rows = conn.execute(
            text(
                f"""
                SELECT DATE_TRUNC(:unit, first_ts) AS bucket,
                       COUNT(*) AS posts
                FROM (
                    SELECT _id, MIN(_ts) AS first_ts
                    FROM ({inner}) s
                    WHERE {where}
                    GROUP BY _id
                ) f
                GROUP BY 1
                ORDER BY 1
                """
            ),
            params,
        ).all()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        return []

    found = {_truncate(r[0], unit): int(r[1]) for r in rows}

    if not date_filter:
        return [
            {"period": k.isoformat(), "posts": v} for k, v in sorted(found.items())
        ]

    series = []
    current = _truncate(start, unit)
    end = datetime.now(IST).replace(tzinfo=None)
    while current <= end:
        series.append({"period": current.isoformat(), "posts": found.get(current, 0)})
        current = _next(current, unit)
    return series
