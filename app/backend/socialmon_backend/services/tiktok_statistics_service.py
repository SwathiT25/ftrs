import json
from collections import OrderedDict
from datetime import datetime, timedelta

from sqlalchemy import text
from socialmon_backend.services.collection_trend import get_collection_trend
from socialmon_backend.services.ist_clock import now_ist

from socialmon_backend.database import engine
from socialmon_backend.utils.paths import TIKTOK_ROOT
from socialmon_backend.services.pipeline_filters import effective_status_sql
from socialmon_backend.services.tiktok_config_service import enabled_keywords

# Like tiktok_service.py: tiktok_posts and tiktok_pipeline_run live on the
# shared backend database (root .env / database.engine), same connection
# TikTokPipelineRunLogger uses. Only one pipeline and one posts table exist
# today, so no UNION ALL is needed anywhere below, same as Mastodon's.


def get_date_filter(date_range: str):

    now = now_ist()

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

    now = now_ist()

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

        # Field set matches what actually accumulates per run on
        # tiktok_pipeline_run -- unlike mastodon_pipeline_run,
        # duplicates_skipped is a real column here (TikTok's scraper logs
        # "skipped N duplicate post(s)" per keyword and this class of
        # logger surfaces it), closer to Facebook's precedent than
        # Mastodon's; there is no pagination_cap_hits equivalent (TikTok's
        # max_posts cap is a hard stop within scrape_keyword, never
        # exposed as a per-run counter column).
        buckets[key] = {

            "run_date": key,

            "runs": 0,

            "items_processed": 0,

            "api_requests_made": 0,

            "posts_new": 0,

            "duplicates_skipped": 0,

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
    # Load configured keywords. Unlike Facebook's config.json ("TREND_
    # KEYWORDS" key) and Mastodon's hashtag.json ("hashtags" key),
    # config/keywords.json is a bare top-level JSON array -- same shape
    # tiktok_config_service.py reads/writes -- so this loads the array
    # directly, no dict key to index into. Same enabled-only filter
    # config_loader.load_keywords() itself applies.
    #

    configured_keywords = enabled_keywords()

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
            COALESCE(SUM(duplicates_skipped),0) AS duplicates_skipped
        FROM tiktok_pipeline_run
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
        # tiktok_pipeline_run's status CHECK constraint is the identical
        # 5-value set as mastodon_pipeline_run's (running/success/
        # partial_success/failed/skipped), and 'skipped' means the same
        # two things here too (a lock conflict, or no enabled keywords) --
        # same 5-bucket split, not the 4-bucket one Facebook's uses.
        #

        latest = conn.execute(
            text(
                f"""
                SELECT DISTINCT ON (pipeline_name)

                    pipeline_name,
                    {effective_status_sql()} AS status

                FROM tiktok_pipeline_run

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
        # total_duplicates_skipped is a real aggregate here (see
        # fill_missing_periods' comment above) -- closer to Facebook's
        # precedent than Mastodon's. token_missing_runs and
        # systemic_abort_runs have no equivalent on ANY other platform --
        # they map directly to TikTokPipelineRunLogger's own
        # token_missing/aborted_due_to_systemic_error flags, i.e. the
        # 3-consecutive-EDError circuit breaker in src/main.py. This isn't
        # hypothetical: the real scraper.log already shows this API
        # rejecting requests (status_code 495/493) in real run history.
        #

        posts_query = "SELECT COUNT(*) FROM tiktok_posts"
        posts_params = {}

        if date_filter:
            # Older rows (before 2026-09-07) have no collected_at; their
            # create_time_local is the closest stand-in.
            posts_query += "\nWHERE COALESCE(collected_at, create_time_local) >= :date_filter"
            posts_params["date_filter"] = date_filter

        total_posts_collected = conn.execute(
            text(posts_query), posts_params
        ).scalar()

        query = """
        SELECT
            COALESCE(SUM(posts_new), 0) AS total_posts_new,
            COALESCE(SUM(api_requests_made), 0) AS total_api_requests,
            COALESCE(SUM(duplicates_skipped), 0) AS total_duplicates_skipped,
            COALESCE(SUM(CASE WHEN lock_conflict THEN 1 ELSE 0 END), 0) AS lock_conflict_runs,
            COALESCE(SUM(CASE WHEN token_missing THEN 1 ELSE 0 END), 0) AS token_missing_runs,
            COALESCE(SUM(CASE WHEN aborted_due_to_systemic_error THEN 1 ELSE 0 END), 0) AS systemic_abort_runs
        FROM tiktok_pipeline_run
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

            "total_duplicates_skipped": totals["total_duplicates_skipped"],

            "lock_conflict_runs": totals["lock_conflict_runs"],

            "token_missing_runs": totals["token_missing_runs"],

            "systemic_abort_runs": totals["systemic_abort_runs"],

            "configured_keywords": len(configured_keywords),

            "healthy_pipelines": healthy,

            "running_pipelines": running,

            "skipped_pipelines": skipped,

            "failed_pipelines": failed,

            "configured_pipelines": total_pipelines,

        }

        #
        # Keyword Distribution -- real COUNT(*) from tiktok_posts,
        # restricted to currently-configured/enabled keywords, filtered on
        # collected_at (when WE collected it, not the post's own
        # create_time) -- same "collection time, not content time"
        # convention as every other platform's distribution query.
        # Filtering to configured keywords is safe here: tiktok_posts.
        # keyword is set directly from config's own "keyword" string at
        # collection time (flatten_post()'s keyword parameter traces
        # straight back to config_loader.load_keywords()), so it can't
        # drift from config the way a live-scraped display name could.
        #

        query = """
        SELECT
            keyword,
            COUNT(*) AS posts
        FROM tiktok_posts

        WHERE keyword = ANY(:configured_keywords)
        """

        params = {
            "configured_keywords": list(configured_keywords)
        }

        if date_filter:

            query += "\nAND collected_at >= :date_filter"

            params["date_filter"] = date_filter

        query += """

        GROUP BY keyword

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

        statistics["collection"]["posts_trend"] = get_collection_trend(
            conn, [("tiktok_posts", "post_id", "COALESCE(collected_at, create_time_local)", "ist")], date_filter, group_by, filter_clock="ist")

        return statistics


# Cached for a few minutes and refreshed in the background: statistics recount whole tables (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_statistics  # noqa: E402
get_statistics = cache_statistics("tiktok", get_statistics)
