"""Time helpers shared by the GDELT pipeline.

The pipeline's operational and article timestamps are represented in IST.
GDELT file names are a protocol exception: they are UTC-labelled by GDELT
and are converted explicitly at the boundary where those files are selected.
"""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
UTC = timezone.utc


def now_ist() -> datetime:
    """Return the current timezone-aware timestamp in India Standard Time."""

    return datetime.now(IST)


def iso_ist(value: datetime | None = None, *, timespec: str = "seconds") -> str:
    """Format a timestamp with an explicit +05:30 offset.

    A naive value is interpreted as IST only for legacy database columns that
    were created without timezone information. New values should always be
    timezone-aware before they reach this helper.
    """

    if value is None:
        value = now_ist()
    elif value.tzinfo is None:
        value = value.replace(tzinfo=IST)
    return value.astimezone(IST).isoformat(timespec=timespec)
