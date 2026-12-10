"""Overview + pipeline runs for WeChat.

Pipeline runs come from public.scraper_runs (platform = 'wechat').
Collected articles come from public.wechat_posts.
"""

from sqlalchemy import bindparam, text

from socialmon_backend.database import engine
from socialmon_backend.services.pipeline_filters import effective_status_sql
from socialmon_backend.services.wechat_config_service import load_keywords

PLATFORM_ALIASES = ("wechat", "we_chat")
DEFAULT_PIPELINE = "wechat_apify_scraper"
POSTS_TABLE = "wechat_posts"

OK_STATUSES = {"SUCCESS", "PARTIAL", "PARTIAL_SUCCESS"}
FAILED_STATUSES = {"FAILED", "ERROR", "FAILURE", "TIMEOUT"}

RUN_COLUMNS = [
    "run_id",
    "id",
    "platform",
    "scraper_name",
    "target_type",
    "status",
    "started_at",
    "finished_at",
    "targets_loaded",
    "targets_processed",
    "items_processed",
    "items_saved",
    "duplicates",
    "errors",
    "error_summary",
    "status_message",
]


def _table_exists(conn, table_name: str) -> bool:
    return bool(
        conn.execute(
            text(
                """
                SELECT EXISTS (
                    SELECT 1 FROM information_schema.tables
                    WHERE table_schema = 'public' AND table_name = :t
                )
                """
            ),
            {"t": table_name},
        ).scalar()
    )


def _get_columns(conn, table_name: str) -> set[str]:
    if not _table_exists(conn, table_name):
        return set()
    return set(
        conn.execute(
            text(
                """
                SELECT column_name FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = :t
                """
            ),
            {"t": table_name},
        ).scalars().all()
    )


def _normalize_run(row) -> dict:
    run = dict(row)

    run["run_id"] = str(run.get("run_id") or run.get("id") or "")
    run["pipeline_name"] = run.get("scraper_name") or DEFAULT_PIPELINE
    run["scraper_name"] = run["pipeline_name"]
    run["item_type"] = str(run.get("target_type") or "KEYWORD").upper()
    run["status"] = str(run.get("status") or "UNKNOWN").upper()
    run["items_loaded"] = run.get("targets_loaded") or 0
    run["items_processed"] = run.get("targets_processed") or run.get("items_processed") or 0
    run["rows_collected"] = run.get("items_processed") or 0
    run["rows_inserted"] = run.get("items_saved") or 0
    run["duplicates_skipped"] = run.get("duplicates") or 0
    run["warnings"] = 0
    run["errors"] = run.get("errors") or 0
    run["error_message"] = (
        run.get("status_message") if run["status"] in FAILED_STATUSES else None
    )

    if run.get("started_at") and run.get("finished_at"):
        try:
            run["duration_seconds"] = max(
                0, int(round((run["finished_at"] - run["started_at"]).total_seconds()))
            )
        except Exception:
            run["duration_seconds"] = None
    else:
        run["duration_seconds"] = None

    return run


def _fetch_runs(conn, limit: int = 50) -> list[dict]:
    if not _table_exists(conn, "scraper_runs"):
        return []

    columns = _get_columns(conn, "scraper_runs")
    if "platform" not in columns:
        return []

    selected = [
        f"{effective_status_sql()} AS status" if c == "status" else c
        for c in RUN_COLUMNS
        if c in columns
    ]
    rows = (
        conn.execute(
            text(
                f"""
                SELECT {", ".join(selected)}
                FROM scraper_runs
                WHERE LOWER(platform) IN :platforms
                ORDER BY started_at DESC NULLS LAST
                LIMIT {int(limit)}
                """
            ).bindparams(bindparam("platforms", expanding=True)),
            {"platforms": list(PLATFORM_ALIASES)},
        )
        .mappings()
        .all()
    )

    return [_normalize_run(r) for r in rows]


def _configured_keywords_count() -> int:
    try:
        return sum(1 for k in load_keywords() if k.get("enabled", True) and k.get("keyword"))
    except Exception:
        return 0


def get_overview() -> dict:
    total_posts = unique_posts = total_keywords = total_accounts = 0
    last_collection = None
    recent_posts: list[dict] = []
    top_keywords: list[dict] = []

    with engine.connect() as conn:
        runs = _fetch_runs(conn, 1)
        latest_run = runs[0] if runs else None

        if _table_exists(conn, POSTS_TABLE):
            totals = (
                conn.execute(
                    text(
                        f"""
                        SELECT
                            COUNT(*) AS total_posts,
                            COUNT(DISTINCT article_key) AS unique_posts,
                            COUNT(DISTINCT keyword) AS total_keywords,
                            COUNT(DISTINCT account_name) AS total_accounts,
                            MAX(COALESCE(collected_at, scraped_at, published_at)) AS last_collection
                        FROM {POSTS_TABLE}
                        """
                    )
                )
                .mappings()
                .one()
            )
            total_posts = int(totals["total_posts"] or 0)
            unique_posts = int(totals["unique_posts"] or 0)
            total_keywords = int(totals["total_keywords"] or 0)
            total_accounts = int(totals["total_accounts"] or 0)
            last_collection = totals["last_collection"]

            recent_posts = [
                dict(r)
                for r in conn.execute(
                    text(
                        f"""
                        SELECT
                            keyword,
                            COALESCE(title, LEFT(content_text, 120)) AS title,
                            COALESCE(account_name, author) AS author_name,
                            published_at AS created_at_utc,
                            COALESCE(article_url, permanent_url) AS url
                        FROM {POSTS_TABLE}
                        ORDER BY COALESCE(collected_at, scraped_at, published_at) DESC NULLS LAST, id DESC
                        LIMIT 10
                        """
                    )
                )
                .mappings()
                .all()
            ]

            top_keywords = [
                dict(r)
                for r in conn.execute(
                    text(
                        f"""
                        SELECT keyword, COUNT(*) AS posts
                        FROM {POSTS_TABLE}
                        WHERE keyword IS NOT NULL AND TRIM(keyword) <> ''
                        GROUP BY keyword
                        ORDER BY posts DESC
                        LIMIT 10
                        """
                    )
                )
                .mappings()
                .all()
            ]

    status = str((latest_run or {}).get("status") or "").upper()
    executive = {
        "total_posts": total_posts,
        "unique_posts": unique_posts,
        "total_keywords": total_keywords,
        "total_accounts": total_accounts,
        "last_collection": last_collection,
        "configured_keywords": _configured_keywords_count(),
        "configured_pipelines": 1,
        "healthy_pipelines": int(bool(latest_run and status in OK_STATUSES)),
        "failed_pipelines": int(bool(latest_run and status in FAILED_STATUSES)),
    }

    return {
        "executive": executive,
        "pipelines": [latest_run] if latest_run else [],
        "latest_pipeline": latest_run,
        "recent_posts": recent_posts,
        "top_keywords": top_keywords,
    }


def get_pipeline_runs() -> list[dict]:
    with engine.connect() as conn:
        return _fetch_runs(conn, 50)


# Cached for a few minutes and refreshed in the background: the overview recounts the whole table (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_overview  # noqa: E402
get_overview = cache_overview("wechat", get_overview)
