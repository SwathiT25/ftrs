import json
from collections import OrderedDict
from datetime import datetime, timedelta

from sqlalchemy import text

from socialmon_backend.database import engine
from socialmon_backend.services.collection_trend import get_collection_trend
from socialmon_backend.utils.paths import FACEBOOK_ROOT

# Like facebook_service.py: facebook_posts, facebook_profile_posts, and
# facebook_pipeline_run all live on the shared backend database (root .env /
# database.engine), not a dedicated per-platform instance like Instagram's --
# same divergence already established for FacebookPipelineRunLogger and
# facebook_service.py.


def get_date_filter(date_range: str):

    now = datetime.now()

    if date_range == "24h":
        return now - timedelta(hours=24)

    if date_range == "7d":
        return now - timedelta(days=7)

    if date_range == "30d":
        return now - timedelta(days=30)

    if date_range == "90d":
        return now - timedelta(days=90)

    return None


def get_group_expression(group_by: str):

    mapping = {

        "hour":
            "DATE_TRUNC('hour', started_at)",

        "day":
            "DATE(started_at)",

        "week":
            "DATE_TRUNC('week', started_at)",

        "month":
            "DATE_TRUNC('month', started_at)",

    }

    return mapping.get(

        group_by,

        "DATE(started_at)"

    )


def fill_missing_periods(
    rows,
    group_by: str,
    date_filter,
):

    if not date_filter:

        return rows

    now = datetime.now()

    buckets = OrderedDict()

    current = date_filter

    while current <= now:

        if group_by == "hour":

            key = current.replace(
                minute=0,
                second=0,
                microsecond=0,
            )

            current += timedelta(hours=1)

        elif group_by == "day":

            key = current.date()

            current += timedelta(days=1)

        elif group_by == "week":

            key = (
                current
                - timedelta(days=current.weekday())
            ).date()

            current += timedelta(weeks=1)

        elif group_by == "month":

            key = current.replace(day=1).date()

            if current.month == 12:

                current = current.replace(
                    year=current.year + 1,
                    month=1,
                    day=1,
                )

            else:

                current = current.replace(
                    month=current.month + 1,
                    day=1,
                )

        else:

            break

        buckets[key] = {

            "run_date": key,

            "runs": 0,

            "items_processed": 0,

            "rows_collected": 0,

            "rows_inserted": 0,

            "duplicates_skipped": 0,

            "rows_filtered": 0,

        }

    for row in rows:

        value = row["run_date"]

        if isinstance(value, datetime):

            if group_by == "hour":

                key = value.replace(
                    minute=0,
                    second=0,
                    microsecond=0,
                )

            else:

                key = value.date()

        else:

            key = value

        buckets[key] = dict(row)

    return list(buckets.values())


def get_statistics(

    date_range: str = "7d",

    pipeline: str = "all",

    group_by: str = "day",

):

    date_filter = get_date_filter(date_range)

    group_expression = get_group_expression(group_by)

    #
    # Load configured keywords & profiles from PostgreSQL (monitor_targets)
    #
    from socialmon_backend.services.facebook_config_service import (
        load_keywords,
        load_profiles,
    )

    configured_keywords = {
        item["keyword"]
        for item in load_keywords()
        if item.get("enabled", True)
    }

    configured_profiles = [
        item
        for item in load_profiles()
        if item.get("enabled", True)
    ]

    with engine.begin() as conn:

        statistics = {

            "executive": {},

            "pipeline": {},

            "collection": {},

        }

        #
        # Pipeline Runs (trend over time)
        #

        query = f"""
        SELECT
            {group_expression} AS run_date,
            COUNT(*) AS runs,
            COALESCE(SUM(items_processed),0) AS items_processed,
            COALESCE(SUM(rows_collected),0) AS rows_collected,
            COALESCE(SUM(rows_inserted),0) AS rows_inserted,
            COALESCE(SUM(duplicates_skipped),0) AS duplicates_skipped,
            COALESCE(SUM(rows_filtered),0) AS rows_filtered
        FROM facebook_pipeline_run
        """

        params = {}

        conditions = []

        if pipeline != "all":

            conditions.append(
                "pipeline_name = :pipeline"
            )

            params["pipeline"] = pipeline

        if date_filter:

            conditions.append(
                "started_at >= :date_filter"
            )

            params["date_filter"] = date_filter

        if conditions:

            query += "\nWHERE " + " AND ".join(conditions)

        query += f"""

        GROUP BY {group_expression}

        ORDER BY {group_expression}

        """

        rows = conn.execute(

            text(query),

            params

        ).mappings().all()

        statistics["pipeline"]["runs"] = fill_missing_periods(
            rows,
            group_by,
            date_filter,
        )

        #
        # Pipeline Health (latest run per pipeline_name)
        #
        # facebook_pipeline_run's status is the same CHECK-constrained set as
        # Instagram's ('running' / 'success' / 'partial_success' / 'failed',
        # lowercase -- FacebookPipelineRunLogger.VALID_STATUSES mirrors
        # InstagramPipelineRunLogger's), so this gets the same 4-bucket split.
        #

        latest = conn.execute(
            text(
                """
                SELECT DISTINCT ON (pipeline_name)

                    pipeline_name,
                    status

                FROM facebook_pipeline_run

                ORDER BY
                    pipeline_name,
                    started_at DESC
                """
            )
        ).mappings().all()

        healthy = 0
        running = 0
        partial = 0
        failed = 0

        for row in latest:

            status = (row["status"] or "").lower()

            if status == "running":

                running += 1

            elif status == "success":

                healthy += 1

            elif status == "partial_success":

                partial += 1

            else:

                failed += 1

        total_pipelines = healthy + running + partial + failed

        statistics["pipeline"]["health"] = [

            {

                "status": "Healthy",

                "total": healthy,

            },

            {

                "status": "Running",

                "total": running,

            },

            {

                "status": "Partial",

                "total": partial,

            },

            {

                "status": "Failed",

                "total": failed,

            },

        ]

        #
        # Executive KPIs
        #
        # total_posts_collected combines facebook_posts (keyword scraper)
        # and facebook_profile_posts (profile scraper) via UNION ALL, same
        # approach as facebook_service.py's get_overview() -- a genuine
        # "how much have we collected across both pipelines" figure, not
        # scoped to just one. total_duplicates_skipped / total_rows_filtered
        # / api_limit_hit_runs stay sourced from facebook_pipeline_run
        # (date-filtered, no pipeline_name filter) -- these already fold in
        # both pipelines' contributions automatically, since neither column
        # nor query was ever scoped to a single pipeline_name. These stand
        # in for Instagram's total_comments_scraped/total_replies_scraped,
        # which have no Facebook equivalent (no comment/reply scraping here).
        #

        fb_posts_where = " WHERE scraped_at >= :date_filter" if date_filter else ""
        fb_prof_where = " WHERE COALESCE(inserted_at, collected_time) >= :date_filter" if date_filter else ""
        fb_params = {"date_filter": date_filter} if date_filter else {}
        total_posts_collected = conn.execute(
            text(f"""
                SELECT COUNT(DISTINCT url) FROM (
                    SELECT url FROM facebook_posts{fb_posts_where}
                    UNION ALL
                    SELECT url FROM facebook_profile_posts{fb_prof_where}
                ) combined
            """),
            fb_params,
        ).scalar() or 0

        query = """
        SELECT
            COALESCE(SUM(duplicates_skipped), 0) AS total_duplicates_skipped,
            COALESCE(SUM(rows_filtered), 0) AS total_rows_filtered,
            COALESCE(SUM(CASE WHEN api_limit_hit THEN 1 ELSE 0 END), 0) AS api_limit_hit_runs
        FROM facebook_pipeline_run
        """

        params = {}

        conditions = []

        if date_filter:

            conditions.append(
                "started_at >= :date_filter"
            )

            params["date_filter"] = date_filter

        if conditions:

            query += "\nWHERE " + " AND ".join(conditions)

        totals = conn.execute(

            text(query),

            params,

        ).mappings().first()

        statistics["executive"] = {

            "total_posts_collected": total_posts_collected,

            "total_duplicates_skipped": totals["total_duplicates_skipped"],

            "total_rows_filtered": totals["total_rows_filtered"],

            "api_limit_hit_runs": totals["api_limit_hit_runs"],

            "configured_keywords": len(configured_keywords),

            "configured_profiles": len(configured_profiles),

            "healthy_pipelines": healthy,

            "running_pipelines": running,

            "failed_pipelines": failed,

            "configured_pipelines": total_pipelines,

        }

        #
        # Keyword Distribution -- real COUNT(DISTINCT url) from
        # facebook_posts, restricted to currently-configured/enabled
        # keywords, date-filtered on scraped_at. Mirrors LinkedIn's
        # keyword_distribution. Kept keyword-only on purpose: profile posts
        # have no keyword concept, nothing to contribute here.
        #

        query = """
        SELECT
            keywords AS keyword,
            COUNT(DISTINCT url) AS posts
        FROM facebook_posts

        WHERE keywords = ANY(:configured_keywords)
        """

        params = {
            "configured_keywords": list(configured_keywords)
        }

        if date_filter:

            query += "\nAND scraped_at >= :date_filter"

            params["date_filter"] = date_filter

        query += """

        GROUP BY keywords

        ORDER BY posts DESC

        LIMIT 15

        """

        statistics["collection"]["keyword_distribution"] = [

            dict(row)

            for row in conn.execute(

                text(query),

                params,

            ).mappings().all()

        ]

        #
        # Profile Distribution -- Facebook's other collection mode
        # (facebook_profile_data.py), mirroring keyword_distribution's shape
        # but sourced from facebook_profile_posts instead, grouped by
        # author_name (the scraped page's own display name). Deliberately
        # NOT restricted to the currently-configured PROFILES list the way
        # keyword_distribution restricts to configured keywords: a
        # configured profile's `name` field is just a label chosen when it
        # was added and isn't guaranteed to exactly match the page's live
        # display name at scrape time (a page can rename itself), so
        # filtering on it risks silently returning nothing on a mismatch --
        # an unfiltered top-N by real post count is the more reliable metric.
        #

        query = """
        SELECT
            author_name AS profile,
            COUNT(DISTINCT url) AS posts
        FROM facebook_profile_posts

        WHERE author_name IS NOT NULL
        """

        params = {}

        if date_filter:

            query += "\nAND collected_time >= :date_filter"

            params["date_filter"] = date_filter

        query += """

        GROUP BY author_name

        ORDER BY posts DESC

        LIMIT 15

        """

        statistics["collection"]["profile_distribution"] = [

            dict(row)

            for row in conn.execute(

                text(query),

                params,

            ).mappings().all()

        ]

        # Items collected per period, drawn by the Statistics page's collection trend chart (collection_trend.py);
        # the same "collected at" column the distributions above filter on, ids counted once like the totals.
        statistics["collection"]["posts_trend"] = get_collection_trend(
            conn,
            [
                ("facebook_posts", "post_id", "scraped_at", "ist"),
                ("facebook_profile_posts", "post_id", "COALESCE(inserted_at, collected_time)", "utc"),
            ],
            date_filter,
            group_by,
        )

        return statistics


# Cached for a few minutes and refreshed in the background: statistics recount whole tables (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_statistics  # noqa: E402
get_statistics = cache_statistics("facebook", get_statistics)
