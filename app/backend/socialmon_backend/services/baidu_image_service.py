"""Database-backed overview and pipeline history for Baidu Image.

Reads the `baidu_images` and `baidu_image_pipeline_run` tables created by
social_media/BaiduImage/sql/baidu_image_tables.sql. Every query tolerates the
tables not existing yet (fresh database) and returns empty figures instead of
raising.
"""

from sqlalchemy import text

from socialmon_backend.database import engine


PIPELINE_NAME = "baidu_image_acjson_scraper"

OK_STATUSES = {"SUCCESS", "PARTIAL", "PARTIAL_SUCCESS"}
FAILED_STATUSES = {"FAILED", "ERROR", "FAILURE"}

RUN_COLUMNS = (
    "id",
    "run_id",
    "pipeline_name",
    "item_type",
    "status",
    "started_at",
    "finished_at",
    "duration_seconds",
    "items_loaded",
    "items_processed",
    "api_requests_made",
    "pages_fetched",
    "images_collected",
    "images_inserted",
    "duplicates_skipped",
    "images_downloaded",
    "translation_failures",
    "api_limit_hit",
    "blocked_hits",
    "output_file",
    "warnings",
    "errors",
    "status_message",
)


def _table_exists(conn, table_name: str) -> bool:
    return bool(conn.execute(
        text("""
            SELECT EXISTS (
                SELECT 1 FROM information_schema.tables
                WHERE table_schema = 'public' AND table_name = :t
            )
        """),
        {"t": table_name},
    ).scalar())


def _normalize_run(row) -> dict:
    """Add the generic keys the shared Baidu UI components read."""
    run = dict(row)

    run["scraper_name"] = run.get("pipeline_name") or PIPELINE_NAME
    run["pipeline_name"] = run["scraper_name"]
    run["item_type"] = run.get("item_type") or "KEYWORD"

    # Generic aliases so the same table/card code works for every Baidu platform.
    run["rows_collected"] = run.get("images_collected") or 0
    run["rows_inserted"] = run.get("images_inserted") or 0

    for key in (
        "items_loaded", "items_processed", "images_collected",
        "images_inserted", "duplicates_skipped", "warnings", "errors",
        "blocked_hits", "pages_fetched", "api_requests_made",
    ):
        if run.get(key) is None:
            run[key] = 0

    if run.get("duration_seconds") is None:
        started, finished = run.get("started_at"), run.get("finished_at")
        if started and finished:
            try:
                run["duration_seconds"] = max(0, int((finished - started).total_seconds()))
            except (TypeError, ValueError, AttributeError):
                run["duration_seconds"] = None

    status = str(run.get("status") or "").upper()
    run["error_message"] = (
        run.get("status_message") if status in FAILED_STATUSES else None
    )

    return run


def _fetch_runs(conn, limit: int = 50) -> list[dict]:
    if not _table_exists(conn, "baidu_image_pipeline_run"):
        return []

    rows = conn.execute(
        text(f"""
            SELECT {', '.join(RUN_COLUMNS)}
            FROM baidu_image_pipeline_run
            ORDER BY started_at DESC NULLS LAST, id DESC
            LIMIT :limit
        """),
        {"limit": limit},
    ).mappings().all()

    return [_normalize_run(row) for row in rows]


def _distribution(conn, column: str, output_name: str, limit: int = 10) -> list[dict]:
    rows = conn.execute(
        text(f"""
            SELECT TRIM({column}) AS label,
                   COUNT(*) AS images
            FROM baidu_images
            WHERE {column} IS NOT NULL AND TRIM({column}) <> ''
            GROUP BY TRIM({column})
            ORDER BY COUNT(*) DESC, TRIM({column})
            LIMIT :limit
        """),
        {"limit": limit},
    ).mappings().all()

    return [
        {output_name: row["label"], "images": int(row["images"] or 0)}
        for row in rows
    ]


def _load_configured_keywords() -> int:
    """Number of enabled keywords in the scraper config (0 if unreadable)."""
    try:
        from socialmon_backend.services.baidu_image_config_service import load_keywords

        return sum(
            1 for k in load_keywords()
            if k.get("enabled", True) and k.get("keyword")
        )
    except (ImportError, OSError, ValueError, TypeError, KeyError):
        return 0


def get_overview() -> dict:
    """Return real Baidu Image data from the existing database."""
    total_images = unique_images = 0
    total_keywords = total_sources = total_categories = 0
    last_collection = None
    top_keywords: list[dict] = []
    top_sources: list[dict] = []
    recent_images: list[dict] = []

    with engine.connect() as conn:
        if _table_exists(conn, "baidu_images"):
            totals = conn.execute(text("""
                SELECT
                    COUNT(*)                              AS total_images,
                    MAX(collected_time)                   AS last_collection
                FROM baidu_images
            """)).mappings().one()

            total_images = int(totals["total_images"] or 0)
            unique_images = total_images
            last_collection = totals["last_collection"]

            top_keywords = _distribution(conn, "keyword_original", "keyword")
            top_sources = _distribution(conn, "source_site", "source")
            total_keywords = len(top_keywords)
            total_sources = len(top_sources)
            total_categories = int(conn.execute(text(
                "SELECT COUNT(DISTINCT category) FROM baidu_images WHERE category IS NOT NULL"
            )).scalar() or 0)

            rows = conn.execute(text("""
                SELECT image_url, thumb_url, source_page_url, source_page_title,
                       source_site, keyword_original, category,
                       posted_time, collected_time
                FROM baidu_images
                ORDER BY id DESC
                LIMIT 10
            """)).mappings().all()

            recent_images = [
                {
                    "url": row["image_url"] or row["thumb_url"],
                    "thumb_url": row["thumb_url"],
                    "page_url": row["source_page_url"],
                    "title": row["source_page_title"],
                    "source": row["source_site"],
                    "keyword": row["keyword_original"],
                    "category": row["category"],
                    "posted_time": row["posted_time"],
                    "collected_time": row["collected_time"],
                }
                for row in rows
            ]

        runs = _fetch_runs(conn, 1)

    latest_run = runs[0] if runs else None
    status = str((latest_run or {}).get("status") or "").upper()

    executive = {
        "total_images": total_images,
        "unique_images": unique_images,
        "total_keywords": total_keywords,
        "total_sources": total_sources,
        "total_categories": total_categories,
        "last_collection": last_collection,
        "configured_keywords": _load_configured_keywords(),
        "configured_pipelines": 1,
        "healthy_pipelines": int(bool(latest_run and status in OK_STATUSES)),
        "failed_pipelines": int(bool(latest_run and status in FAILED_STATUSES)),
    }

    return {
        "executive": executive,
        "pipelines": [latest_run] if latest_run else [],
        "latest_pipeline": latest_run,
        "top_keywords": top_keywords,
        "top_sources": top_sources,
        "recent_images": recent_images,
    }


def get_pipeline_runs() -> list[dict]:
    """Return recent runs; let the API expose unexpected database errors."""
    with engine.connect() as conn:
        return _fetch_runs(conn, 50)


# Cached for a few minutes and refreshed in the background: the overview recounts the whole table (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_overview  # noqa: E402
get_overview = cache_overview("baidu-image", get_overview)
