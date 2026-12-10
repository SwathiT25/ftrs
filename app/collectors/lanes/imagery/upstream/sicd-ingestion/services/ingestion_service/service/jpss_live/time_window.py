"""Local-solar-time window helpers used by the downloader and tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone


def clock_minutes(value: str) -> int:
    hour, minute = (int(part) for part in value.split(":", 1))
    if not (0 <= hour < 24 and 0 <= minute < 60):
        raise ValueError(value)
    return hour * 60 + minute


def night_id(when_utc: datetime, start: str, end: str, *, longitude: float = 0.0, utc_offset_hours: float | None = None) -> str | None:
    if when_utc.tzinfo is None:
        when_utc = when_utc.replace(tzinfo=timezone.utc)
    if utc_offset_hours is None:
        local_minutes_float = (when_utc.hour * 60 + when_utc.minute + when_utc.second / 60 + longitude * 4) % 1440
        local_date = (when_utc + timedelta(minutes=longitude * 4)).date()
    else:
        local = when_utc + timedelta(hours=utc_offset_hours)
        local_minutes_float = local.hour * 60 + local.minute + local.second / 60
        local_date = local.date()
    local_minutes = int(local_minutes_float)
    start_minutes = clock_minutes(start)
    end_minutes = clock_minutes(end)
    inside = start_minutes <= local_minutes or local_minutes < end_minutes if start_minutes > end_minutes else start_minutes <= local_minutes < end_minutes
    if not inside:
        return None
    if start_minutes > end_minutes and local_minutes < end_minutes:
        local_date -= timedelta(days=1)
    return local_date.isoformat()
