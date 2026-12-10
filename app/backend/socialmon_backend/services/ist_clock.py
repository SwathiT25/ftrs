"""IST helpers for the statistics windows.

The statistics services build a cutoff ("last 24h / 7d / ...") with
``datetime.now()``, i.e. the server's clock (UTC in Docker). That is right for
columns that hold real UTC, but several scrapers store IST wall-clock instead
(see collection_trend.py and notification_service.TIMESTAMP_MODES), and
comparing those against a UTC cutoff shifts the window by 5 h 30 min.

* ``now_ist()``       - current moment as naive IST wall-clock; use it as the
                        base of the cutoff for tables whose timestamps are IST.
* ``to_ist_naive(x)`` - re-express a naive server-local cutoff as naive IST
                        wall-clock, for the IST-clocked run tables of
                        platforms whose post columns are real UTC.

India has no DST, so a fixed offset is exact.
"""

from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30), "IST")


def now_ist() -> datetime:
    return datetime.now(IST).replace(tzinfo=None)


def to_ist_naive(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.astimezone(IST).replace(tzinfo=None)
