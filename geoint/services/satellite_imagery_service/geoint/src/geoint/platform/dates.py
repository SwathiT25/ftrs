"""Dates are shown to people as dd-mm-yyyy (and dd-mm-yyyy hh:mm:ss with a time). Stored and exchanged values stay ISO; use these only for text a person reads
(e-mails, messages)."""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")
_ISO_TEXT = re.compile(r"(?<![\w-])(\d{4})-(\d{2})-(\d{2})(?![\w-])")
_ISO_DATETIME_TEXT = re.compile(r"(?<![\w-])(\d{4})-(\d{2})-(\d{2})[T ](\d{2}:\d{2}(?::\d{2})?)(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?(?![\w-])")
_NUMERIC_TEXT = re.compile(r"(?<![\w-])0?(\d{1,2})[-/.]0?(\d{1,2})[-/.](\d{4})(?![\w-])")
_MONTHS = "Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec"
_MONTH_FIRST_TEXT = re.compile(rf"(?<!\w)(?P<month>{_MONTHS})[a-z]*\.?\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?,?\s+(?P<year>\d{{4}})(?!\w)", re.IGNORECASE)
_DAY_FIRST_TEXT = re.compile(rf"(?<!\w)(?P<day>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<month>{_MONTHS})[a-z]*\.?\s*,?\s+(?P<year>\d{{4}})(?!\w)", re.IGNORECASE)
_MONTH_NUMBERS = {name.lower(): index for index, name in enumerate(("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1)}


def _dmy(day: int, month: int, year: int) -> str:
    return f"{day:02d}-{month:02d}-{year:04d}"


def _month_number(value: str) -> int:
    return _MONTH_NUMBERS[value[:3].lower()]


def dmy(value: Any, fallback: str = "") -> str:
    """``2026-09-25`` / a date / a datetime -> ``25-09-2026``; anything else comes back as ``fallback``."""
    if isinstance(value, (date, datetime)):
        return _dmy(value.day, value.month, value.year)
    if isinstance(value, str):
        m = _ISO.match(value.strip())
        if m:
            return _dmy(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    return fallback


def dmy_time(value: Any, fallback: str = "") -> str:
    """A datetime (or ISO date-time text) -> ``25-09-2026 14:05:09``."""
    if isinstance(value, datetime):
        return f"{_dmy(value.day, value.month, value.year)} {value:%H:%M:%S}"
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            return f"{_dmy(parsed.day, parsed.month, parsed.year)} {parsed:%H:%M:%S}"
        except ValueError:
            return dmy(value, fallback)
    return fallback


def dmy_in_text(text: str) -> str:
    """Rewrite dates in human text to ``dd-mm-yyyy``; leave file ids alone."""
    out = _ISO_DATETIME_TEXT.sub(lambda m: f"{int(m.group(3))}-{m.group(2)}-{m.group(1)} {m.group(4)}", text)
    out = _ISO_TEXT.sub(lambda m: _dmy(int(m.group(3)), int(m.group(2)), int(m.group(1))), out)
    out = _MONTH_FIRST_TEXT.sub(lambda m: _dmy(int(m.group("day")), _month_number(m.group("month")), int(m.group("year"))), out)
    out = _DAY_FIRST_TEXT.sub(lambda m: _dmy(int(m.group("day")), _month_number(m.group("month")), int(m.group("year"))), out)
    return _NUMERIC_TEXT.sub(lambda m: _dmy(int(m.group(1)), int(m.group(2)), int(m.group(3))), out)
