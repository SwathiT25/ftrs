"""Deterministic temporal helpers shared by the resolver and the unified agent.

The LLM interprets open-ended time phrases ("monsoon 2025", "last quarter",
"May 26 and June 26") into ISO dates using the grounding block built here; this
module then validates those dates and snaps them to real acquisitions. Nothing
in here guesses: every returned date is either a strict ISO parse of its input
or an element of the location's own acquisition list.
"""
from __future__ import annotations

import calendar
import os
import re
from datetime import date, datetime, timedelta
from typing import Iterable, List, Optional, Sequence, Tuple

# Bound on how far an endpoint may be moved to escape a cloud gap. Wide enough to
# bridge a monsoon blackout (typically 4-8 weeks), narrow enough that the
# comparison still answers the question that was asked.
MAX_EXPAND_DAYS = int(os.environ.get("ASSISTANT_MAX_EXPAND_DAYS", "60"))


class TemporalError(ValueError):
    """An LLM-supplied date that is not a strict ISO calendar date."""


def today() -> date:
    """Server-local calendar date; overridable for tests/evals via ASSISTANT_TODAY."""
    override = os.environ.get("ASSISTANT_TODAY")
    if override:
        return datetime.strptime(override, "%Y-%m-%d").date()
    return date.today()


def parse_iso(value: object, field: str = "date") -> date:
    """Strict YYYY-MM-DD parse. Anything else is rejected rather than guessed."""
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError as exc:
        raise TemporalError(f"{field} must be an ISO date (YYYY-MM-DD), got {text!r}") from exc


def fmt(d: date) -> str:
    """House display convention: dd-mm-yyyy."""
    return f"{d.day:02d}-{d.month:02d}-{d.year:04d}"


def grounding_block(catalog_min: Optional[date], catalog_max: Optional[date]) -> str:
    """The two anchors that make LLM date interpretation reliable."""
    now = today()
    lines = [f"Today: {now.isoformat()} ({now.strftime('%A')})."]
    if catalog_min and catalog_max:
        lines.append(
            f"Imagery catalog spans {catalog_min.isoformat()} to {catalog_max.isoformat()}; "
            "no data exists outside that range."
        )
    return "\n".join(lines)


def nearest(target: date, available: Iterable[date]) -> List[date]:
    """Available dates ordered by distance from target (ties: later first)."""
    return sorted(available, key=lambda d: (abs((d - target).days), -d.toordinal()))


def snap_closest(target: date, available: Sequence[date], max_days: int) -> Optional[date]:
    ranked = nearest(target, available)
    if ranked and abs((ranked[0] - target).days) <= max_days:
        return ranked[0]
    return None


def expand_to_distinct_pair(
    pre: date,
    post: date,
    requested_from: date,
    requested_to: date,
    available: Sequence[date],
    max_expand_days: int = MAX_EXPAND_DAYS,
) -> Tuple[date, date, Optional[str]]:
    """Recover from both endpoints snapping onto the same acquisition.

    Considers stepping the start backward and stepping the end forward (both
    bounded by `max_expand_days` beyond the requested window) and keeps the
    candidate pair with the smallest total displacement from what was asked.
    Returns (pre, post, note); `note` is a user-facing disclosure when the pair
    was changed, or None when no change was needed or possible.
    """
    if pre != post:
        return pre, post, None
    before = [d for d in available if d < pre and (requested_from - d).days <= max_expand_days]
    after = [d for d in available if d > post and (d - requested_to).days <= max_expand_days]
    candidates = []
    if before:
        candidates.append((max(before), post))
    if after:
        candidates.append((pre, min(after)))
    if not candidates:
        return pre, post, None
    best = min(
        candidates,
        key=lambda pair: abs((pair[0] - requested_from).days) + abs((pair[1] - requested_to).days),
    )
    note = (
        f"No two distinct clear acquisitions exist between {fmt(requested_from)} and "
        f"{fmt(requested_to)} (likely cloud cover), so the nearest clear passes were "
        f"compared instead: {fmt(best[0])} → {fmt(best[1])}."
    )
    return best[0], best[1], note


def pick_pair_in_window(
    start: date,
    end: date,
    available: Sequence[date],
    max_expand_days: int = MAX_EXPAND_DAYS,
) -> Tuple[Optional[date], Optional[date], List[str]]:
    """Choose the (pre, post) acquisitions for a requested window.

    Inside-out: the first and last clear acquisitions INSIDE [start, end] are
    used, so the comparison spans as much of the requested window as the data
    allows without leaving it. Only when the window holds fewer than two
    acquisitions does it step outside, to the nearest acquisition before the
    start and/or after the end (each bounded by `max_expand_days`), preferring
    the smallest total displacement. Returns (pre, post, notes): pre/post are
    None when no valid pair exists; `notes` are short markdown bullets that
    explain why each date was chosen (empty when the pair is exactly what was
    asked for).
    """
    if start > end:
        start, end = end, start
    inside = sorted(d for d in available if start <= d <= end)
    before = sorted(d for d in available if d < start and (start - d).days <= max_expand_days)
    after = sorted(d for d in available if d > end and (d - end).days <= max_expand_days)
    prev_any = max((d for d in available if d < start), default=None)
    next_any = min((d for d in available if d > end), default=None)

    if len(inside) >= 2:
        pre, post = inside[0], inside[-1]
        if (pre, post) == (start, end):
            return pre, post, []
        notes = [f"**Window:** {fmt(start)} \u2192 {fmt(end)}, with {len(inside)} clear images inside it."]
        t1 = f"**Before (T1) \u2014 {fmt(pre)}:** the first clear image in the window."
        if pre != start:
            gap = f" There is no clear image from {fmt(start)} to {fmt(pre - timedelta(days=1))} (likely cloud cover)"
            t1 += gap + (f"; the previous one, {fmt(prev_any)}, is before the window, so it wasn't used."
                         if prev_any else ".")
        notes.append(t1)
        t2 = f"**After (T2) \u2014 {fmt(post)}:** the last clear image in the window."
        if post != end:
            t2 += (f" You asked up to {fmt(end)}, but there is no clear image from "
                   f"{fmt(post + timedelta(days=1))} to {fmt(end)} (likely cloud cover).")
            if next_any:
                t2 += (f" The next one, {fmt(next_any)}, is after the window \u2014 ask "
                       f"\u201ccompare up to {fmt(next_any)}\u201d to include it.")
        notes.append(t2)
        return pre, post, notes

    candidates: List[Tuple[date, date]] = []
    if len(inside) == 1:
        only = inside[0]
        if before:
            candidates.append((before[-1], only))
        if after:
            candidates.append((only, after[0]))
    else:
        if before and after:
            candidates.append((before[-1], after[0]))
        if len(before) >= 2 and not after:
            candidates.append((before[-2], before[-1]))
        if len(after) >= 2 and not before:
            candidates.append((after[0], after[1]))
    if not candidates:
        return None, None, []
    pre, post = min(candidates, key=lambda p: abs((p[0] - start).days) + abs((p[1] - end).days))
    where = "only one clear image" if len(inside) == 1 else "no clear images"
    notes = [f"**Window:** {fmt(start)} \u2192 {fmt(end)} has {where} (likely cloud cover), so the nearest "
             "clear images were used."]
    notes.append(f"**Before (T1) \u2014 {fmt(pre)}:** "
                 + ("inside the window." if start <= pre <= end
                    else f"the nearest clear image before {fmt(start)} ({(start - pre).days} days earlier)."
                    if pre < start else f"the nearest clear image after {fmt(start)}."))
    notes.append(f"**After (T2) \u2014 {fmt(post)}:** "
                 + ("inside the window." if start <= post <= end
                    else f"the nearest clear image after {fmt(end)} ({(post - end).days} days later)."
                    if post > end else f"the nearest clear image before {fmt(end)}."))
    return pre, post, notes


def suggest_pairs(target_from: date, target_to: date, available: Sequence[date], k: int = 3) -> str:
    """Human-readable nearest acquisitions around each endpoint, for error replies."""
    def around(t: date) -> str:
        return ", ".join(fmt(d) for d in sorted(nearest(t, available)[:k]))
    return f"near {fmt(target_from)}: {around(target_from)}; near {fmt(target_to)}: {around(target_to)}"


_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
_MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})
_MONTHS["sept"] = 9
_MONTH_NUM_RE = re.compile(
    r"\b(" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.?\s+'?(\d{2})(?![\d/:-])(?!\s*(?:st|nd|rd|th)\b)",
    re.IGNORECASE,
)


def month_year_reading(query: str, catalog_min: Optional[date] = None) -> Optional[dict]:
    """Detect "May 26 ... June 26" meaning the MONTHS May 2026 and June 2026.

    Two or more month names each followed by the SAME two-digit number, where
    that number is a year the catalog covers (and not in the future), are read
    as month-year: a day-of-month would almost never repeat like that. An
    apostrophe ("May '26") also forces the year reading. Ordinals ("May 26th")
    and differing numbers ("May 5 to June 20") stay day readings. Returns
    {"start", "end", "phrases", "note"} or None.
    """
    matches = list(_MONTH_NUM_RE.finditer(query or ""))
    if not matches:
        return None
    nums = {m.group(2) for m in matches}
    apostrophe = any("'" in m.group(0) for m in matches)
    if not ((len(matches) >= 2 and len(nums) == 1) or (apostrophe and len(nums) == 1)):
        return None
    year = 2000 + int(nums.pop())
    now = today()
    if year > now.year or (catalog_min is not None and year < catalog_min.year):
        return None
    months = [_MONTHS[m.group(1).lower()] for m in matches]
    first, last = min(months), max(months)
    start = date(year, first, 1)
    end = date(year, last, calendar.monthrange(year, last)[1])
    if end > now:
        end = now
    phrases = [m.group(0).strip() for m in matches]
    label = " and ".join(f"\u201c{p}\u201d" for p in phrases)
    note = (
        f"**Dates read as:** {calendar.month_name[first]} {year} \u2192 {calendar.month_name[last]} {year} "
        f"(you wrote {label}), i.e. {fmt(start)} \u2192 {fmt(end)}."
    )
    # The competing reading: those numbers as days of the most recent year in
    # which both days exist and are not in the future.
    day = year - 2000
    day_reading = None
    for y in (now.year, now.year - 1):
        try:
            ds, de = date(y, first, day), date(y, last, day)
        except ValueError:
            break
        if de <= now and ds < de:
            day_reading = (ds, de)
            break
    return {"start": start, "end": end, "phrases": phrases, "note": note, "year": year,
            "first_month": calendar.month_name[first], "last_month": calendar.month_name[last],
            "day_start": day_reading[0] if day_reading else None,
            "day_end": day_reading[1] if day_reading else None}


# ----------------------------------------------------------------------------------------------- relative periods
_NUMBER_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve".split())}
_NUMBER_WORDS.update({"a": 1, "an": 1, "couple": 2, "few": 3, "fifteen": 15, "twenty": 20, "thirty": 30, "sixty": 60, "ninety": 90})
_NUM = r"(\d{1,4}|" + "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True)) + r")"
_UNIT = r"(day|week|fortnight|month|quarter|year|yr)s?"
_LAST_N_RE = re.compile(
    r"\b(?:(?:in|over|during|for|within)\s+)?(?:the\s+)?(last|past|previous|preceding|prior)\s+(?:(?:" + _NUM + r")\s+)?" + _UNIT + r"\b",
    re.IGNORECASE,
)
_ALT_LAST_N_RE = re.compile(r"\b(?:" + _NUM + r")\s+" + _UNIT + r"\s+(?:ago\s+)?(?:till|until|to)\s+(?:now|date|today)\b", re.IGNORECASE)
_THIS_RE = re.compile(r"\b(this|current)\s+(week|month|quarter|year)\b|\b(year[- ]to[- ]date|ytd|month[- ]to[- ]date|mtd)\b", re.IGNORECASE)
_SINCE_RE = re.compile(r"\bsince\s+(?:(" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.?\s+)?(20\d{2}|19\d{2})\b", re.IGNORECASE)


def add_months(d: date, n: int) -> date:
    """Calendar month arithmetic (31 Jan - 1 month = 31 Dec; 31 Mar - 1 month = 28/29 Feb), not 30-day blocks."""
    total = d.year * 12 + (d.month - 1) + n
    year, month = divmod(total, 12)
    return date(year, month + 1, min(d.day, calendar.monthrange(year, month + 1)[1]))


def window_start(end: date, n: int, unit: str) -> date:
    """The start of 'the last n <unit>' ending on ``end``. unit: days, weeks, months, years."""
    unit = unit.lower().rstrip("s")
    if unit == "day":
        return end - timedelta(days=n)
    if unit == "week":
        return end - timedelta(days=7 * n)
    if unit == "month":
        return add_months(end, -n)
    if unit in ("year", "yr"):
        return add_months(end, -12 * n)
    raise ValueError(f"unknown unit {unit!r}")


def _quarter_bounds(year: int, q: int) -> Tuple[date, date]:
    first = 3 * (q - 1) + 1
    return date(year, first, 1), date(year, first + 2, calendar.monthrange(year, first + 2)[1])


def relative_period_reading(query: str, now: Optional[date] = None) -> Optional[dict]:
    """Deterministically read a relative time phrase in the question.

    Handles "last/past/previous N days|weeks|months|quarters|years" (N as digits or words, or none:
    "last year", "past month"), "this month/quarter/year", "year to date", "month to date" and
    "since [Month] YYYY". Returns {"start", "end", "kind", "n", "unit", "phrase", "note"} or None.

    "last month/quarter/year/week" with no number means the previous COMPLETE calendar period; "last N <unit>"
    (N given) is the rolling window that ends today. Nothing here is a guess about what the user meant beyond
    those standard readings, and the note tells the user how it was read.
    """
    text = (query or "").strip()
    if not text:
        return None
    now = now or today()

    m = _LAST_N_RE.search(text)
    if m:
        keyword, raw_n, unit = m.group(1).lower(), m.group(2), m.group(3).lower().rstrip("s")
        unit = "year" if unit == "yr" else unit
        phrase = m.group(0).strip()
        if raw_n is None and keyword == "past" or (raw_n is None and unit in ("week", "day", "fortnight")):
            raw_n = "1"                                      # "past year/month", "last week/day": the rolling window ending today
        if raw_n is None:                                    # "last month", "previous year": the whole previous calendar period
            if unit == "year":
                start, end = date(now.year - 1, 1, 1), date(now.year - 1, 12, 31)
            elif unit == "month":
                first = add_months(now.replace(day=1), -1)
                start, end = first, now.replace(day=1) - timedelta(days=1)
            elif unit == "quarter":
                q = (now.month - 1) // 3 + 1
                y, q = (now.year, q - 1) if q > 1 else (now.year - 1, 4)
                start, end = _quarter_bounds(y, q)
            elif unit == "week":
                monday = now - timedelta(days=now.weekday())
                start, end = monday - timedelta(days=7), monday - timedelta(days=1)
            else:                                            # "last day": yesterday
                start = end = now - timedelta(days=1)
            note = f"**Period read as:** “{phrase}” = the previous complete {unit}, {fmt(start)} → {fmt(end)}."
            return {"start": start, "end": end, "kind": "previous_period", "n": 1, "unit": unit, "phrase": phrase, "note": note}
        n = int(raw_n) if raw_n.isdigit() else _NUMBER_WORDS[raw_n.lower()]
        if n <= 0 or n > 5000:
            return None
        if unit == "fortnight":
            n, unit = n * 2, "week"
        if unit == "quarter":
            n, unit = n * 3, "month"
        start = window_start(now, n, unit)
        note = f"**Period read as:** “{phrase}” = the last {n} {unit}{'s' if n != 1 else ''} up to today, {fmt(start)} → {fmt(now)}."
        return {"start": start, "end": now, "kind": "rolling", "n": n, "unit": unit, "phrase": phrase, "note": note}

    m = _ALT_LAST_N_RE.search(text)
    if m:
        raw_n, unit = m.group(1), m.group(2).lower().rstrip("s")
        n = int(raw_n) if raw_n.isdigit() else _NUMBER_WORDS[raw_n.lower()]
        unit = "year" if unit == "yr" else unit
        if unit == "quarter":
            n, unit = n * 3, "month"
        if unit == "fortnight":
            n, unit = n * 2, "week"
        if 0 < n <= 5000:
            start = window_start(now, n, unit)
            phrase = m.group(0).strip()
            return {"start": start, "end": now, "kind": "rolling", "n": n, "unit": unit, "phrase": phrase,
                    "note": f"**Period read as:** “{phrase}” = {fmt(start)} → {fmt(now)}."}

    m = _THIS_RE.search(text)
    if m:
        word = (m.group(2) or m.group(3) or "").lower().replace(" ", "-")
        phrase = m.group(0).strip()
        if word in ("year", "year-to-date", "ytd"):
            start = date(now.year, 1, 1)
        elif word in ("month", "month-to-date", "mtd"):
            start = now.replace(day=1)
        elif word == "quarter":
            start = _quarter_bounds(now.year, (now.month - 1) // 3 + 1)[0]
        else:                                                # week
            start = now - timedelta(days=now.weekday())
        if start < now:
            return {"start": start, "end": now, "kind": "to_date", "n": None, "unit": word, "phrase": phrase,
                    "note": f"**Period read as:** “{phrase}” = {fmt(start)} → {fmt(now)} (today)."}

    m = _SINCE_RE.search(text)
    if m:
        year = int(m.group(2))
        month = _MONTHS[m.group(1).lower()] if m.group(1) else 1
        if date(year, month, 1) < now:
            start = date(year, month, 1)
            phrase = m.group(0).strip()
            return {"start": start, "end": now, "kind": "since", "n": None, "unit": "since", "phrase": phrase,
                    "note": f"**Period read as:** “{phrase}” = {fmt(start)} → {fmt(now)} (today)."}
    return None
