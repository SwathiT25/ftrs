"""Element data from PostgreSQL, so the Element pages work without the collector's local SQLite file.

* messages        -> public.kashmirfight_posts (the collector's data is loaded there)
* pipeline runs   -> public.scraper_runs, platform = 'element' (central run logging)

Every function returns None when the database has nothing for Element, so callers can fall back to
the old SQLite reader.
"""
from sqlalchemy import text

from socialmon_backend.database import engine

MEDIA_TYPES = ("image", "video", "audio", "document")
RUN_LABEL = "Element Room Scraper"


def _scalar(conn, sql, **p):
    return conn.execute(text(sql), p).scalar()


def has_messages() -> bool:
    try:
        with engine.connect() as c:
            return bool(_scalar(c, "SELECT EXISTS (SELECT 1 FROM kashmirfight_posts)"))
    except Exception:
        return False


def overview_parts() -> dict | None:
    """Totals, top rooms/senders and recent messages from kashmirfight_posts."""
    try:
        with engine.connect() as c:
            if not _scalar(c, "SELECT EXISTS (SELECT 1 FROM kashmirfight_posts)"):
                return None
            t = c.execute(text("""
                SELECT COUNT(*) AS total_messages,
                       COUNT(DISTINCT dedupe_key) AS unique_messages,
                       COUNT(DISTINCT room_name) AS total_rooms,
                       COUNT(DISTINCT username) AS total_senders,
                       COUNT(*) FILTER (WHERE message_type = ANY(:media)) AS total_media,
                       MAX(posted_at) AS last_collection
                FROM kashmirfight_posts"""), {"media": list(MEDIA_TYPES)}).mappings().one()
            recent = [dict(r) for r in c.execute(text("""
                SELECT id, room_name, username, message_content, message_type,
                       posted_at AS timestamp, element_web_link
                FROM kashmirfight_posts ORDER BY posted_at DESC NULLS LAST, id DESC LIMIT 10""")).mappings()]
            rooms = [dict(r) for r in c.execute(text("""
                SELECT room_name AS room, COUNT(*) AS messages FROM kashmirfight_posts
                WHERE room_name IS NOT NULL GROUP BY 1 ORDER BY 2 DESC LIMIT 10""")).mappings()]
            senders = [dict(r) for r in c.execute(text("""
                SELECT username AS sender, COUNT(*) AS messages FROM kashmirfight_posts
                WHERE username IS NOT NULL AND btrim(username) <> '' GROUP BY 1 ORDER BY 2 DESC LIMIT 10""")).mappings()]
        return {"totals": dict(t), "recent": recent, "top_rooms": rooms, "top_senders": senders}
    except Exception:
        return None


def _normalize(r: dict) -> dict:
    status = (r["status"] or "").upper()
    saved = r["items_saved"] or 0
    started, finished = r["started_at"], r["finished_at"]
    duration = (finished - started).total_seconds() if started and finished else None
    err = r.get("status_message") if status in ("FAILED", "PARTIAL") else None
    return {
        "run_id": str(r["run_id"]), "platform": "element", "scraper_name": r["scraper_name"],
        "pipeline_name": RUN_LABEL, "target_type": "room", "status": status,
        "started_at": started.isoformat() if started else None,
        "finished_at": finished.isoformat() if finished else None,
        "duration_seconds": duration,
        "items_loaded": r["targets_loaded"] or 0, "items_processed": r["items_processed"] or 0,
        "rows_collected": r["items_processed"] or 0, "rows_inserted": saved,
        "duplicates_skipped": r["duplicates"] or 0, "warnings": 0, "errors": r["errors"] or 0,
        "error_summary": err,
        "status_message": r.get("status_message") or f"{saved} new messages saved",
    }


def central_runs(limit: int = 50) -> list[dict] | None:
    try:
        with engine.connect() as c:
            rows = c.execute(text("""
                SELECT run_id, scraper_name, status, started_at, finished_at, targets_loaded,
                       items_processed, items_saved, duplicates, errors, status_message
                FROM scraper_runs WHERE platform = 'element'
                ORDER BY started_at DESC LIMIT :n"""), {"n": int(limit)}).mappings().all()
        return [_normalize(dict(r)) for r in rows] or None
    except Exception:
        return None


def central_pipeline_stats(date_filter, group_by: str) -> tuple[list, list] | None:
    """(runs per period, current status per pipeline) from scraper_runs."""
    unit = group_by if group_by in ("hour", "day", "week", "month") else "day"
    try:
        with engine.connect() as c:
            if not _scalar(c, "SELECT EXISTS (SELECT 1 FROM scraper_runs WHERE platform = 'element')"):
                return None
            p = {"u": unit}
            where = "platform = 'element'"
            if date_filter:
                where += " AND started_at >= :f"
                p["f"] = date_filter
            runs = [dict(r) for r in c.execute(text(f"""
                SELECT date_trunc(:u, started_at AT TIME ZONE 'Asia/Kolkata')::date AS run_date,
                       COUNT(*) AS runs, COALESCE(SUM(items_processed),0) AS items_processed,
                       COALESCE(SUM(items_processed),0) AS rows_collected,
                       COALESCE(SUM(items_saved),0) AS rows_inserted
                FROM scraper_runs WHERE {where} GROUP BY 1 ORDER BY 1"""), p).mappings()]
            latest = c.execute(text("""
                SELECT DISTINCT ON (scraper_name) scraper_name, status
                FROM scraper_runs WHERE platform = 'element' ORDER BY scraper_name, started_at DESC""")).all()
        health = {"Healthy": 0, "Running": 0, "Failed": 0}
        for _, status in latest:
            s = (status or "").upper()
            health["Running" if s == "RUNNING" else "Healthy" if s in ("SUCCESS", "PARTIAL", "SKIPPED") else "Failed"] += 1
        return runs, [{"status": k, "total": v} for k, v in health.items()]
    except Exception:
        return None
