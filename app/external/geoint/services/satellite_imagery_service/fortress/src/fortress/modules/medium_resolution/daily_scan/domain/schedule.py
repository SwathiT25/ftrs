"""When an automatic scan is due: every day (1d), once a week on chosen weekday(s) (1 week; Monday = 0 ... Sunday = 6), or once a month on a day of the month (1 month)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Iterable

FREQUENCIES = ("daily", "weekly", "monthly")
LAST_DAY = -1                      # "the last day of the month" (28, 29, 30 or 31)
ALL_DAYS = (0, 1, 2, 3, 4, 5, 6)
DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def parse_weekdays(value: Any) -> list[int]:
    """Days from a list or a text like ``"0,2,4"``; anything invalid is dropped. Sorted, no repeats."""
    if value is None:
        return []
    items: Iterable[Any] = value.split(",") if isinstance(value, str) else value
    days: set[int] = set()
    for item in items:
        try:
            day = int(str(item).strip())
        except ValueError:
            continue
        if 0 <= day <= 6:
            days.add(day)
    return sorted(days)


def weekdays_text(days: Iterable[int]) -> str:
    return ",".join(str(d) for d in sorted(set(days)))


def parse_monthday(value: Any) -> int:
    """1-31, or -1 for the last day of the month. Invalid settings fall back to the 1st."""
    try:
        day = int(value)
    except (TypeError, ValueError):
        return 1
    return day if day == LAST_DAY or 1 <= day <= 31 else 1


def validate(frequency: str, weekdays: Any) -> tuple[str, list[int]]:
    """The frequency and the weekdays to store. Daily and monthly keep every day; weekly needs at least one day."""
    if frequency not in FREQUENCIES:
        raise ValueError("The scan can run every day, every week or every month")
    days = parse_weekdays(weekdays)
    if frequency != "weekly":
        return frequency, list(ALL_DAYS)
    if not days:
        raise ValueError("Choose the day of the week")
    return frequency, days


def validate_monthday(frequency: str, monthday: Any) -> int:
    if frequency == "monthly" and monthday is not None:
        try:
            day = int(monthday)
        except (TypeError, ValueError):
            raise ValueError("Choose the day of the month") from None
        if day != LAST_DAY and not 1 <= day <= 31:
            raise ValueError("Choose a day from 1 to 31, or the last day of the month")
    return parse_monthday(monthday)


def _month_last(day: date) -> int:
    nxt = date(day.year + (day.month == 12), day.month % 12 + 1, 1)
    return (nxt - timedelta(days=1)).day


def due_on(frequency: str | None, weekdays: Any, day: date, monthday: Any = 1) -> bool:
    """Is a scan due on this local date? An unknown or empty setting means daily, so nothing is ever silently switched off."""
    if frequency == "monthly":
        want = parse_monthday(monthday)
        last = _month_last(day)
        return day.day == (last if want == LAST_DAY else min(want, last))
    if frequency != "weekly":
        return True
    days = parse_weekdays(weekdays)
    return True if not days else day.weekday() in days


def next_due(frequency: str | None, weekdays: Any, today: date, include_today: bool = True, monthday: Any = 1) -> date:
    start = 0 if include_today else 1
    for offset in range(start, start + 40):
        d = today + timedelta(days=offset)
        if due_on(frequency, weekdays, d, monthday):
            return d
    return today


def describe(frequency: str | None, weekdays: Any, monthday: Any = 1) -> str:
    if frequency == "monthly":
        want = parse_monthday(monthday)
        if want == LAST_DAY:
            return "every month, on the last day"
        return f"every month, on day {want}" + (" (or the last day in shorter months)" if want > 28 else "")
    if frequency != "weekly":
        return "every day"
    days = parse_weekdays(weekdays)
    if not days or len(days) == 7:
        return "every day"
    return "every week, on " + ", ".join(DAY_NAMES[d] for d in days)
