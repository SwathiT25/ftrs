"""Overview + pipeline runs for Truecaller.

Pipeline runs come from the shared scraper_runs table (platform 'truecaller').
"Content collected" comes from truecaller_numbers (one row per unique E.164).
"""
from sqlalchemy import bindparam, text

from socialmon_backend.database import engine

NOT_STALE = True

PLATFORM_ALIASES = ("truecaller",)
DEFAULT_PIPELINE = "truecaller_phone_scraper"
NUMBERS_TABLE = "truecaller_numbers"


# ============================================================
# HELPERS
# ============================================================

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


RUN_COLUMNS = [
    "run_id", "id", "platform", "scraper_name", "target_type", "status",
    "started_at", "finished_at", "targets_loaded", "targets_processed",
    "items_processed", "items_saved", "duplicates", "errors",
    "error_summary", "status_message",
]


def _normalize_run(row) -> dict:
    """Map a scraper_runs row onto the field names the run table / status card read."""
    run = dict(row)

    run["run_id"] = str(run.get("run_id") or run.get("id") or "")
    run["pipeline_name"] = run.get("scraper_name") or DEFAULT_PIPELINE
    run["items_loaded"] = run.get("targets_loaded") or 0
    run["items_processed"] = run.get("items_processed") or 0
    run["rows_collected"] = run["items_processed"]
    run["rows_inserted"] = run.get("items_saved") or 0
    run["duplicates_skipped"] = run.get("duplicates") or 0
    run["warnings"] = 0
    run["errors"] = run.get("errors") or 0
    run["debug_details"] = run.get("status_message")

    if run.get("started_at") and run.get("finished_at"):
        try:
            run["duration_seconds"] = (run["finished_at"] - run["started_at"]).total_seconds()
        except Exception:
            run["duration_seconds"] = None
    else:
        run["duration_seconds"] = None

    return run


def _fetch_runs(conn, limit: int):
    if not _table_exists(conn, "scraper_runs"):
        return []

    columns = _get_columns(conn, "scraper_runs")
    if "platform" not in columns:
        return []

    selected = [c for c in RUN_COLUMNS if c in columns]
    rows = conn.execute(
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
    ).mappings().all()

    return [_normalize_run(r) for r in rows]


def _scalar(conn, sql, params=None):
    return conn.execute(text(sql), params or {}).scalar()


def _rows(conn, sql, params=None):
    return [dict(r) for r in conn.execute(text(sql), params or {}).mappings().all()]


# ============================================================
# OVERVIEW
# ============================================================

def get_overview():
    content = {
        "total_numbers": 0,
        "valid_numbers": 0,
        "countries": 0,
        "carriers": 0,
        "collected_this_month": 0,
        "duplicate_lookups": 0,
        "last_collection": None,
    }
    recent_numbers, top_countries, top_carriers = [], [], []
    latest_run = None
    runs = []

    with engine.connect() as conn:
        runs = _fetch_runs(conn, 1)
        latest_run = runs[0] if runs else None

        if _table_exists(conn, NUMBERS_TABLE):
            content["total_numbers"] = _scalar(
                conn, f"SELECT COUNT(DISTINCT e164) FROM {NUMBERS_TABLE}") or 0
            content["valid_numbers"] = _scalar(
                conn, f"SELECT COUNT(*) FROM {NUMBERS_TABLE} WHERE valid IS TRUE") or 0
            content["countries"] = _scalar(
                conn, f"""SELECT COUNT(DISTINCT country_iso) FROM {NUMBERS_TABLE}
                          WHERE country_iso IS NOT NULL AND country_iso <> ''""") or 0
            content["carriers"] = _scalar(
                conn, f"""SELECT COUNT(DISTINCT carrier) FROM {NUMBERS_TABLE}
                          WHERE carrier IS NOT NULL AND carrier NOT IN ('', 'Unknown')""") or 0
            content["collected_this_month"] = _scalar(
                conn, f"""SELECT COUNT(*) FROM {NUMBERS_TABLE}
                          WHERE collected_time >= DATE_TRUNC('month', NOW())""") or 0
            content["duplicate_lookups"] = _scalar(
                conn, f"SELECT COALESCE(SUM(lookup_count - 1), 0) FROM {NUMBERS_TABLE}") or 0
            content["last_collection"] = _scalar(
                conn, f"SELECT MAX(collected_time) FROM {NUMBERS_TABLE}")

            recent_numbers = _rows(
                conn,
                f"""SELECT e164 AS number, country_iso, country_name, region_geo,
                           carrier, line_type, valid, category, collected_time
                    FROM {NUMBERS_TABLE}
                    ORDER BY collected_time DESC NULLS LAST LIMIT 10""")

            top_countries = _rows(
                conn,
                f"""SELECT COALESCE(NULLIF(country_name, ''), country_iso) AS country,
                           COUNT(*) AS numbers
                    FROM {NUMBERS_TABLE}
                    WHERE country_iso IS NOT NULL AND country_iso <> ''
                    GROUP BY 1 ORDER BY numbers DESC LIMIT 10""")

            top_carriers = _rows(
                conn,
                f"""SELECT carrier, COUNT(*) AS numbers
                    FROM {NUMBERS_TABLE}
                    WHERE carrier IS NOT NULL AND carrier NOT IN ('', 'Unknown')
                    GROUP BY carrier ORDER BY numbers DESC LIMIT 10""")

    status = str((latest_run or {}).get("status", "")).upper()

    executive = {
        **content,
        "configured_pipelines": 1,
        "healthy_pipelines": 1 if status in ("SUCCESS", "PARTIAL", "PARTIAL_SUCCESS") else 0,
        "failed_pipelines": 1 if status in ("FAILED", "ERROR", "FAILURE") else 0,
    }

    return {
        "executive": executive,
        "content_collected": content,
        "pipelines": [latest_run] if latest_run else [],
        "latest_pipeline": latest_run,
        "recent_numbers": recent_numbers,
        "top_countries": top_countries,
        "top_carriers": top_carriers,
    }


# ============================================================
# PIPELINE RUNS
# ============================================================

def get_pipeline_runs():
    try:
        with engine.connect() as conn:
            return _fetch_runs(conn, 50)
    except Exception as exc:
        print(f"[Truecaller] Could not load pipeline runs: {exc}")
        return []


# Cached for a few minutes and refreshed in the background: the overview recounts the whole table (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_overview  # noqa: E402
get_overview = cache_overview("truecaller", get_overview)
