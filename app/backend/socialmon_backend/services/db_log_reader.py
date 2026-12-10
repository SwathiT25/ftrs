"""DB-backed replacement for the per-platform *_log_service file readers.

Every scraper writes its log lines to public.platform_log_entries (see social_media/central_logging).
install_db_logs() wraps a log service module's get_log_metadata()/get_logs() so the Logs pages
return the SAME response shape as the file readers (events with level/message/friendly_message/
error_type/traceback, pagination fields) but read from the database, which works wherever the
scrapers run.

LOGS_SOURCE env:  db    -> always the DB
                  files -> always the old file readers
                  auto  -> DB when it holds rows for the platform, otherwise the file reader (default)
LOG_DISPLAY_TZ env: timezone used for date/hour filters and displayed times (default Asia/Kolkata,
                    the scraper hosts' local time that the old log files were written in).
"""
from __future__ import annotations

import calendar
import os
import time
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import text

from socialmon_backend.database import engine

PAGE_SIZE = 100
TZ = ZoneInfo(os.getenv("LOG_DISPLAY_TZ", "Asia/Kolkata"))
_EXC_LINE = re.compile(r"^([A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt|Warning|Timeout|Failure)\w*)\s*:")


def _source() -> str:
    return os.getenv("LOGS_SOURCE", "db").strip().lower()


def _keys(platform: str) -> list[str]:
    p = platform.lower()
    return list({p, p.replace("-", "_"), p.replace("_", "-"), p.replace("-", "").replace("_", "")})


def has_rows(platform: str) -> bool:
    try:
        with engine.connect() as c:
            return bool(c.execute(text("SELECT 1 FROM platform_log_entries WHERE platform = ANY(:k) LIMIT 1"),
                                  {"k": _keys(platform)}).first())
    except Exception:
        return False


def db_latest(platform: str):
    with engine.connect() as c:
        now = datetime.now(TZ)
        start_cur = datetime(now.year, now.month, 1, tzinfo=TZ)
        r = c.execute(text("SELECT max(logged_at) FROM platform_log_entries WHERE platform = ANY(:k) AND logged_at >= :st"),
                      {"k": _keys(platform), "st": start_cur}).scalar()
        if r is not None:
            return r
        return c.execute(text("SELECT max(logged_at) FROM platform_log_entries WHERE platform = ANY(:k)"),
                         {"k": _keys(platform)}).scalar()


def _label(name: str, labels: dict | None) -> str:
    return (labels or {}).get(name) or name.replace("_", " ").title()


def db_metadata(platform: str, labels: dict | None = None, always_list: tuple = ()) -> dict:
    with engine.connect() as c:
        ym = c.execute(text("""
            SELECT DISTINCT to_char(logged_at AT TIME ZONE :tz,'YYYY') y, to_char(logged_at AT TIME ZONE :tz,'MM') m
            FROM platform_log_entries WHERE platform = ANY(:k) ORDER BY 1,2"""),
            {"k": _keys(platform), "tz": str(TZ)}).all()
        names = [r[0] for r in c.execute(text(
            "SELECT DISTINCT scraper_name FROM platform_log_entries WHERE platform = ANY(:k) ORDER BY 1"),
            {"k": _keys(platform)}).all()]
    years: dict[str, list] = {}
    for y, m in ym:
        years.setdefault(y, []).append({"value": m, "label": calendar.month_name[int(m)]})
    return {"years": [{"year": y, "months": ms} for y, ms in years.items()],
            "pipelines": [{"value": n, "label": _label(n, labels)}
                          for n in sorted(set(names) | set(always_list))]}


def _split_traceback(message: str) -> tuple[str, str | None, str | None]:
    """Split a stored multi-line message into (message, traceback, error_type).

    Handles logger.exception() output ('text\\nTraceback (most recent call last):...\\nValueError: x')
    and the legacy structured error blocks the central logger stores as
    'Friendly message\\nException Type : T\\n<traceback lines>'."""
    message = message.replace(": Traceback (most recent call last)", ":\nTraceback (most recent call last)", 1)
    if "\n" not in message and not message.startswith("Traceback (most recent call last)"):
        return message, None, None
    lines = message.splitlines()
    etype = None
    head: list[str] = []
    tb_start = None
    for idx, ln in enumerate(lines):
        if ln.startswith("Traceback (most recent call last)"):
            tb_start = idx
            break
        if ln.startswith("Exception Type :") and etype is None:
            etype = ln.split(":", 1)[1].strip()
        else:
            head.append(ln)
    tb = "\n".join(lines[tb_start:]).strip() if tb_start is not None else None
    if tb is None and etype is None:
        return message, None, None
    if etype is None and tb:
        last = [l for l in tb.splitlines() if l.strip()][-1]
        mt = _EXC_LINE.match(last)
        etype = mt.group(1) if mt else None
    first = next((l.strip() for l in head if l.strip()), None) or (tb.splitlines()[-1] if tb else message)
    return first, tb, etype


def _event(row, level_override=None) -> dict:
    ts: datetime = row["logged_at"].astimezone(TZ)
    level = row["level"]
    msg, tb, etype = _split_traceback(row["message"] or "")
    return {
        "timestamp": ts.replace(tzinfo=None).isoformat(),
        "date": ts.strftime("%Y-%m-%d"), "time": ts.strftime("%H:%M:%S"),
        "hour": ts.hour, "minute": ts.minute,
        "level": level, "message": msg, "friendly_message": msg,
        "error_type": etype or level, "traceback": tb,
        "run_id": str(row["run_id"]) if row.get("run_id") else None,
        "logger": row.get("logger_name"),
    }


def db_logs(platform: str, pipeline: str, year=None, month=None, day=None, hour=None,
            level=None, search=None, page=1, parser=None) -> dict:
    keys = _keys(platform)
    where = ["platform = ANY(:k)"]
    params: dict = {"k": keys, "tz": str(TZ)}
    p_filter = ""
    if pipeline and pipeline.lower() != "all":
        where.append("scraper_name = :p")
        params["p"] = pipeline
        p_filter = "AND scraper_name = :p"
    local = "(logged_at AT TIME ZONE :tz)"
    with engine.connect() as c:
        if year is None and month is None:   # default to current month if has data, else latest month
            now = datetime.now(TZ)
            start_cur = datetime(now.year, now.month, 1, tzinfo=TZ)
            has_cur = c.execute(text(f"SELECT 1 FROM platform_log_entries WHERE platform = ANY(:k) {p_filter} AND logged_at >= :st LIMIT 1"),
                                {**params, "st": start_cur}).first()
            if has_cur:
                year, month = str(now.year), str(now.month)
            else:
                r = c.execute(text(f"SELECT to_char(max({local}),'YYYY'), to_char(max({local}),'MM') "
                                   f"FROM platform_log_entries WHERE platform = ANY(:k) {p_filter}"),
                              params).first()
                if r and r[0]:
                    year, month = r
        if year is not None and month is not None:
            y_i, m_i = int(year), int(month)
            st = datetime(y_i, m_i, 1, tzinfo=TZ)
            en = datetime(y_i + 1, 1, 1, tzinfo=TZ) if m_i == 12 else datetime(y_i, m_i + 1, 1, tzinfo=TZ)
            where.append("logged_at >= :m_st AND logged_at < :m_en")
            params["m_st"] = st
            params["m_en"] = en
        elif year is not None:
            y_i = int(year)
            where.append("logged_at >= :y_st AND logged_at < :y_en")
            params["y_st"] = datetime(y_i, 1, 1, tzinfo=TZ)
            params["y_en"] = datetime(y_i + 1, 1, 1, tzinfo=TZ)
        elif month is not None:
            where.append(f"to_char({local},'MM') = :m"); params["m"] = str(month).zfill(2)
        if day:
            where.append(f"to_char({local},'DD') = :d"); params["d"] = str(day).zfill(2)
        if hour is not None:
            where.append(f"extract(hour from {local}) = :h"); params["h"] = int(hour)
        if level and str(level).strip().upper() != "ALL":
            where.append("level = :lv"); params["lv"] = str(level).strip().upper()
        if search:
            where.append("message ILIKE :s"); params["s"] = f"%{search}%"
        w = " AND ".join(where)
        filtered = any([day, hour is not None, (level and str(level).strip().upper() != "ALL"), search])
        total = c.execute(text(f"SELECT count(*) FROM platform_log_entries WHERE {w}"), params).scalar_one()
        if filtered:
            q = f"SELECT * FROM platform_log_entries WHERE {w} ORDER BY logged_at DESC, id DESC LIMIT :lim OFFSET :off"
            params.update(lim=PAGE_SIZE, off=(page - 1) * PAGE_SIZE)
            total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        else:
            q = f"SELECT * FROM platform_log_entries WHERE {w} ORDER BY logged_at DESC, id DESC LIMIT 500"
            total_pages = 1
        rows = [dict(r) for r in c.execute(text(q), params).mappings().all()]
    events = [_event(r) for r in rows]
    if parser is not None and rows:
        events = _enrich(events, rows, parser)
    return {"pipeline": pipeline, "page": page, "page_size": PAGE_SIZE, "total_pages": total_pages,
            "total_events": total, "returned_events": len(events),
            "is_truncated": (not filtered) and total > 500, "events": events, "source": "db"}


def _enrich(events, rows, parser):
    """Use the platform's own parser for event_type/details when it understands the DB lines 1:1."""
    try:
        lines = []
        for r in reversed(rows):
            t = r["logged_at"].astimezone(TZ)
            lines.append(f"{t:%Y-%m-%d %H:%M:%S},{t.microsecond // 1000:03d} | {r['level']} | "
                         f"{(r['message'] or '').splitlines()[0] if r['message'] else ''}")
        parsed = parser(lines)
        if len(parsed) != len(events):
            return events
        parsed.reverse()
        out = []
        for e, p in zip(events, parsed):
            if p.get("level") != e["level"]:
                return events
            e2 = dict(e)
            for k in ("event_type", "details"):
                if k in p:
                    e2[k] = p[k]
            out.append(e2)
        return out
    except Exception:
        return events


def install_db_logs(g: dict, platform: str, labels: dict | None = None, always_list: tuple = ()) -> None:
    """Wrap get_log_metadata/get_logs in a service module's globals() (call at the bottom)."""
    file_meta, file_logs = g["get_log_metadata"], g["get_logs"]
    parser = g.get("parse_log_lines")
    labels = labels if labels is not None else g.get("PIPELINE_LABELS")

    cache: dict = {}

    def db_is_current() -> bool:
        """auto mode: the DB wins unless the old log files hold clearly newer events (e.g. the DB only has
        a few old test rows while the scrapers still write files)."""
        try:
            latest = db_latest(platform)
            newest = None
            for pipe in file_meta().get("pipelines", [])[:8]:
                events = file_logs(pipeline=pipe["value"]).get("events") or []
                if events:
                    ts = datetime.fromisoformat(events[0]["timestamp"]).replace(tzinfo=TZ)
                    newest = ts if newest is None or ts > newest else newest
            if newest is None or latest is None:
                return True
            return latest + timedelta(days=1) >= newest
        except Exception:
            return True

    def use_db() -> bool:
        s = _source()
        if s != "auto":
            return s == "db"
        if not has_rows(platform):
            return False
        hit = cache.get("v")
        if hit and time.time() - hit[0] < 60:
            return hit[1]
        ok = db_is_current()
        cache["v"] = (time.time(), ok)
        return ok

    def get_log_metadata():
        if use_db():
            try:
                return db_metadata(platform, labels, always_list)
            except Exception:
                if _source() == "db":
                    raise
        return file_meta()

    def get_logs(pipeline, year=None, month=None, day=None, hour=None, level=None, search=None, page=1, **kw):
        if use_db():
            try:
                return db_logs(platform, pipeline, year, month, day, hour, level, search, page, parser)
            except Exception:
                if _source() == "db":
                    raise
        return file_logs(pipeline=pipeline, year=year, month=month, day=day, hour=hour,
                         level=level, search=search, page=page, **kw)

    g["get_log_metadata"], g["get_logs"] = get_log_metadata, get_logs
