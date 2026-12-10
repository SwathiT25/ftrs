"""Diagnostics: GET /platforms/rocket-chat/debug  -> why is the UI empty?"""
from sqlalchemy import text

from socialmon_backend.database import engine
from socialmon_backend.services.rocketchat_config_service import config_file, load_channels


def get_debug():
    path = config_file()
    out = {
        "config_path": str(path),
        "config_exists": True,   # DB-backed (monitor_targets), no file
        "channels_parsed": load_channels(),
        "tables": [],
        "scraper_runs_platforms": [],
        "message_columns": {},
    }
    try:
        with engine.connect() as conn:
            tables = [
                r[0]
                for r in conn.execute(
                    text(
                        """
                        SELECT table_name FROM information_schema.tables
                        WHERE table_schema = 'public'
                          AND (table_name ILIKE '%rocket%' OR table_name = 'scraper_runs')
                        """
                    )
                )
            ]
            out["tables"] = tables

            if "scraper_runs" in tables:
                out["scraper_runs_platforms"] = [
                    {k: str(v) for k, v in r.items()}
                    for r in conn.execute(
                        text(
                            """
                            SELECT platform, scraper_name, COUNT(*) AS runs,
                                   MAX(started_at) AS last_run
                            FROM scraper_runs
                            GROUP BY platform, scraper_name
                            ORDER BY last_run DESC NULLS LAST
                            """
                        )
                    ).mappings()
                ]

            for t in tables:
                if t == "scraper_runs":
                    continue
                cols = [
                    r[0]
                    for r in conn.execute(
                        text(
                            "SELECT column_name FROM information_schema.columns "
                            "WHERE table_schema='public' AND table_name=:t"
                        ),
                        {"t": t},
                    )
                ]
                count = conn.execute(text(f'SELECT COUNT(*) FROM "{t}"')).scalar()
                out["message_columns"][t] = {"rows": count, "columns": cols}
    except Exception as exc:
        out["error"] = str(exc)
    return out