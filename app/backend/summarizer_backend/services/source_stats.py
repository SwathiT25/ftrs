"""Counts and freshness of each News source family, for the Source picker (GET /api/summarizer/sources).

Read-only and cached for a few minutes: the numbers are a hint beside each choice, not a search input."""
from __future__ import annotations

import logging
import threading
import time
from datetime import date, datetime
from typing import Any

logger = logging.getLogger(__name__)

_TTL_SECONDS = 300
_lock = threading.Lock()
_cache: tuple[float, list[dict[str, Any]]] | None = None

SOURCE_LABELS = {"all": "All sources", "gdelt": "GDELT news", "satp": "SATP", "trusted": "Trusted sources"}


def _iso(value: Any) -> str | None:
    if isinstance(value, (datetime, date)):
        return value.isoformat()[:10]
    return str(value)[:10] if value else None


def _gdelt_stats() -> dict[str, Any]:
    from . import summarizer_service as svc

    config = svc._config()
    auth = (config.user, config.password or "") if config.user else None
    base = f"{config.url.rstrip('/')}/{config.index}"
    body = {"size": 0, "track_total_hits": True,
            "query": {"term": {"source_table": "scraped_articles"}},
            "aggs": {"latest": {"max": {"field": "ingested_at"}}}}
    response = svc._session.post(f"{base}/_search", json=body, auth=auth, timeout=30, verify=config.verify_tls)
    response.raise_for_status()
    data = response.json()
    latest = (data.get("aggregations", {}).get("latest") or {}).get("value_as_string")
    return {"count": int(data["hits"]["total"]["value"]), "latest_date": _iso(latest), "detail": "articles found through GDELT"}


def _pg(sql: str) -> list[Any]:
    from . import summarizer_service as svc

    conn = svc._news_pg_connect()
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            return list(cur.fetchone())
    finally:
        conn.close()


def _trusted_stats() -> dict[str, Any]:
    n, hosts, latest = _pg(
        "SELECT count(*), count(DISTINCT regexp_replace(split_part(regexp_replace(lower(sourceurl), '^https?://', ''), '/', 1), "
        "'^www\\.', '')), max(published_date) FILTER (WHERE published_date >= '2016-01-01' AND published_date <= now() + interval '1 day') "
        "FROM raw.scraped_articles_trusted")
    return {"count": int(n), "latest_date": _iso(latest), "detail": f"{int(hosts)} trusted sites"}


def _satp_stats() -> dict[str, Any]:
    total, latest = 0, None
    for table, col in (("satp_incidents", "incident_date"), ("satp_terrorism_updates", "update_date"),
                       ("satp_second_sight_articles", "article_date")):
        n, mx = _pg(f"SELECT count({col}), max({col}) FROM raw.{table}")
        total += int(n)
        if mx and (latest is None or mx > latest):
            latest = mx
    return {"count": total, "latest_date": _iso(latest), "detail": "dated records (incidents, updates, articles)"}


def compute() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for sid, fn in (("gdelt", _gdelt_stats), ("satp", _satp_stats), ("trusted", _trusted_stats)):
        try:
            rows.append({"id": sid, "label": SOURCE_LABELS[sid], "available": True, **fn()})
        except Exception:  # noqa: BLE001 -- one failing source must not hide the others
            logger.exception("source stats for %s failed", sid)
            rows.append({"id": sid, "label": SOURCE_LABELS[sid], "available": False, "count": None,
                         "latest_date": None, "detail": "unavailable"})
    known = [r["count"] for r in rows if r["count"] is not None]
    dates = [r["latest_date"] for r in rows if r["latest_date"]]
    return [{"id": "all", "label": SOURCE_LABELS["all"], "available": True, "count": sum(known) if known else None,
             "latest_date": max(dates) if dates else None, "detail": "GDELT + SATP + trusted sources"}] + rows


def get_source_stats() -> list[dict[str, Any]]:
    global _cache
    with _lock:
        if _cache is not None and time.time() - _cache[0] < _TTL_SECONDS:
            return _cache[1]
    rows = compute()
    with _lock:
        _cache = (time.time(), rows)
    return rows
