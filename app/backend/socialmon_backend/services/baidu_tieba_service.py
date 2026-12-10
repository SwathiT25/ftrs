from sqlalchemy import text
from socialmon_backend.database import engine


NOT_STALE = True


# ============================================================
# HELPERS
# ============================================================

def _table_exists(conn, table_name: str) -> bool:
    return bool(
        conn.execute(
            text(
                """
                SELECT EXISTS (
                    SELECT 1
                    FROM information_schema.tables
                    WHERE table_schema = 'public'
                      AND table_name = :table_name
                )
                """
            ),
            {"table_name": table_name},
        ).scalar()
    )


def _get_columns(conn, table_name: str) -> set[str]:
    if not _table_exists(conn, table_name):
        return set()

    return set(
        conn.execute(
            text(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = :table_name
                """
            ),
            {"table_name": table_name},
        ).scalars().all()
    )


# ============================================================
# LATEST BAIDU TIEBA RUN
# ============================================================

def _get_latest_baidu_run(conn):
    if not _table_exists(conn, "scraper_runs"):
        return None

    columns = _get_columns(conn, "scraper_runs")

    if "platform" not in columns:
        return None

    wanted = [
        "id",
        "platform",
        "scraper_name",
        "status",
        "started_at",
        "finished_at",
        "targets_loaded",
        "items_processed",
        "rows_collected",
        "rows_saved",
        "rows_inserted",
        "duplicates_skipped",
        "warnings",
        "errors",
        "log_path",
        "summary",
        "status_message",
        "error_message",
        "error_details",
        "debug_message",
        "debug_info",
    ]

    selected = [c for c in wanted if c in columns]

    if not selected:
        return None

    sql = f"""
        SELECT {", ".join(selected)}
        FROM scraper_runs
        WHERE LOWER(platform) IN (
            'baidu-tieba',
            'baidu_tieba',
            'baidu tieba',
            'baidutieba'
        )
        ORDER BY
            started_at DESC NULLS LAST
        LIMIT 1
    """

    row = conn.execute(text(sql)).mappings().first()

    if not row:
        return None

    run = dict(row)

    # --------------------------------------------------------
    # Normalize names expected by the frontend
    # --------------------------------------------------------

    run["run_id"] = run.get("id")

    run["pipeline_name"] = (
        run.get("scraper_name")
        or "baidu_tieba_keyword_scraper"
    )

    run["items_loaded"] = (
        run.get("targets_loaded")
        if run.get("targets_loaded") is not None
        else 0
    )

    run["items_processed"] = run.get("items_processed") or 0
    run["rows_collected"] = run.get("rows_collected") or 0
    run["rows_inserted"] = (
        run.get("rows_inserted")
        if run.get("rows_inserted") is not None
        else run.get("rows_saved") or 0
    )
    run["duplicates_skipped"] = run.get("duplicates_skipped") or 0
    run["warnings"] = run.get("warnings") or 0
    run["errors"] = run.get("errors") or 0

    # --------------------------------------------------------
    # Duration
    # --------------------------------------------------------

    if run.get("started_at") and run.get("finished_at"):
        try:
            run["duration_seconds"] = (
                run["finished_at"] - run["started_at"]
            ).total_seconds()
        except Exception:
            run["duration_seconds"] = None
    else:
        run["duration_seconds"] = None

    return run


# ============================================================
# OVERVIEW
# ============================================================

def get_overview():

    with engine.connect() as conn:

        # ----------------------------------------------------
        # POSTS
        # ----------------------------------------------------

        total_posts = 0
        unique_posts = 0
        total_keywords = 0
        total_authors = 0
        last_collection = None

        if _table_exists(conn, "baidu_tieba_posts"):

            columns = _get_columns(conn, "baidu_tieba_posts")

            if "post_url" in columns:

                post_url = "post_url"

                unique_posts = conn.execute(
                    text(
                        f"""
                        SELECT COUNT(DISTINCT {post_url})
                        FROM baidu_tieba_posts
                        """
                    )
                ).scalar() or 0

                total_posts = unique_posts

            if "keyword_used" in columns:

                total_keywords = conn.execute(
                    text(
                        """
                        SELECT COUNT(DISTINCT keyword_used)
                        FROM baidu_tieba_posts
                        WHERE keyword_used IS NOT NULL
                          AND TRIM(keyword_used) <> ''
                        """
                    )
                ).scalar() or 0

            if "author_name" in columns:

                total_authors = conn.execute(
                    text(
                        """
                        SELECT COUNT(DISTINCT author_name)
                        FROM baidu_tieba_posts
                        WHERE author_name IS NOT NULL
                          AND TRIM(author_name) <> ''
                        """
                    )
                ).scalar() or 0

            if "collected_time" in columns:

                last_collection = conn.execute(
                    text(
                        """
                        SELECT MAX(collected_time)
                        FROM baidu_tieba_posts
                        """
                    )
                ).scalar()

        # ----------------------------------------------------
        # LATEST PIPELINE
        # ----------------------------------------------------

        latest_run = _get_latest_baidu_run(conn)

    # --------------------------------------------------------
    # EXECUTIVE SECTION
    # --------------------------------------------------------

    executive = {
        "total_posts": total_posts,
        "unique_posts": unique_posts,
        "total_keywords": total_keywords,
        "total_authors": total_authors,
        "last_collection": last_collection,

        "configured_keywords": total_keywords,
        "configured_pipelines": 1,
        "healthy_pipelines": (
            1
            if latest_run
            and str(latest_run.get("status", "")).upper()
            in ("SUCCESS", "PARTIAL", "PARTIAL_SUCCESS")
            else 0
        ),
        "failed_pipelines": (
            1
            if latest_run
            and str(latest_run.get("status", "")).upper()
            in ("FAILED", "ERROR", "FAILURE")
            else 0
        ),
    }

    # --------------------------------------------------------
    # RECENT POSTS
    # --------------------------------------------------------

    recent_posts = []

    with engine.connect() as conn:

        if _table_exists(conn, "baidu_tieba_posts"):

            columns = _get_columns(conn, "baidu_tieba_posts")

            selected = [
                c
                for c in [
                    "post_url",
                    "author_name",
                    "keyword_used",
                    "collected_time",
                ]
                if c in columns
            ]

            if selected:

                rows = conn.execute(
                    text(
                        f"""
                        SELECT {", ".join(selected)}
                        FROM baidu_tieba_posts
                        ORDER BY collected_time DESC NULLS LAST
                        LIMIT 10
                        """
                    )
                ).mappings().all()

                recent_posts = [
                    dict(row)
                    for row in rows
                ]

    # --------------------------------------------------------
    # TOP KEYWORDS
    # --------------------------------------------------------

    top_keywords = []

    with engine.connect() as conn:

        if _table_exists(conn, "baidu_tieba_posts"):

            columns = _get_columns(conn, "baidu_tieba_posts")

            if "keyword_used" in columns:

                rows = conn.execute(
                    text(
                        """
                        SELECT
                            keyword_used AS keyword,
                            COUNT(*) AS count
                        FROM baidu_tieba_posts
                        WHERE keyword_used IS NOT NULL
                          AND TRIM(keyword_used) <> ''
                        GROUP BY keyword_used
                        ORDER BY COUNT(*) DESC
                        LIMIT 10
                        """
                    )
                ).mappings().all()

                top_keywords = [
                    dict(row)
                    for row in rows
                ]

    # --------------------------------------------------------
    # FINAL RESPONSE
    # --------------------------------------------------------

    return {
        "executive": executive,

        "pipelines": (
            [latest_run]
            if latest_run
            else []
        ),

        "latest_pipeline": latest_run,

        "top_keywords": top_keywords,

        "recent_posts": recent_posts,

        # Keep these for backward compatibility.
        "total_posts": total_posts,
        "unique_posts": unique_posts,
        "total_keywords": total_keywords,
        "total_authors": total_authors,
        "last_collection": last_collection,
    }


# ============================================================
# PIPELINE RUNS
# ============================================================

def get_pipeline_runs():

    try:

        with engine.connect() as conn:

            if not _table_exists(conn, "scraper_runs"):
                return []

            columns = _get_columns(conn, "scraper_runs")

            if "platform" not in columns:
                return []

            wanted = [
                "id",
                "platform",
                "scraper_name",
                "status",
                "started_at",
                "finished_at",
                "targets_loaded",
                "items_processed",
                "rows_collected",
                "rows_saved",
                "rows_inserted",
                "duplicates_skipped",
                "warnings",
                "errors",
                "log_path",
                "summary",
                "status_message",
                "error_message",
                "error_details",
                "debug_message",
                "debug_info",
            ]

            selected = [
                c for c in wanted
                if c in columns
            ]

            if not selected:
                return []

            sql = f"""
                SELECT {", ".join(selected)}
                FROM scraper_runs
                WHERE LOWER(platform) IN (
                    'baidu-tieba',
                    'baidu_tieba',
                    'baidu tieba',
                    'baidutieba'
                )
                ORDER BY
                    started_at DESC NULLS LAST
                LIMIT 50
            """

            rows = conn.execute(
                text(sql)
            ).mappings().all()

            result = []

            for row in rows:

                run = dict(row)

                run["run_id"] = run.get("id")

                run["pipeline_name"] = (
                    run.get("scraper_name")
                    or "baidu_tieba_keyword_scraper"
                )

                run["items_loaded"] = (
                    run.get("targets_loaded")
                    if run.get("targets_loaded") is not None
                    else 0
                )

                run["items_processed"] = (
                    run.get("items_processed") or 0
                )

                run["rows_collected"] = (
                    run.get("rows_collected") or 0
                )

                run["rows_inserted"] = (
                    run.get("rows_inserted")
                    if run.get("rows_inserted") is not None
                    else run.get("rows_saved") or 0
                )

                run["duplicates_skipped"] = (
                    run.get("duplicates_skipped") or 0
                )

                run["warnings"] = (
                    run.get("warnings") or 0
                )

                run["errors"] = (
                    run.get("errors") or 0
                )

                if run.get("started_at") and run.get("finished_at"):
                    try:
                        run["duration_seconds"] = (
                            run["finished_at"]
                            - run["started_at"]
                        ).total_seconds()
                    except Exception:
                        run["duration_seconds"] = None
                else:
                    run["duration_seconds"] = None

                result.append(run)

            return result

    except Exception as exc:

        print(
            f"[Baidu Tieba] Could not load pipeline runs: {exc}"
        )

        return []


# Cached for a few minutes and refreshed in the background: the overview recounts the whole table (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_overview  # noqa: E402
get_overview = cache_overview("baidu-tieba", get_overview)
