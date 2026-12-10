import json
from collections import OrderedDict
from datetime import datetime, timedelta

from sqlalchemy import text
from socialmon_backend.services.collection_trend import get_collection_trend

from socialmon_backend.database import engine
from socialmon_backend.utils.paths import MASTODON_ROOT
from socialmon_backend.services.pipeline_filters import effective_status_sql
from socialmon_backend.services.mastodon_config_service import enabled_hashtags

# Like mastodon_service.py: mastodon_posts and mastodon_pipeline_run live on
# the shared backend database (root .env / database.engine), same connection
# MastodonPipelineRunLogger uses. Only one pipeline and one posts table exist
# today, so no UNION ALL is needed anywhere below, unlike
# facebook_statistics_service.py.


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

        # Field set differs from facebook_statistics_service.py's bucket
        # (rows_collected/rows_inserted/duplicates_skipped/rows_filtered
        # don't exist on mastodon_pipeline_run at all) -- these are the
        # columns that actually accumulate per run for Mastodon.
        buckets[key] = {

            "run_date": key,

            "runs": 0,

            "items_processed": 0,

            "api_requests_made": 0,

            "posts_new": 0,

            "pagination_cap_hits": 0,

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
    # Load configured hashtags (config/hashtag.json's "hashtags" list),
    # same enabled-only filter select_enabled_hashtags() in src/mastodon.py
    # itself applies.
    #

    configured_hashtags = enabled_hashtags()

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
            COALESCE(SUM(api_requests_made),0) AS api_requests_made,
            COALESCE(SUM(posts_new),0) AS posts_new,
            COALESCE(SUM(pagination_cap_hits),0) AS pagination_cap_hits
        FROM mastodon_pipeline_run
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
        # mastodon_pipeline_run's status CHECK constraint has a 5th value
        # Facebook's doesn't: 'skipped' (a lock conflict, or nothing enabled
        # in config -- see MastodonPipelineRunLogger.finish_skipped()), so
        # this needs its own bucket rather than falling into "Failed" by
        # default, which would misreport a benign skip as a real failure.
        #

        latest = conn.execute(
            text(
                f"""
                SELECT DISTINCT ON (pipeline_name)

                    pipeline_name,
                    {effective_status_sql()} AS status

                FROM mastodon_pipeline_run

                ORDER BY
                    pipeline_name,
                    started_at DESC
                """
            )
        ).mappings().all()

        healthy = 0
        running = 0
        partial = 0
        skipped = 0
        failed = 0

        for row in latest:

            status = (row["status"] or "").lower()

            if status == "running":

                running += 1

            elif status == "success":

                healthy += 1

            elif status == "partial_success":

                partial += 1

            elif status == "skipped":

                skipped += 1

            else:

                failed += 1

        total_pipelines = healthy + running + partial + skipped + failed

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

                "status": "Skipped",

                "total": skipped,

            },

            {

                "status": "Failed",

                "total": failed,

            },

        ]

        #
        # Executive KPIs
        #
        # total_duplicates_skipped/total_rows_filtered/api_limit_hit_runs
        # have no Mastodon equivalent -- those columns don't exist on
        # mastodon_pipeline_run at all (dedup here happens in-memory via
        # known_ids, not counted per run). In their place:
        # pagination_cap_hit_runs (runs where at least one hashtag hit
        # max_pages_per_run -- the closest "hit our own configured ceiling"
        # signal Mastodon actually has) and lock_conflict_runs (a
        # Mastodon-only concept: how often a run found another one already
        # in progress and skipped itself).
        #

        posts_query = "SELECT COUNT(*) FROM mastodon_posts"
        posts_params = {}

        if date_filter:
            posts_query += "\nWHERE collected_at >= :date_filter"
            posts_params["date_filter"] = date_filter

        total_posts_collected = conn.execute(
            text(posts_query), posts_params
        ).scalar()

        query = """
        SELECT
            COALESCE(SUM(posts_new), 0) AS total_posts_new,
            COALESCE(SUM(api_requests_made), 0) AS total_api_requests,
            COALESCE(SUM(CASE WHEN pagination_cap_hits > 0 THEN 1 ELSE 0 END), 0) AS pagination_cap_hit_runs,
            COALESCE(SUM(CASE WHEN lock_conflict THEN 1 ELSE 0 END), 0) AS lock_conflict_runs
        FROM mastodon_pipeline_run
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

            "total_posts_new": totals["total_posts_new"],

            "total_api_requests": totals["total_api_requests"],

            "pagination_cap_hit_runs": totals["pagination_cap_hit_runs"],

            "lock_conflict_runs": totals["lock_conflict_runs"],

            "configured_hashtags": len(configured_hashtags),

            "healthy_pipelines": healthy,

            "running_pipelines": running,

            "skipped_pipelines": skipped,

            "failed_pipelines": failed,

            "configured_pipelines": total_pipelines,

        }

        #
        # Hashtag Distribution -- real COUNT(*) from mastodon_posts,
        # restricted to currently-configured/enabled hashtags, filtered on
        # collected_at (when WE collected it, not when the toot was
        # originally posted) -- same "collection time, not content time"
        # convention as facebook_statistics_service.py's scraped_at filter.
        # Filtering to configured hashtags is safe here (unlike Facebook's
        # profile_distribution, deliberately left unfiltered): matched_hashtag
        # is set directly from config's own "keyword" string at collection
        # time (see simplify_post() in src/mastodon.py), so it can never
        # drift from config the way a live-scraped display name can.
        #

        query = """
        SELECT
            matched_hashtag AS hashtag,
            COUNT(*) AS posts
        FROM mastodon_posts

        WHERE matched_hashtag = ANY(:configured_hashtags)
        """

        params = {
            "configured_hashtags": list(configured_hashtags)
        }

        if date_filter:

            query += "\nAND collected_at >= :date_filter"

            params["date_filter"] = date_filter

        query += """

        GROUP BY matched_hashtag

        ORDER BY posts DESC

        LIMIT 15

        """

        statistics["collection"]["hashtag_distribution"] = [

            dict(row)

            for row in conn.execute(

                text(query),

                params,

            ).mappings().all()

        ]

        statistics["collection"]["posts_trend"] = get_collection_trend(
            conn, [("mastodon_posts", "id", "collected_at")], date_filter, group_by
        )

        return statistics


# Cached for a few minutes and refreshed in the background: statistics recount whole tables (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_statistics  # noqa: E402
get_statistics = cache_statistics("mastodon", get_statistics)
