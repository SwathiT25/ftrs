"""Deterministic date resolution — the pipeline's anti-hallucination anchor.

Turns (location_name, time_intent, params) from the extractor into two real,
DB-confirmed acquisition dates. T1/T2 are always elements of the DB's own date
list for that location; they are never a freely computed calendar date. No LLM
is involved anywhere in this module.
"""
from __future__ import annotations

import logging
import re
from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

from dateutil import parser as dateutil_parser

from geoint.modules.assistant.infrastructure.live_config import DBConfig
from geoint.modules.assistant.infrastructure.live_db import get_available_dates, resolve_location, resolve_location_by_coords
from geoint.modules.assistant.domain.temporal import MAX_EXPAND_DAYS, expand_to_distinct_pair, fmt, pick_pair_in_window, suggest_pairs, window_start

MAX_SNAP_NOTE_DAYS = 14        # say so when the 'start' image is more than two weeks away from the date asked for

logger = logging.getLogger(__name__)

VALID_TIME_INTENTS = {"recent", "relative_window", "explicit_range"}


class DateResolutionError(ValueError):
    """Raised when there isn't enough DB data to resolve a (pre, post) date pair."""


@dataclass
class ResolvedQuery:
    location_id: Any
    location_name: str  # canonical name as stored in the DB
    pre_date: date
    post_date: date
    center_lat: Optional[float] = None
    center_lon: Optional[float] = None
    radius_m: Optional[float] = None
    # User-facing disclosures for every adjustment made while resolving (year
    # inferred, endpoint moved to a clear pass, window expanded). Callers must
    # surface these; an unexplained date change reads as a wrong answer.
    notes: List[str] = field(default_factory=list)


_SENTINEL_YEAR = 4001


def _snap_to_nearest_available_on_or_before(target: date, available_desc: List[date]) -> Optional[date]:
    """`available_desc` must be sorted most-recent-first.

    Returns the latest available date that is <= target, i.e. always steps
    backward in time to real data rather than forward past "today" or past
    the requested window — the conservative, defensible snapping direction.
    """
    for candidate in available_desc:
        if candidate <= target:
            return candidate
    return None


def _has_explicit_day(value: str) -> bool:
    """Return whether an extracted date includes a day, not only a month."""
    text = str(value or "").strip()
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        return True
    if re.fullmatch(r"\d{4}[-/]\d{1,2}", text):
        return False
    return bool(re.search(r"\b\d{1,2}\b", text))


def _first_available_on_or_after(target: date, available_desc: List[date]) -> Optional[date]:
    """Return the earliest available date on/after ``target``."""
    for candidate in reversed(available_desc):
        if candidate >= target:
            return candidate
    return None


def _snap_to_closest_available(target: date, available: List[date], max_days: int = 30) -> Optional[date]:
    """Find the available mosaic date closest in absolute days to target, within max_days.

    Satellite acquisitions do not occur on every calendar day (typically every 3-10 days,
    or longer during persistent cloud cover). Snapping to the closest real acquisition
    within a reasonable tolerance window (default 30 days) allows queries with explicit dates
    to match the nearest satellite pass rather than failing.
    """
    if not available:
        return None
    closest = min(available, key=lambda d: abs((d - target).days))
    if abs((closest - target).days) <= max_days:
        return closest
    return None


def _parse_yearless_month_day(value: Any) -> Optional[tuple[int, int]]:
    """Parse ``May 26``/``June 26`` without inventing a calendar year."""
    text = str(value or "").strip()
    if not text or re.search(r"\b(?:19|20)\d{2}\b", text):
        return None
    if not re.search(
        r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|"
        r"jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|"
        r"nov(?:ember)?|dec(?:ember)?)\b|\b\d{1,2}[/-]\d{1,2}\b",
        text,
        re.IGNORECASE,
    ):
        return None
    try:
        parsed = dateutil_parser.parse(text, default=datetime(4001, 1, 1), fuzzy=False)
    except (ValueError, OverflowError):
        return None
    return parsed.month, parsed.day


def _resolve_yearless_month_day_range(
    available: List[date], date_from: Any, date_to: Any,
) -> tuple[date, date]:
    """Resolve a yearless month/day pair to the newest real imagery pair."""
    first = _parse_yearless_month_day(date_from)
    second = _parse_yearless_month_day(date_to)
    if first is None or second is None:
        raise DateResolutionError(
            f"Could not resolve yearless dates {date_from!r} and {date_to!r}; "
            "please include a year or use a relative period."
        )

    def closest_in_year(year: int, month: int, day: int) -> Optional[date]:
        candidates = [item for item in available if item.year == year and item.month == month]
        if not candidates:
            return None
        return min(candidates, key=lambda item: (abs(item.day - day), -item.toordinal()))

    for year in sorted({item.year for item in available}, reverse=True):
        before = closest_in_year(year, first[0], first[1])
        after = closest_in_year(year, second[0], second[1])
        if before is not None and after is not None and before != after:
            return before, after

    first_candidates = [item for item in available if item.month == first[0]]
    second_candidates = [item for item in available if item.month == second[0]]
    pairs = [(before, after) for before in first_candidates for after in second_candidates if before < after]
    if pairs:
        return min(
            pairs,
            key=lambda pair: (
                abs(pair[0].day - first[1]) + abs(pair[1].day - second[1]),
                -pair[1].toordinal(),
            ),
        )
    raise DateResolutionError(
        f"No imagery is available for the requested month/day pair {date_from!r} and {date_to!r}. "
        "Please include a year or use a relative period."
    )


def _parse_date(value: str, today: Optional[date] = None, notes: Optional[List[str]] = None,
                period_start: bool = False) -> date:
    """Parse a date string copied verbatim from the user's query (per extractor.py's
    contract). The extractor is instructed to output YYYY-MM-DD, but users often
    phrase explicit-range queries with a bare month/year (e.g. "2025 December",
    "December 2025", "2026-01") instead — this is deterministic parsing, not the
    model computing a date, so it's handled here rather than by relaxing what the
    LLM is allowed to invent.

    A day-of-month present in `value` is used as-is. When no day is given, the
    value covers the whole month: its first day is returned for a range start
    (`period_start=True`) and its last day otherwise, so "May to June" spans
    1 May - 30 June.
    """
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        pass

    # The UI and response formatter use dd-mm-yyyy for human-facing dates.
    # Parse that form explicitly before dateutil's locale-dependent fallback;
    # otherwise values such as 03-10-2020 are incorrectly read as March 10.
    for human_format in ("%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(value, human_format).date()
        except ValueError:
            pass

    try:
        # Two parses with deliberately different placeholder days: if they agree,
        # `value` specified an explicit day; if not, only year/month was given.
        anchor1 = dateutil_parser.parse(value, default=datetime(_SENTINEL_YEAR, 1, 1))
        anchor2 = dateutil_parser.parse(value, default=datetime(_SENTINEL_YEAR, 2, 2))
    except (ValueError, OverflowError) as exc:
        raise DateResolutionError(f"Could not parse date {value!r}: {exc}") from exc

    year = anchor1.year
    if year == _SENTINEL_YEAR:
        # No year in the text. The sentinel must never leave this function (it
        # used to surface as "4001-05-26" and a nonsense nearest-date error), so
        # anchor to the most recent occurrence of that month on/before today.
        ref = today or date.today()
        year = ref.year if (anchor1.month, anchor1.day) <= (ref.month, ref.day) else ref.year - 1
        if notes is not None:
            notes.append(f"No year was given for {value!r}; interpreted as {year}.")

    if (anchor1.year, anchor1.month, anchor1.day) == (anchor2.year, anchor2.month, anchor2.day):
        return date(year, anchor1.month, anchor1.day)
    if period_start:
        return date(year, anchor1.month, 1)
    last_day = monthrange(year, anchor1.month)[1]
    return date(year, anchor1.month, last_day)


def resolve_dates(
    db_config: DBConfig,
    location_name: str,
    time_intent: str,
    params: Dict[str, Any],
    today: Optional[date] = None,
    latitude: Optional[float] = None,
    longitude: Optional[float] = None,
) -> ResolvedQuery:
    """Resolve a location + time intent into a real (pre_date, post_date) pair.

    The location can be given as a name (fuzzy/ILIKE matched) or, when `latitude`
    and `longitude` are both provided, as coordinates matched to the nearest known
    AOI center. Raises LocationNotFoundError (from db.py) if the location can't be
    matched, or DateResolutionError if the intent can't be satisfied from the
    available mosaic dates.
    """
    if time_intent not in VALID_TIME_INTENTS:
        raise DateResolutionError(f"Unsupported time_intent {time_intent!r}")

    logger.debug(
        "resolve_dates: location_name=%r latitude=%r longitude=%r time_intent=%r params=%r",
        location_name, latitude, longitude, time_intent, params,
    )

    if latitude is not None and longitude is not None:
        location = resolve_location_by_coords(db_config, latitude, longitude)
    else:
        location = resolve_location(db_config, location_name)
    location_id = location["location_id"]
    canonical_name = location["location_name"]

    available = get_available_dates(db_config, location_id)
    if not available:
        logger.warning("resolve_dates: no mosaics found for %r", canonical_name)
        raise DateResolutionError(f"No mosaics found for {canonical_name!r}")

    today = today or date.today()
    notes: List[str] = []
    parsed_from: Optional[date] = None
    parsed_to: Optional[date] = None
    logger.debug(
        "resolve_dates: today=%s, %d available date(s), most recent=%s, oldest=%s",
        today, len(available), available[0], available[-1],
    )

    if time_intent == "recent":
        if len(available) < 2:
            raise DateResolutionError(
                f"Only one mosaic date is available for {canonical_name!r}; "
                "at least two are needed to compute a change."
            )
        post_date, pre_date = available[0], available[1]

    elif time_intent == "relative_window":
        unit = params.get("unit")
        n = params.get("n")
        if unit not in ("months", "days", "weeks", "years") or not isinstance(n, int) or n <= 0:
            raise DateResolutionError(f"Invalid relative_window params: {params!r}")
        pre_target = window_start(today, n, unit)                 # calendar months/years (6 months back from 15 Oct is 15 Apr, not 180 days)
        pre_date = _snap_to_nearest_available_on_or_before(pre_target, available)
        post_date = _snap_to_nearest_available_on_or_before(today, available)
        oldest = available[-1]
        if pre_date is None and post_date is not None and oldest < post_date:
            # The history is shorter than the window asked for: use everything there is, and say so.
            notes.append(f"**Window:** you asked for the last {n} {unit} ({fmt(pre_target)} \u2192 {fmt(today)}), but {canonical_name} "
                         f"has imagery only from {fmt(oldest)}, so the comparison starts there.")
            pre_date = oldest
        elif pre_date is not None and post_date is not None and (pre_target - pre_date).days > MAX_SNAP_NOTE_DAYS:
            notes.append(f"**Window:** the nearest clear image to {fmt(pre_target)} is {fmt(pre_date)} ({(pre_target - pre_date).days} days earlier).")
        logger.debug(
            "resolve_dates(relative_window): unit=%s n=%s -> pre_target=%s snapped_pre=%s, "
            "post_target=%s snapped_post=%s",
            unit, n, pre_target, pre_date, today, post_date,
        )
        if pre_date is None or post_date is None:
            raise DateResolutionError(f"No mosaics on/before the requested window for {canonical_name!r}")

    else:  # explicit_range
        date_from, date_to = params.get("date_from"), params.get("date_to")
        if not date_from or not date_to:
            raise DateResolutionError(f"Invalid explicit_range params: {params!r}")
        yearless_pair = params.get("yearless_month_day")
        if yearless_pair:
            if not isinstance(yearless_pair, (list, tuple)) or len(yearless_pair) != 2:
                raise DateResolutionError(f"Invalid yearless month/day range: {yearless_pair!r}")
            pre_date, post_date = _resolve_yearless_month_day_range(
                available, yearless_pair[0], yearless_pair[1]
            )
            parsed_from, parsed_to = pre_date, post_date
            notes.append(
                f"No year was given for {yearless_pair[0]!r} and {yearless_pair[1]!r}; used the most "
                f"recent imagery matching both: {fmt(pre_date)} → {fmt(post_date)}."
            )
        else:
            parsed_from = _parse_date(date_from, today=today, notes=notes, period_start=True)
            parsed_to = _parse_date(date_to, today=today, notes=notes)
            if parsed_from > parsed_to:
                parsed_from, parsed_to = parsed_to, parsed_from
                notes.append("The dates were given in reverse order; compared them earliest to latest.")
            # Inside-out: first and last clear acquisitions inside the window;
            # step outside (bounded, disclosed) only if it holds fewer than two.
            pre_date, post_date, window_notes = pick_pair_in_window(parsed_from, parsed_to, available)
            notes.extend(window_notes)

        logger.debug(
            "resolve_dates(explicit_range): date_from=%s parsed_from=%s snapped_pre=%s, "
            "date_to=%s parsed_to=%s snapped_post=%s",
            date_from, parsed_from, pre_date, date_to, parsed_to, post_date,
        )
        if pre_date is None or post_date is None:
            date_span = f"{fmt(available[-1])} to {fmt(available[0])}"
            raise DateResolutionError(
                f"No clear imagery is available for {canonical_name!r} near the requested dates "
                f"({fmt(parsed_from)} → {fmt(parsed_to)}). Nearest acquisitions: "
                f"{suggest_pairs(parsed_from, parsed_to, available)}. "
                f"{canonical_name} has {len(available)} acquisition dates spanning {date_span}."
            )

    if pre_date > post_date:
        pre_date, post_date = post_date, pre_date
        notes.append("The dates were given in reverse order; compared them earliest to latest.")
    if pre_date == post_date and len(available) > 1:
        # Both endpoints snapped onto one acquisition (typically a cloud gap).
        # Search both directions, bounded, and disclose the substitution. The
        # previous recovery only ever stepped forward, and only looked backward
        # when no later acquisition existed at all.
        req_from = parsed_from if parsed_from is not None else pre_date
        req_to = parsed_to if parsed_to is not None else post_date
        if req_from > req_to:
            req_from, req_to = req_to, req_from
        pre_date, post_date, note = expand_to_distinct_pair(pre_date, post_date, req_from, req_to, available)
        if note:
            notes.append(note)
    if pre_date == post_date:
        logger.warning(
            "resolve_dates: pre_date == post_date == %s for %r; not enough distinct data",
            pre_date, canonical_name,
        )
        raise DateResolutionError(
            f"Only one clear acquisition ({fmt(pre_date)}) is available for {canonical_name!r} "
            f"within {MAX_EXPAND_DAYS} days of the requested window, so no change can be computed. "
            f"Nearest acquisitions: {suggest_pairs(pre_date, post_date, available)}."
        )

    logger.info(
        "resolve_dates(%r, %s) -> location=%r (id=%s) pre_date=%s post_date=%s",
        location_name, time_intent, canonical_name, location_id, pre_date, post_date,
    )

    return ResolvedQuery(
        location_id=location_id,
        location_name=canonical_name,
        pre_date=pre_date,
        post_date=post_date,
        center_lat=location.get("center_lat"),
        center_lon=location.get("center_lon"),
        radius_m=location.get("radius_m"),
        notes=notes,
    )
