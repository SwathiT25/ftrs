
"""Database-backed overview and pipeline history for Baidu Video.

Uses the application's existing SQLAlchemy engine and PostgreSQL database.
Adapts to the columns available in the deployed tables.
"""

from sqlalchemy import bindparam, text

from socialmon_backend.database import engine


PIPELINE_NAME = "baidu_video_keyword_scraper"

PLATFORM_ALIASES = (
    "baidu-video",
    "baidu_video",
    "baidu video",
    "baiduvideo",
)

OK_STATUSES = {"SUCCESS", "PARTIAL", "PARTIAL_SUCCESS"}
FAILED_STATUSES = {"FAILED", "ERROR", "FAILURE"}

RUN_COLUMNS = (
    "id",
    "run_id",
    "platform",
    "pipeline_name",
    "scraper_name",
    "item_type",
    "status",
    "started_at",
    "finished_at",
    "duration_seconds",
    "targets_loaded",
    "items_loaded",
    "items_processed",
    "rows_collected",
    "rows_saved",
    "rows_inserted",
    "duplicates_skipped",
    "rows_filtered",
    "api_limit_hit",
    "warnings",
    "errors",
    "log_path",
    "summary",
    "status_message",
    "error_message",
    "error_details",
    "debug_message",
    "debug_info",
)


def _table_exists(conn, table_name: str) -> bool:
    result = conn.execute(
        text("""
            SELECT EXISTS (
                SELECT 1
                FROM information_schema.tables
                WHERE table_schema = 'public'
                  AND table_name = :table_name
            )
        """),
        {"table_name": table_name},
    )
    return bool(result.scalar())


def _get_columns(conn, table_name: str) -> set[str]:
    if not _table_exists(conn, table_name):
        return set()

    result = conn.execute(
        text("""
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = :table_name
        """),
        {"table_name": table_name},
    )
    return set(result.scalars().all())


def _first_column(columns: set[str], *candidates: str):
    """Return the first candidate column that exists in the table."""
    return next(
        (column for column in candidates if column in columns),
        None,
    )


def _normalize_run(row) -> dict:
    """Normalize database rows for the existing frontend components."""
    run = dict(row)

    run["run_id"] = run.get("run_id") or run.get("id")

    run["pipeline_name"] = (
        run.get("pipeline_name")
        or run.get("scraper_name")
        or PIPELINE_NAME
    )

    run["scraper_name"] = (
        run.get("scraper_name") or run["pipeline_name"]
    )

    run["item_type"] = run.get("item_type") or "VIDEO"

    if run.get("items_loaded") is None:
        run["items_loaded"] = run.get("targets_loaded") or 0

    if run.get("rows_inserted") is None:
        run["rows_inserted"] = run.get("rows_saved") or 0

    for key in (
        "items_processed",
        "rows_collected",
        "duplicates_skipped",
        "rows_filtered",
        "warnings",
        "errors",
    ):
        if run.get(key) is None:
            run[key] = 0

    if run.get("duration_seconds") is None:
        started = run.get("started_at")
        finished = run.get("finished_at")

        if started and finished:
            try:
                run["duration_seconds"] = max(
                    0, int((finished - started).total_seconds())
                )
            except (TypeError, ValueError, AttributeError):
                run["duration_seconds"] = None

    status = str(run.get("status") or "").upper()

    if status in FAILED_STATUSES and not run.get("error_message"):
        run["error_message"] = (
            run.get("status_message")
            or run.get("summary")
            or run.get("error_details")
        )

    return run


def _fetch_from_table(
    conn,
    table_name: str,
    columns: set[str],
    limit: int,
    shared: bool = False,
) -> list[dict]:
    """Read pipeline history without assuming every optional column exists."""
    if not columns:
        return []

    selected = [
        column for column in RUN_COLUMNS
        if column in columns
    ]

    if not selected:
        return []

    order_column = _first_column(
        columns, "started_at", "created_at", "id"
    )

    query = f"SELECT {', '.join(selected)} FROM {table_name}"
    params = {"limit": limit}

    if shared and "platform" in columns:
        query += " WHERE LOWER(platform) IN :platforms"
        params["platforms"] = list(PLATFORM_ALIASES)

        if "scraper_name" in columns:
            query += (
                " OR LOWER(COALESCE(scraper_name, '')) "
                "LIKE :scraper_pattern"
            )
            # Group OR conditions so they cannot bypass other filters.
            query = query.replace(
                " WHERE LOWER(platform) IN :platforms OR",
                " WHERE (LOWER(platform) IN :platforms OR",
            )
            query += ")"

            params["scraper_pattern"] = "%baidu%video%"

    if order_column:
        query += f" ORDER BY {order_column} DESC NULLS LAST"

    query += " LIMIT :limit"

    statement = text(query)

    if shared and "platform" in columns:
        statement = statement.bindparams(
            bindparam("platforms", expanding=True)
        )

    rows = conn.execute(statement, params).mappings().all()

    return [_normalize_run(row) for row in rows]


def _fetch_runs(conn, limit: int = 50) -> list[dict]:
    """Prefer the Baidu-specific run table; otherwise use shared history."""
    own_columns = _get_columns(
        conn, "baidu_video_pipeline_run"
    )

    if own_columns:
        return _fetch_from_table(
            conn,
            "baidu_video_pipeline_run",
            own_columns,
            limit,
        )

    shared_columns = _get_columns(conn, "scraper_runs")

    if shared_columns:
        return _fetch_from_table(
            conn,
            "scraper_runs",
            shared_columns,
            limit,
            shared=True,
        )

    return []


def _count_distinct(conn, table_name: str, columns: set[str],
                    column: str) -> int:
    if column not in columns:
        return 0

    result = conn.execute(
        text(
            f"SELECT COUNT(DISTINCT {column}) "
            f"FROM {table_name}"
        )
    )

    return int(result.scalar() or 0)


def _distribution(
    conn,
    table_columns: set[str],
    column: str,
    output_name: str,
    limit: int = 10,
) -> list[dict]:
    if column not in table_columns:
        return []

    rows = conn.execute(
        text(f"""
            SELECT
                {column} AS label,
                COUNT(*) AS videos
            FROM baidu_video_posts
            WHERE {column} IS NOT NULL
              AND TRIM(CAST({column} AS TEXT)) <> ''
            GROUP BY {column}
            ORDER BY COUNT(*) DESC
            LIMIT :limit
        """),
        {"limit": limit},
    ).mappings().all()

    return [
        {
            output_name: row["label"],
            "videos": int(row["videos"] or 0),
        }
        for row in rows
    ]


def _load_configured_keywords() -> list[dict]:
    """Read configured keywords without exposing scraper credentials."""
    try:
        from socialmon_backend.services.baidu_video_config_service import load_keywords

        return load_keywords()
    except Exception:  # DB errors must not break the overview
        return []


def get_overview() -> dict:
    """Return real Baidu Video data from the existing database."""
    with engine.connect() as conn:
        post_columns = _get_columns(conn, "baidu_video_posts")

        # Resolve actual column names instead of assuming a fixed schema.
        url_column = _first_column(
            post_columns, "video_url", "url", "share_url"
        )
        keyword_column = _first_column(
            post_columns, "keyword_used", "keyword"
        )
        author_column = _first_column(
            post_columns, "author", "author_name", "uploader"
        )
        source_column = _first_column(
            post_columns, "source", "platform"
        )
        title_column = _first_column(
            post_columns, "title", "video_title"
        )
        collected_column = _first_column(
            post_columns, "collected_time", "collected_at", "created_at"
        )
        posted_column = _first_column(
            post_columns, "posted_time", "published_at", "publish_time"
        )

        total_videos = (
            _count_distinct(
                conn, "baidu_video_posts", post_columns, url_column
            )
            if url_column else 0
        )

        unique_videos = total_videos

        total_keywords = (
            _count_distinct(
                conn, "baidu_video_posts",
                post_columns, keyword_column,
            )
            if keyword_column else 0
        )

        total_authors = (
            _count_distinct(
                conn, "baidu_video_posts",
                post_columns, author_column,
            )
            if author_column else 0
        )

        total_sources = (
            _count_distinct(
                conn, "baidu_video_posts",
                post_columns, source_column,
            )
            if source_column else 0
        )

        top_keywords = (
            _distribution(
                conn, post_columns, keyword_column, "keyword"
            )
            if keyword_column else []
        )

        top_sources = (
            _distribution(
                conn, post_columns, source_column, "source"
            )
            if source_column else []
        )

        last_collection = None
        recent_videos = []

        if post_columns and collected_column:
            last_collection = conn.execute(
                text(
                    f"SELECT MAX({collected_column}) "
                    "FROM baidu_video_posts"
                )
            ).scalar()

            field_map = (
                (url_column, "url"),
                (title_column, "title"),
                (source_column, "source"),
                (author_column, "author"),
                (keyword_column, "keyword"),
                (posted_column, "posted_time"),
                (collected_column, "collected_time"),
            )

            selected_columns = list(dict.fromkeys(
                column for column, _alias in field_map if column
            ))

            if selected_columns:
                rows = conn.execute(
                    text(f"""
                        SELECT {', '.join(selected_columns)}
                        FROM baidu_video_posts
                        ORDER BY {collected_column} DESC NULLS LAST
                        LIMIT 10
                    """)
                ).mappings().all()

                for row in rows:
                    recent_videos.append({
                        alias: row.get(column) if column else None
                        for column, alias in field_map
                    })

        runs = _fetch_runs(conn, 1)
        latest_run = runs[0] if runs else None

    status = str(
        (latest_run or {}).get("status") or ""
    ).upper()

    configured_keywords = sum(
        1 for keyword in _load_configured_keywords()
        if keyword.get("enabled", True) and keyword.get("keyword")
    )

    executive = {
        "total_videos": total_videos,
        "unique_videos": unique_videos,
        "total_keywords": total_keywords,
        "total_authors": total_authors,
        "total_sources": total_sources,
        "last_collection": last_collection,
        "configured_keywords": configured_keywords,
        "configured_pipelines": 1,
        "healthy_pipelines": int(
            bool(latest_run and status in OK_STATUSES)
        ),
        "failed_pipelines": int(
            bool(latest_run and status in FAILED_STATUSES)
        ),
    }

    return {
        "executive": executive,
        "pipelines": [latest_run] if latest_run else [],
        "latest_pipeline": latest_run,
        "top_keywords": top_keywords,
        "top_sources": top_sources,
        "recent_videos": recent_videos,

        # Backward-compatible fields used by existing UI code.
        "total_videos": total_videos,
        "unique_videos": unique_videos,
        "total_keywords": total_keywords,
        "total_authors": total_authors,
        "total_sources": total_sources,
        "last_collection": last_collection,
    }


def get_pipeline_runs() -> list[dict]:
    """Return recent runs; let the API expose unexpected database errors."""
    with engine.connect() as conn:
        return _fetch_runs(conn, 50)


# Cached for a few minutes and refreshed in the background: the overview recounts the whole table (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_overview  # noqa: E402
get_overview = cache_overview("baidu-video", get_overview)
