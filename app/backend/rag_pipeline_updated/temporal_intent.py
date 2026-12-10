"""Deterministic, application-owned temporal intent for the news RAG pipeline.

T66 established one authoritative :class:`~.time_context.TimeContext` per
request. T67 turns that instant into *intent*: what time span the analyst
actually asked about, resolved by this module alone -- no LLM call, no clock
read, no model-supplied date.

Why the model cannot own this
-----------------------------
The planner's closed JSON contract already carries ``time_scope`` and a
per-subquery ``date_range``. Both are free text written by the model and are
routinely wrong, stale (a model that believes it is 2024 will write "2024") or
simply invented. They stay in :class:`~.contracts.QueryPlan` untouched -- the
strict contract is unchanged -- but nothing in this module ever reads them.
Intent is parsed from the analyst's own words against the request context, so
the same query at the same instant always yields the same window.

Modes
-----
======================  ====================================================
``default_recent``      no temporal language at all; the inclusive
                        ``default_window_days`` window ending at ``as_of``
``latest``              "latest", "current", "breaking", "so far", "now"
``relative_window``     "last 7 days", "past 24 hours", "past three months",
                        "since June 2025", "this year", "today", "yesterday"
``explicit_range``      "in 2021", "2019-2021", "March 2022", "2021-03-04",
                        "between X and Y", "since 2020", "before 2015"
``historical``          "historically", "history of", "origins of"
``timeline``            "timeline", "chronology", "evolution of", "trace the"
``all_time``            "all time", "ever", "any time", "no date restriction"
``mixed``               subqueries disagree; the union span is carried
``ambiguous``           contradictory or invalid scope -- degrades to broad
======================  ====================================================

Precision and scope (T73)
-------------------------
Every intent carries a ``precision``. ``"date"`` means the bounds are whole
UTC calendar days (``start_date``/``end_date`` inclusive). ``"timestamp"``
means the analyst asked for a rolling duration finer than a day -- "past 24
hours", "last 30 minutes", "48h" -- and the bounds are the exact tz-aware UTC
instants ``start_at``/``end_at`` derived from the immutable request
``TimeContext.now``. A timestamp scope is never widened to a whole day;
``start_date``/``end_date`` are kept in step for date-only callers but are
descriptive, not the bound.

Every intent also reports a ``scope``:

* ``strict`` -- the analyst bounded the span themselves ("today",
  "yesterday", "past 48 hours", "in 2021", "March 2022"). Retrieval treats
  this as a hard publication-time filter: no unbounded fallback lane, and a
  hit without a verified in-scope publication timestamp is excluded.
* ``policy`` -- bare recency language ("latest", "current") or no temporal
  language at all. The configured default-recent window applies with its
  disclosed older-evidence fallback.
* ``open`` -- historical, timeline, all-time, ambiguous, or any span that is
  unbounded on at least one side. Never forced into the recent window.

Calendar-day words ("today", "today's", "tonight", "this morning") are a
one-day *strict* scope, not ``latest``: "today's news" must not silently
become the 90-day policy window.

Degradation is always **broad, never narrow**. A contradiction ("last 7 days
in 2019"), an impossible date ("2021-02-30"), a wholly future range or "all
time" combined with a bounded window all resolve to ``ambiguous`` with
*unbounded* dates and a recorded reason, so a downstream lane can never silently
exclude evidence because the parse was uncertain.

This module only *resolves* intent. T68 consumes the window behind
``RAG_RECENCY_POLICY_ENABLED``, T69 turns it into disclosure, and T73 makes
``retrieval`` enforce strict scopes against verified ``published_at``. With
that flag off (its default) behaviour is byte-identical to the pre-T67
pipeline.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Iterable, Mapping, Sequence

from .time_context import TimeContext, require_time_context

UTC = timezone.utc

if TYPE_CHECKING:
    from .contracts import QueryPlan

#: Inclusive default recent window. The policy that *applies* it lands in T68
#: behind ``RAG_RECENCY_POLICY_ENABLED``; here it only sizes the resolved
#: window so the intent is complete and testable.
DEFAULT_WINDOW_DAYS = 90

MODE_DEFAULT_RECENT = "default_recent"
MODE_LATEST = "latest"
MODE_RELATIVE_WINDOW = "relative_window"
MODE_EXPLICIT_RANGE = "explicit_range"
MODE_HISTORICAL = "historical"
MODE_TIMELINE = "timeline"
MODE_ALL_TIME = "all_time"
MODE_MIXED = "mixed"
MODE_AMBIGUOUS = "ambiguous"

TEMPORAL_MODES = frozenset({
    MODE_DEFAULT_RECENT, MODE_LATEST, MODE_RELATIVE_WINDOW, MODE_EXPLICIT_RANGE,
    MODE_HISTORICAL, MODE_TIMELINE, MODE_ALL_TIME, MODE_MIXED, MODE_AMBIGUOUS,
})

#: Modes whose window came from something the analyst actually wrote. A
#: ``default_recent`` intent is the only one that is purely a policy default.
EXPLICIT_MODES = frozenset(TEMPORAL_MODES - {MODE_DEFAULT_RECENT})

#: Modes that must never be forced into the default recent window by T68.
BROAD_MODES = frozenset({
    MODE_EXPLICIT_RANGE, MODE_HISTORICAL, MODE_TIMELINE, MODE_ALL_TIME,
    MODE_MIXED, MODE_AMBIGUOUS,
})

#: Modes whose bounded window is a *policy* default rather than the analyst's
#: own words. Retrieval may pair these with an unbounded fallback lane.
POLICY_MODES = frozenset({MODE_DEFAULT_RECENT, MODE_LATEST})

PRECISION_DATE = "date"
PRECISION_TIMESTAMP = "timestamp"
TEMPORAL_PRECISIONS = frozenset({PRECISION_DATE, PRECISION_TIMESTAMP})

SCOPE_STRICT = "strict"
SCOPE_POLICY = "policy"
SCOPE_OPEN = "open"
TEMPORAL_SCOPES = frozenset({SCOPE_STRICT, SCOPE_POLICY, SCOPE_OPEN})


class TemporalIntentError(ValueError):
    """A caller passed something this module cannot parse intent from."""


# ===================================================================== #
# Surface forms. Every pattern is anchored on word boundaries and matched
# against the casefolded query; none of them are applied to model output.
# ===================================================================== #

_ALL_TIME = (
    r"\ball[\s-]?time\b", r"\bany\s+time\b", r"\bat\s+any\s+point\b",
    r"\bof\s+all\s+time\b", r"\bever\s+recorded\b", r"\bno\s+(?:date|time)\s+(?:limit|restriction|filter)\b",
    r"\bregardless\s+of\s+(?:date|time)\b", r"\bwithout\s+(?:any\s+)?(?:date|time)\s+(?:limit|restriction)\b",
    r"\bsince\s+the\s+beginning\b",
)
_TIMELINE = (
    r"\btime[\s-]?line\b", r"\bchronolog(?:y|ical|ically)\b", r"\bsequence\s+of\s+events\b",
    r"\bevolution\s+of\b", r"\bevolved\b", r"\bunfolded\b", r"\btrace\s+the\b",
    r"\byear[\s-]by[\s-]year\b", r"\bstep[\s-]by[\s-]step\s+account\b", r"\bover\s+the\s+years\b",
)
_HISTORICAL = (
    r"\bhistorical(?:ly)?\b", r"\bhistory\s+of\b", r"\borigins?\s+of\b", r"\broots\s+of\b",
    r"\bthroughout\s+history\b", r"\bin\s+the\s+past\b(?!\s+\d)", r"\bback\s+in\s+the\s+day\b",
    r"\bover\s+the\s+decades\b", r"\bpast\s+decades\b", r"\blong[\s-]standing\b",
)
#: Bare recency *policy* language. Calendar-day words ("today", "tonight",
#: "this morning") are deliberately not here: they are a one-day strict scope
#: handled by :data:`_CALENDAR_DAY` and resolve to ``relative_window``.
_LATEST = (
    r"\blatest\b", r"\bcurrent(?:ly)?\b", r"\bright\s+now\b", r"\bnow\b",
    r"\brecent(?:ly)?\b",
    r"\bbreaking\b", r"\bnewest\b", r"\bmost\s+recent\b", r"\bup[\s-]to[\s-]date\b",
    r"\bso\s+far\b", r"\bas\s+of\s+now\b", r"\bwhat'?s\s+happening\b", r"\bongoing\b",
)

_MONTHS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9, "october": 10,
    "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
}
_MONTH_ALT = "|".join(sorted(_MONTHS, key=len, reverse=True))

_NUMBER_WORDS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "couple": 2, "three": 3, "few": 3,
    "several": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
    "eighteen": 18, "nineteen": 19,
}
_TENS_WORDS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90,
}
_ONES_ALT = "|".join(sorted((w for w, n in _NUMBER_WORDS.items() if 1 <= n <= 9 and w not in {"a", "an", "couple", "few", "several"}), key=len, reverse=True))
_TENS_ALT = "|".join(sorted(_TENS_WORDS, key=len, reverse=True))
_SIMPLE_NUMBER_ALT = "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True))
#: "24", "twenty-four", "twenty four", "forty-eight", "seventy two", "three".
#: Compound forms come first so "twenty" is not consumed as a bare word and
#: the trailing "-four" left dangling in front of the unit.
_COUNT = rf"\d{{1,4}}|(?:{_TENS_ALT})(?:[\s-](?:{_ONES_ALT}))?|{_SIMPLE_NUMBER_ALT}"

#: Calendar-unit lengths in days. "month"/"year" are rolling durations here --
#: "last year" means the previous 365 days of news, while "in 2025" means the
#: calendar year. That split is deliberate and pinned by tests.
_UNIT_DAYS = {
    "day": 1, "week": 7, "fortnight": 14, "month": 30, "quarter": 90,
    "year": 365, "decade": 3650,
}
#: Sub-day units (T73). These produce ``timestamp`` precision: exact instants
#: relative to ``TimeContext.now``, never widened to a calendar day.
_UNIT_SECONDS = {"minute": 60, "hour": 3600}
#: Every accepted surface form of a unit, mapped to its canonical name. Only
#: unambiguous abbreviations are listed: "m" (minute or month) and "y" are
#: deliberately absent. Single-letter forms ("h", "d", "w") are accepted only
#: when glued to a digit ("24h", "7d"), see :data:`_RELATIVE_N_ATTACHED`.
_UNIT_ALIASES = {
    "minute": "minute", "minutes": "minute", "min": "minute", "mins": "minute",
    "hour": "hour", "hours": "hour", "hr": "hour", "hrs": "hour",
    "day": "day", "days": "day",
    "week": "week", "weeks": "week", "wk": "week", "wks": "week",
    "fortnight": "fortnight", "fortnights": "fortnight",
    "month": "month", "months": "month", "mo": "month", "mos": "month",
    "quarter": "quarter", "quarters": "quarter", "qtr": "quarter", "qtrs": "quarter",
    "year": "year", "years": "year", "yr": "year", "yrs": "year",
    "decade": "decade", "decades": "decade",
}
_UNIT_ALIAS_ALT = "|".join(sorted(_UNIT_ALIASES, key=len, reverse=True))
_ATTACHED_UNITS = {
    "h": "hour", "hr": "hour", "hrs": "hour", "min": "minute", "mins": "minute",
    "d": "day", "w": "week", "wk": "week", "wks": "week", "mo": "month",
    "mos": "month", "yr": "year", "yrs": "year",
}
_ATTACHED_UNIT_ALT = "|".join(sorted(_ATTACHED_UNITS, key=len, reverse=True))
#: Units a bare "last <unit>" / "past <unit>" may name. "minute" is excluded
#: on purpose: "at the last minute" is an idiom, not a time scope.
_SINGLE_UNITS = ("hour", "day", "week", "fortnight", "month", "quarter", "year", "decade")
_SINGLE_UNIT_ALT = "|".join(sorted(_SINGLE_UNITS, key=len, reverse=True))

_ISO_DATE = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
_ISO_LIKE = re.compile(r"\b\d{4}-\d{1,2}-\d{1,2}\b")
_YEAR = re.compile(r"\b((?:19|20)\d{2})\b")
_YEAR_RANGE = re.compile(r"\b((?:19|20)\d{2})\s*(?:-|–|—|\bto\b|\bthrough\b|\band\b)\s*((?:19|20)\d{2})\b")
_BETWEEN_YEARS = re.compile(
    r"\bbetween\s+((?:19|20)\d{2})\s+and\s+((?:19|20)\d{2})\b"
)
_MONTH_YEAR = re.compile(rf"\b({_MONTH_ALT})\s+((?:19|20)\d{{2}})\b")
_DAY_MONTH_YEAR = re.compile(rf"\b(\d{{1,2}})\s+({_MONTH_ALT})\s+((?:19|20)\d{{2}})\b")
_MONTH_DAY_YEAR = re.compile(rf"\b({_MONTH_ALT})\s+(\d{{1,2}}),?\s+((?:19|20)\d{{2}})\b")
_SINCE_YEAR = re.compile(r"\b(?:since|from|starting\s+in)\s+((?:19|20)\d{2})\b")
_AFTER_YEAR = re.compile(r"\b(?:after|later\s+than)\s+((?:19|20)\d{2})\b")
#: "since March 2025" is open-ended to now; the bare "since March" form (no
#: year) is relative and handled in :func:`_relative_window` instead.
_SINCE_MONTH_OF_YEAR = re.compile(
    rf"\b(?:since|from|starting\s+in|after)\s+({_MONTH_ALT})\s+((?:19|20)\d{{2}})\b"
)
_UNTIL_YEAR = re.compile(r"\b(?:before|prior\s+to|until|up\s+to|earlier\s+than)\s+((?:19|20)\d{2})\b")
_RELATIVE_PREFIX = r"(?:last|past|previous|preceding|trailing|recent)"
#: "past 24 hours", "last twenty-four hrs", "previous 3 days", "last 48-hour".
_RELATIVE_N_UNITS = re.compile(
    rf"\b{_RELATIVE_PREFIX}\s+({_COUNT})[\s-]({_UNIT_ALIAS_ALT})\b"
)
#: Digit-glued abbreviations: "past 24h", "last 48hrs", "past 7d", "last 2wks".
_RELATIVE_N_ATTACHED = re.compile(
    rf"\b{_RELATIVE_PREFIX}\s+(\d{{1,4}})({_ATTACHED_UNIT_ALT})\b"
)
_RELATIVE_SINGLE = re.compile(rf"\b(?:last|past|previous)\s+({_SINGLE_UNIT_ALT})\b")
_SINCE_MONTH = re.compile(rf"\bsince\s+({_MONTH_ALT})\b(?!\s+(?:19|20)\d{{2}})")
_THIS_PERIOD = re.compile(r"\bthis\s+(week|month|quarter|year)\b")
_YEAR_TO_DATE = re.compile(r"\byear[\s-]to[\s-]date\b|\bytd\b")
_YESTERDAY = re.compile(r"\byesterday(?:'s|s)?\b")
_SINCE_YESTERDAY = re.compile(r"\bsince\s+yesterday\b")
#: One-day strict scope: the request's own UTC calendar date.
_CALENDAR_DAY = re.compile(
    r"\btoday(?:'s|s)?\b|\btonight\b|\bthis\s+(?:morning|afternoon|evening)\b"
)


def _casefold(text: Any) -> str:
    if not isinstance(text, str):
        raise TemporalIntentError(f"text must be a string, got {type(text).__name__}")
    return re.sub(r"\s+", " ", text).strip().casefold()


def _matched(patterns: Iterable[str], text: str) -> tuple[str, ...]:
    """Every distinct surface form in ``text`` matching any of ``patterns``."""
    found: list[str] = []
    for pattern in patterns:
        for match in re.finditer(pattern, text):
            surface = match.group(0).strip()
            if surface not in found:
                found.append(surface)
    return tuple(found)


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def _parse_count(count_token: str) -> int | None:
    """``"24"``, ``"three"``, ``"twenty-four"`` or ``"twenty four"`` -> int."""
    token = count_token.strip().casefold()
    if token.isdigit():
        count = int(token)
        return count if count > 0 else None
    if token in _NUMBER_WORDS:
        return _NUMBER_WORDS[token]
    parts = re.split(r"[\s-]+", token)
    if len(parts) == 1 and parts[0] in _TENS_WORDS:
        return _TENS_WORDS[parts[0]]
    if len(parts) == 2 and parts[0] in _TENS_WORDS and parts[1] in _NUMBER_WORDS and 1 <= _NUMBER_WORDS[parts[1]] <= 9:
        return _TENS_WORDS[parts[0]] + _NUMBER_WORDS[parts[1]]
    return None


@dataclass(frozen=True)
class _RelativeCandidate:
    """One parsed rolling window, before the longest one is chosen.

    ``seconds`` is the comparable length (days are converted at 86 400 s so a
    day-unit and an hour-unit phrase in one query compete on equal terms).
    ``start_at``/``end_at`` are set only for ``timestamp`` precision.
    """

    seconds: int
    start_date: date
    end_date: date
    surface: str
    precision: str = PRECISION_DATE
    start_at: datetime | None = None
    end_at: datetime | None = None


def _duration_candidate(count_token: str, unit_token: str, surface: str, *, now: datetime, unit_map: Mapping[str, str]) -> _RelativeCandidate | None:
    """Build the candidate for "<prefix> <count> <unit>" or return ``None``."""
    count = _parse_count(count_token)
    unit = unit_map.get(unit_token.casefold())
    if count is None or unit is None:
        return None
    today = now.date()
    if unit in _UNIT_SECONDS:
        seconds = count * _UNIT_SECONDS[unit]
        start_at = now - timedelta(seconds=seconds)
        return _RelativeCandidate(
            seconds=seconds, start_date=start_at.date(), end_date=today, surface=surface,
            precision=PRECISION_TIMESTAMP, start_at=start_at, end_at=now,
        )
    days = count * _UNIT_DAYS[unit]
    return _RelativeCandidate(
        seconds=days * 86400, start_date=today - timedelta(days=days - 1), end_date=today,
        surface=surface,
    )


def _day_candidate(start: date, end: date, surface: str) -> _RelativeCandidate:
    return _RelativeCandidate(
        seconds=((end - start).days + 1) * 86400, start_date=start, end_date=end, surface=surface,
    )


@dataclass(frozen=True)
class TemporalIntent:
    """One resolved, application-owned time scope.

    ``start_date``/``end_date`` are inclusive; ``None`` on either side means
    unbounded there. ``window_days`` is the inclusive day count when both ends
    are bounded, else ``None``. ``expressions`` records the surface forms that
    drove the decision so an operator (and T69's disclosure) can see *why*
    without re-parsing.

    ``precision`` (T73) is ``"date"`` for calendar-day bounds and
    ``"timestamp"`` for a sub-day rolling duration, in which case
    ``start_at``/``end_at`` hold the exact inclusive UTC instants and
    ``start_date``/``end_date`` are merely their calendar dates. Use
    :meth:`contains` rather than comparing dates by hand so both precisions
    are honoured.
    """

    mode: str
    start_date: date | None = None
    end_date: date | None = None
    expressions: tuple[str, ...] = ()
    degradations: tuple[str, ...] = ()
    as_of: str = ""
    #: Always ``"application"``. Present so a serialized intent can be told
    #: apart from anything a model might emit into a log or trace.
    source: str = "application"
    precision: str = PRECISION_DATE
    start_at: datetime | None = None
    end_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.mode not in TEMPORAL_MODES:
            raise TemporalIntentError(
                f"mode must be one of {sorted(TEMPORAL_MODES)!r}, got {self.mode!r}"
            )
        if self.start_date is not None and self.end_date is not None and self.start_date > self.end_date:
            raise TemporalIntentError("start_date must not be after end_date")
        if self.precision not in TEMPORAL_PRECISIONS:
            raise TemporalIntentError(
                f"precision must be one of {sorted(TEMPORAL_PRECISIONS)!r}, got {self.precision!r}"
            )
        if self.precision == PRECISION_DATE:
            if self.start_at is not None or self.end_at is not None:
                raise TemporalIntentError("date-precision intent must not carry start_at/end_at")
            return
        # Timestamp precision: both instants required, tz-aware UTC, ordered,
        # and the calendar fields must describe the same instants.
        for label, value in (("start_at", self.start_at), ("end_at", self.end_at)):
            if not isinstance(value, datetime):
                raise TemporalIntentError(f"timestamp-precision intent requires {label}")
            if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
                raise TemporalIntentError(f"{label} must be timezone-aware")
        start_at = self.start_at.astimezone(UTC)
        end_at = self.end_at.astimezone(UTC)
        if start_at > end_at:
            raise TemporalIntentError("start_at must not be after end_at")
        object.__setattr__(self, "start_at", start_at)
        object.__setattr__(self, "end_at", end_at)
        if self.start_date != start_at.date() or self.end_date != end_at.date():
            raise TemporalIntentError("start_date/end_date must match start_at/end_at for timestamp precision")

    @property
    def is_explicit(self) -> bool:
        """True when the analyst's own words set the scope."""
        return self.mode in EXPLICIT_MODES

    @property
    def is_bounded(self) -> bool:
        return self.start_date is not None and self.end_date is not None

    @property
    def window_days(self) -> int | None:
        if not self.is_bounded:
            return None
        return (self.end_date - self.start_date).days + 1

    @property
    def window_seconds(self) -> int | None:
        """Exact inclusive span for timestamp precision, else ``None``."""
        if self.precision != PRECISION_TIMESTAMP:
            return None
        return int((self.end_at - self.start_at).total_seconds())

    @property
    def is_degraded(self) -> bool:
        return bool(self.degradations)

    @property
    def scope(self) -> str:
        """``strict``, ``policy`` or ``open`` -- see the module docstring."""
        if not self.is_bounded:
            return SCOPE_OPEN
        if self.mode in POLICY_MODES:
            return SCOPE_POLICY
        if self.mode == MODE_AMBIGUOUS:
            return SCOPE_OPEN
        return SCOPE_STRICT

    @property
    def is_strict(self) -> bool:
        return self.scope == SCOPE_STRICT

    def contains(self, published: datetime | None) -> bool:
        """Whether a verified publication instant falls inside this scope.

        Date precision compares whole UTC calendar days (inclusive both ends);
        timestamp precision compares exact instants. ``None`` is never inside
        any scope -- an unverified timestamp cannot satisfy a bound.
        """
        if published is None:
            return False
        if published.tzinfo is None or published.tzinfo.utcoffset(published) is None:
            return False
        instant = published.astimezone(UTC)
        if self.precision == PRECISION_TIMESTAMP:
            return self.start_at <= instant <= self.end_at
        day = instant.date()
        if self.start_date is not None and day < self.start_date:
            return False
        if self.end_date is not None and day > self.end_date:
            return False
        return True

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe view with stable types.

        ``mode``/``as_of``/``source``/``precision``/``scope`` are strings,
        ``start_date``/``end_date`` are ``YYYY-MM-DD`` strings or ``null``,
        ``start_at``/``end_at`` are ISO-8601 UTC instants or ``null`` (set only
        for timestamp precision), ``window_days`` is a number or ``null``,
        ``is_explicit`` is a bool, and ``expressions``/``degradations`` are
        arrays of strings.
        """
        return {
            "mode": self.mode,
            "start_date": self.start_date.isoformat() if self.start_date else None,
            "end_date": self.end_date.isoformat() if self.end_date else None,
            "window_days": self.window_days,
            "is_explicit": self.is_explicit,
            "expressions": list(self.expressions),
            "degradations": list(self.degradations),
            "as_of": self.as_of,
            "source": self.source,
            "precision": self.precision,
            "start_at": self.start_at.isoformat() if self.start_at else None,
            "end_at": self.end_at.isoformat() if self.end_at else None,
            "scope": self.scope,
        }


@dataclass(frozen=True)
class TemporalPlanIntent:
    """Intent for a whole plan: the query's own scope plus per-subquery scopes.

    Held on :attr:`~.contracts.QueryPlan.temporal_intent` as an
    invocation-owned attachment (the same pattern as ``india_assessment`` and
    ``planner_degradations``) rather than as fields on :class:`~.contracts.
    Subquery`, so the closed planner JSON contract and every existing
    ``Subquery`` equality assertion stay exactly as they were.
    """

    query_intent: TemporalIntent
    subquery_intents: Mapping[str, TemporalIntent]
    branch_intents: Mapping[str, TemporalIntent]

    def for_subquery(self, subquery_id: str) -> TemporalIntent:
        """The subquery's own intent, falling back to the query's."""
        return self.subquery_intents.get(subquery_id, self.query_intent)

    def for_branch(self, branch: str) -> TemporalIntent:
        return self.branch_intents.get(branch, self.query_intent)

    @property
    def is_mixed(self) -> bool:
        """Whether the subqueries genuinely ask about different time spans."""
        return len({_intent_key(i) for i in self.subquery_intents.values()}) > 1

    @property
    def effective_intent(self) -> TemporalIntent:
        """The single scope describing the whole plan.

        For a mixed plan this is the *union* of the subquery spans -- broad
        enough to contain every branch, never narrower than any one of them.
        """
        if not self.is_mixed:
            return self.query_intent
        return _union_intent(self.subquery_intents.values(), as_of=self.query_intent.as_of)

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_intent": self.query_intent.to_dict(),
            "effective_intent": self.effective_intent.to_dict(),
            "is_mixed": self.is_mixed,
            "subquery_intents": {k: v.to_dict() for k, v in sorted(self.subquery_intents.items())},
            "branch_intents": {k: v.to_dict() for k, v in sorted(self.branch_intents.items())},
        }


def _intent_key(intent: TemporalIntent) -> tuple[str, date | None, date | None, str, datetime | None, datetime | None]:
    return (intent.mode, intent.start_date, intent.end_date, intent.precision, intent.start_at, intent.end_at)


def _broad(mode: str, *, as_of: str, expressions: tuple[str, ...], reason: str) -> TemporalIntent:
    """Unbounded intent. The only degradation direction this module allows."""
    return TemporalIntent(
        mode=mode, start_date=None, end_date=None, expressions=expressions,
        degradations=(reason,), as_of=as_of,
    )


def _explicit_windows(text: str, today: date) -> tuple[list[tuple[date | None, date, str]], list[str]]:
    """Every explicit calendar window in ``text``, plus invalid-date reasons.

    Matched most specific first (full dates, then month-year, then ranges,
    then bare years) so a more precise form is not swallowed by a looser one.
    A ``None`` start means open on the left ("before 2015") -- deliberately not
    a fabricated floor date, which would be an application-invented bound.
    """
    windows: list[tuple[date | None, date, str]] = []
    problems: list[str] = []
    consumed: list[tuple[int, int]] = []

    def _overlaps(span: tuple[int, int]) -> bool:
        return any(span[0] < end and start < span[1] for start, end in consumed)

    def _add(start: date | None, end: date, surface: str, span: tuple[int, int]) -> None:
        if _overlaps(span):
            return
        consumed.append(span)
        windows.append((start, end, surface))

    for match in _ISO_LIKE.finditer(text):
        iso = _ISO_DATE.match(match.group(0))
        parsed = _safe_date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3))) if iso else None
        if parsed is None:
            problems.append(f"invalid_calendar_date:{match.group(0)}")
            consumed.append(match.span())
            continue
        _add(parsed, parsed, match.group(0), match.span())

    for pattern, order in ((_DAY_MONTH_YEAR, "dmy"), (_MONTH_DAY_YEAR, "mdy")):
        for match in pattern.finditer(text):
            if order == "dmy":
                day, month_name, year = match.group(1), match.group(2), match.group(3)
            else:
                month_name, day, year = match.group(1), match.group(2), match.group(3)
            parsed = _safe_date(int(year), _MONTHS[month_name], int(day))
            if parsed is None:
                problems.append(f"invalid_calendar_date:{match.group(0).strip()}")
                consumed.append(match.span())
                continue
            _add(parsed, parsed, match.group(0).strip(), match.span())

    # Open-ended "since March 2025" must be seen before the bare "March 2025"
    # month window, which would otherwise clamp it to that single month.
    for match in _SINCE_MONTH_OF_YEAR.finditer(text):
        month, year = _MONTHS[match.group(1)], int(match.group(2))
        start = date(year, month, 1)
        _add(start, max(today, start), match.group(0), match.span())

    for match in _MONTH_YEAR.finditer(text):
        month, year = _MONTHS[match.group(1)], int(match.group(2))
        _add(date(year, month, 1), _month_end(year, month), match.group(0), match.span())

    for pattern in (_BETWEEN_YEARS, _YEAR_RANGE):
        for match in pattern.finditer(text):
            first, second = int(match.group(1)), int(match.group(2))
            if first > second:
                problems.append(f"reversed_range:{match.group(0)}")
                consumed.append(match.span())
                continue
            _add(date(first, 1, 1), date(second, 12, 31), match.group(0), match.span())

    for match in _SINCE_YEAR.finditer(text):
        year = int(match.group(1))
        _add(date(year, 1, 1), max(today, date(year, 1, 1)), match.group(0), match.span())

    for match in _AFTER_YEAR.finditer(text):
        # "after 2018" excludes 2018 itself; "since 2018" includes it.
        start = date(int(match.group(1)) + 1, 1, 1)
        _add(start, max(today, start), match.group(0), match.span())

    for match in _UNTIL_YEAR.finditer(text):
        year = int(match.group(1))
        _add(None, date(year - 1, 12, 31), match.group(0), match.span())

    for match in _YEAR.finditer(text):
        year = int(match.group(1))
        _add(date(year, 1, 1), date(year, 12, 31), match.group(0), match.span())

    windows.sort(key=lambda item: (item[0] is not None, item[0] or date.min, item[1]))
    return windows, problems


def _relative_window(text: str, now: datetime) -> _RelativeCandidate | None:
    """The single relative window in ``text``, if any (longest span wins).

    ``now`` is the request instant: day-unit phrases only need its date, but
    minute/hour phrases ("past 24 hours") are exact instants counted back from
    it, so the full :class:`TimeContext.now` is required here.
    """
    today = now.date()
    candidates: list[_RelativeCandidate] = []

    for match in _RELATIVE_N_UNITS.finditer(text):
        candidate = _duration_candidate(
            match.group(1), match.group(2), match.group(0), now=now, unit_map=_UNIT_ALIASES,
        )
        if candidate is not None:
            candidates.append(candidate)

    for match in _RELATIVE_N_ATTACHED.finditer(text):
        candidate = _duration_candidate(
            match.group(1), match.group(2), match.group(0), now=now, unit_map=_ATTACHED_UNITS,
        )
        if candidate is not None:
            candidates.append(candidate)

    for match in _RELATIVE_SINGLE.finditer(text):
        candidate = _duration_candidate("1", match.group(1), match.group(0), now=now, unit_map=_UNIT_ALIASES)
        if candidate is not None:
            candidates.append(candidate)

    for match in _THIS_PERIOD.finditer(text):
        period = match.group(1)
        if period == "week":
            start = today - timedelta(days=today.weekday())
        elif period == "month":
            start = date(today.year, today.month, 1)
        elif period == "quarter":
            start = date(today.year, 3 * ((today.month - 1) // 3) + 1, 1)
        else:
            start = date(today.year, 1, 1)
        candidates.append(_day_candidate(start, today, match.group(0)))

    for match in _YEAR_TO_DATE.finditer(text):
        candidates.append(_day_candidate(date(today.year, 1, 1), today, match.group(0)))

    for match in _CALENDAR_DAY.finditer(text):
        candidates.append(_day_candidate(today, today, match.group(0)))

    for match in _SINCE_YESTERDAY.finditer(text):
        candidates.append(_day_candidate(today - timedelta(days=1), today, match.group(0)))

    for match in _YESTERDAY.finditer(text):
        day = today - timedelta(days=1)
        candidates.append(_day_candidate(day, day, match.group(0)))

    for match in _SINCE_MONTH.finditer(text):
        start = date(today.year, _MONTHS[match.group(1)], 1)
        if start > today:  # "since December" said in March means last December
            start = date(today.year - 1, start.month, 1)
        candidates.append(_day_candidate(start, today, match.group(0)))

    if not candidates:
        return None
    # Broadest wins: two relative phrases in one question are a superset ask,
    # and widening is the safe direction. Ties keep the earlier surface form.
    return max(candidates, key=lambda item: item.seconds)


def parse_temporal_intent(
    text: str,
    *,
    time_context: TimeContext,
    default_window_days: int = DEFAULT_WINDOW_DAYS,
) -> TemporalIntent:
    """Resolve one piece of analyst text into a :class:`TemporalIntent`.

    Deterministic: same text + same context always gives the same result. No
    clock is read (the context supplies "today"), no LLM is called, and no
    planner/model field is consulted.
    """
    context = require_time_context(time_context)
    if not isinstance(default_window_days, int) or isinstance(default_window_days, bool) or default_window_days < 1:
        raise TemporalIntentError("default_window_days must be a positive integer")
    today = context.as_of_date
    now = context.now
    as_of = context.as_of
    lowered = _casefold(text)

    all_time = _matched(_ALL_TIME, lowered)
    timeline = _matched(_TIMELINE, lowered)
    historical = _matched(_HISTORICAL, lowered)
    latest = _matched(_LATEST, lowered)
    explicit, problems = _explicit_windows(lowered, today)
    relative = _relative_window(lowered, now)

    expressions = tuple(dict.fromkeys(
        [w[2] for w in explicit]
        + ([relative.surface] if relative else [])
        + list(all_time) + list(timeline) + list(historical) + list(latest)
    ))

    # --- contradictions and invalid scopes: degrade broad, never narrow ----
    if problems:
        return _broad(MODE_AMBIGUOUS, as_of=as_of, expressions=expressions, reason=problems[0])
    if all_time and (explicit or relative):
        return _broad(
            MODE_AMBIGUOUS, as_of=as_of, expressions=expressions,
            reason="all_time_with_bounded_window",
        )

    start: date | None = None
    end: date | None = None
    degradations: list[str] = []
    # Exact instants survive only while the resolved window is exactly the
    # rolling duration the analyst named; any intersection or clamp that
    # changes the calendar span drops back to date precision, which is the
    # widening (safe) direction.
    precision = PRECISION_DATE
    start_at: datetime | None = None
    end_at: datetime | None = None

    if explicit:
        starts = [window[0] for window in explicit]
        # Any open-left member ("before 2015") makes the whole span open-left.
        start = None if any(s is None for s in starts) else min(starts)
        end = max(window[1] for window in explicit)
        if len(explicit) > 1:
            # Several dated references: span them rather than picking one.
            degradations.append(f"multiple_explicit_ranges_spanned:{len(explicit)}")
        if start is not None and start > today:
            return _broad(
                MODE_AMBIGUOUS, as_of=as_of, expressions=expressions,
                reason="future_range_rejected",
            )
        if end > today:
            end = today
            degradations.append("clamped_future_end")

    if relative:
        if not explicit:
            start, end = relative.start_date, relative.end_date
            precision, start_at, end_at = relative.precision, relative.start_at, relative.end_at
        else:
            # Both an explicit range and a relative one: the intersection is
            # what the analyst can coherently have meant.
            overlap_start = relative.start_date if start is None else max(start, relative.start_date)
            overlap_end = min(end, relative.end_date)
            if overlap_start > overlap_end:
                return _broad(
                    MODE_AMBIGUOUS, as_of=as_of, expressions=expressions,
                    reason="relative_and_explicit_ranges_disjoint",
                )
            start, end = overlap_start, overlap_end
            degradations.append("relative_intersected_with_explicit_range")
            if (
                relative.precision == PRECISION_TIMESTAMP
                and (start, end) == (relative.start_date, relative.end_date)
            ):
                precision, start_at, end_at = relative.precision, relative.start_at, relative.end_at

    # --- mode precedence ---------------------------------------------------
    if timeline:
        mode = MODE_TIMELINE
        if start is None:
            end = today  # unbounded on the left; a timeline runs up to now
    elif all_time:
        return TemporalIntent(
            mode=MODE_ALL_TIME, start_date=None, end_date=None,
            expressions=expressions, degradations=tuple(degradations), as_of=as_of,
        )
    elif explicit:
        mode = MODE_EXPLICIT_RANGE
    elif relative:
        mode = MODE_RELATIVE_WINDOW
    elif historical:
        mode, end = MODE_HISTORICAL, today
    elif latest:
        mode = MODE_LATEST
        start, end = today - timedelta(days=default_window_days - 1), today
    else:
        mode = MODE_DEFAULT_RECENT
        start, end = today - timedelta(days=default_window_days - 1), today

    return TemporalIntent(
        mode=mode, start_date=start, end_date=end, expressions=expressions,
        degradations=tuple(degradations), as_of=as_of,
        precision=precision, start_at=start_at, end_at=end_at,
    )


def _union_intent(intents: Iterable[TemporalIntent], *, as_of: str) -> TemporalIntent:
    """The broadest intent covering every input (used for mixed plans)."""
    collected = list(intents)
    if not collected:
        raise TemporalIntentError("cannot union an empty set of intents")
    starts = [i.start_date for i in collected]
    ends = [i.end_date for i in collected]
    start = None if any(s is None for s in starts) else min(starts)
    end = None if any(e is None for e in ends) else max(ends)
    expressions = tuple(dict.fromkeys(e for i in collected for e in i.expressions))
    degradations = tuple(dict.fromkeys(d for i in collected for d in i.degradations))
    # The union keeps exact instants only when every member has them; mixing
    # a timestamp scope with a calendar one widens to whole days.
    precision = PRECISION_DATE
    start_at: datetime | None = None
    end_at: datetime | None = None
    if collected and all(i.precision == PRECISION_TIMESTAMP for i in collected):
        precision = PRECISION_TIMESTAMP
        start_at = min(i.start_at for i in collected)
        end_at = max(i.end_at for i in collected)
    return TemporalIntent(
        mode=MODE_MIXED, start_date=start, end_date=end, expressions=expressions,
        degradations=degradations, as_of=as_of,
        precision=precision, start_at=start_at, end_at=end_at,
    )


def _temporal_expression_occurrences(text: str, expressions: Sequence[str]) -> list[tuple[int, str]]:
    """Return source-owned temporal expressions in their query order.

    ``TemporalIntent.expressions`` is intentionally grouped by parser family
    (calendar, relative, then keyword modes), not by surface position.  Plan
    attachment needs the latter: it is the only deterministic way to map a
    planner's ordered subqueries to multiple temporal clauses in the user's
    query.  The expressions themselves are still only candidates; callers
    must never accept a model expression which has no matching source
    occurrence.
    """
    lowered = _casefold(text)
    occurrences: list[tuple[int, str]] = []
    for expression in expressions:
        candidate = _casefold(expression)
        if not candidate:
            continue
        start = 0
        while True:
            position = lowered.find(candidate, start)
            if position < 0:
                break
            occurrences.append((position, candidate))
            start = position + max(1, len(candidate))
    occurrences.sort(key=lambda item: (item[0], -len(item[1]), item[1]))
    return occurrences


def _source_owned_subquery_intent(
    subquery_text: str,
    *,
    source_occurrences: list[tuple[int, str]],
    time_context: TimeContext,
    default_window_days: int,
    inherited: TemporalIntent,
) -> TemporalIntent:
    """Resolve one planner subquery without trusting its temporal wording.

    The planner may rewrite a subquery and may also inject a date.  A parsed
    expression is eligible only when its exact normalized surface occurs in
    the application-owned query, and each source occurrence can be consumed
    once in deterministic subquery order.  Valid expressions are reparsed as
    a tiny application-owned fragment, so injected expressions cannot affect
    contradictions, bounds, or mode precedence either.
    """
    parsed = parse_temporal_intent(
        subquery_text, time_context=time_context, default_window_days=default_window_days
    )
    if parsed.mode == MODE_DEFAULT_RECENT or not parsed.expressions:
        return inherited

    owned: list[str] = []
    for expression in parsed.expressions:
        normalized = _casefold(expression)
        match_index = next(
            (index for index, (_position, source_expression) in enumerate(source_occurrences)
             if source_expression == normalized),
            None,
        )
        if match_index is None:
            continue
        _position, source_expression = source_occurrences.pop(match_index)
        owned.append(source_expression)

    if not owned:
        return inherited

    # Reparse only source-owned surfaces.  This prevents a model-added
    # expression from changing a valid owned expression into a contradiction
    # or widening its range.
    return parse_temporal_intent(
        " ".join(owned), time_context=time_context, default_window_days=default_window_days
    )


def resolve_plan_temporal_intent(
    plan: "QueryPlan",
    *,
    query: str | None = None,
    time_context: TimeContext,
    default_window_days: int = DEFAULT_WINDOW_DAYS,
) -> TemporalPlanIntent:
    """Resolve intent for a parsed plan: the query's, then every subquery's.

    ``query`` defaults to the plan's ``original_query`` -- itself
    application-bound by ``bind_query_plan_identity``, not model text. A
    subquery with no temporal language of its own inherits the query's intent
    rather than silently defaulting to the recent window, which is what makes
    "compare 2021 with the latest position" come out mixed instead of recent.

    ``plan.time_scope`` and ``Subquery.date_range`` are deliberately never
    read: they are model-authored and non-authoritative.
    """
    context = require_time_context(time_context)
    source_query = query if isinstance(query, str) and query.strip() else plan.original_query
    query_intent = parse_temporal_intent(
        source_query, time_context=context, default_window_days=default_window_days
    )

    source_occurrences = _temporal_expression_occurrences(
        source_query, query_intent.expressions
    )
    subquery_intents: dict[str, TemporalIntent] = {}
    branch_intents: dict[str, TemporalIntent] = {}
    for branch in plan.analysis_branches:
        branch_members: list[TemporalIntent] = []
        for subquery in branch.subqueries:
            intent = _source_owned_subquery_intent(
                subquery.question,
                source_occurrences=source_occurrences,
                time_context=context,
                default_window_days=default_window_days,
                inherited=query_intent,
            )
            subquery_intents[subquery.id] = intent
            branch_members.append(intent)
        if not branch_members:
            branch_intents[branch.branch] = query_intent
        elif len({_intent_key(i) for i in branch_members}) == 1:
            branch_intents[branch.branch] = branch_members[0]
        else:
            branch_intents[branch.branch] = _union_intent(branch_members, as_of=context.as_of)

    return TemporalPlanIntent(
        query_intent=query_intent,
        subquery_intents=subquery_intents,
        branch_intents=branch_intents,
    )


def attach_temporal_intent(
    plan: "QueryPlan",
    *,
    query: str | None = None,
    time_context: TimeContext | None = None,
    default_window_days: int = DEFAULT_WINDOW_DAYS,
) -> "QueryPlan":
    """Return ``plan`` with :attr:`QueryPlan.temporal_intent` populated.

    Called from exactly one place per planner (``QueryPlanner.plan`` and
    ``CompactQueryPlanner.plan``), which is where untrusted planner output has
    just been parsed. Deliberately **not** also called at the pipeline ingress:
    ``pipeline.planner`` is duck-typed, and rebuilding a double's plan there
    would break the object-identity contract existing tests assert between the
    plan a planner returned and the plan retrieval receives.

    Idempotent and non-fatal by design:

    * a plan that already carries an intent is returned unchanged, so a future
      second attachment point cannot double-attach or overwrite;
    * with no ``time_context`` (a legacy/offline caller) the plan is returned
      untouched -- T67 must not invent a request time, and an un-attached plan
      is exactly the pre-T67 shape;
    * a parse failure is swallowed into a ``planner_degradations`` entry rather
      than failing the turn, matching how the planners already treat their own
      non-fatal problems.
    """
    if getattr(plan, "temporal_intent", None) is not None or time_context is None:
        return plan
    try:
        resolved = resolve_plan_temporal_intent(
            plan, query=query, time_context=time_context, default_window_days=default_window_days
        )
    except Exception as exc:  # noqa: BLE001 - intent is advisory; never fail a turn on it
        return replace(
            plan,
            planner_degradations=plan.planner_degradations + (
                f"temporal_intent:unavailable:{type(exc).__name__}",
            ),
        )
    return replace(plan, temporal_intent=resolved)
