"""Deterministic UTC half-open time scopes for unified-chat turns."""

from __future__ import annotations

import re
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .contracts import TimeScope

UTC = timezone.utc
IST = ZoneInfo("Asia/Kolkata")
_ZONE_PATTERN = re.compile(
    r"(?<![:/\w])((?:[A-Za-z_+-]+(?:/[A-Za-z0-9_+-]+)+)|UTC|GMT|IST|EST|EDT|PST|PDT|CST|CDT|CET|CEST|BST)(?!\w)",
    re.IGNORECASE,
)
_CLOCK_TOKEN = re.compile(
    r"\b(?:\d{1,2}:\d{2}(?:\s*[ap]m)?|\d{1,2}\s*[ap]m)\b",
    re.IGNORECASE,
)
_CLOCK_SCOPE_CUE = re.compile(r"\b(?:at|between|from|after|before|until|since|on)\b", re.IGNORECASE)
_CLOCK_RANGE = re.compile(
    r"\b(?:between\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)?\s+and\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)?|"
    r"from\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)?\s+to\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)?)\b",
    re.IGNORECASE,
)


class ClarificationRequired(ValueError):
    """The submitted wording does not define one safe temporal scope."""


def _as_utc(value: datetime | str) -> datetime:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("as_of must be an ISO-8601 datetime") from exc
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("as_of must be a timezone-aware datetime")
    return value.astimezone(UTC)


def _calendar_timezone(message: str) -> tuple[ZoneInfo | timezone, str]:
    names = {match.upper() if "/" not in match else match for match in _ZONE_PATTERN.findall(message)}
    if len(names) > 1:
        raise ClarificationRequired("The request names multiple time zones")
    if not names:
        return IST, "Asia/Kolkata"
    name = next(iter(names))
    if name == "IST":
        return IST, "Asia/Kolkata"
    if name in {"UTC", "GMT"}:
        return UTC, name
    if "/" not in name:
        raise ClarificationRequired(
            f"Timezone abbreviation {name!r} is ambiguous; use UTC/GMT or an IANA zone such as America/New_York"
        )
    try:
        return ZoneInfo(name), name
    except ZoneInfoNotFoundError as exc:
        raise ClarificationRequired(f"Unsupported timezone {name!r}; use an IANA timezone name") from exc


def resolve(message: str, as_of: datetime | str, recent_days: int = 90) -> TimeScope:
    """Resolve user text against a caller-frozen instant; never reads a clock.

    Existing News temporal parsing is reused. Calendar dates default to India
    local time, but explicit UTC/GMT/IST/IANA zones are honored. Elapsed
    timestamp windows use the original UTC instant. Calendar bounds become
    local-midnight UTC half-open intervals.
    """
    if not isinstance(message, str) or not message.strip():
        raise ValueError("message must be a non-blank string")
    if not isinstance(recent_days, int) or isinstance(recent_days, bool) or recent_days < 1:
        raise ValueError("recent_days must be a positive integer")
    instant = _as_utc(as_of)
    if _CLOCK_RANGE.search(message):
        raise ClarificationRequired(
            "Clock-of-day scopes are not supported yet; provide a calendar date or relative duration"
        )
    for clock_match in _CLOCK_TOKEN.finditer(message):
        left = message[max(0, clock_match.start() - 48):clock_match.start()]
        if _CLOCK_SCOPE_CUE.search(left):
            raise ClarificationRequired(
                "Clock-of-day scopes are not supported yet; provide a calendar date or relative duration"
            )
    calendar_zone, zone_label = _calendar_timezone(message)

    # Lazy imports avoid loading the News pipeline for contract-only imports.
    from rag_pipeline_updated.temporal_intent import (
        MODE_AMBIGUOUS,
        MODE_DEFAULT_RECENT,
        MODE_LATEST,
        PRECISION_TIMESTAMP,
        parse_temporal_intent,
    )
    from rag_pipeline_updated.time_context import TimeContext

    utc_context = TimeContext(now=instant, source="injected")
    local_date = instant.astimezone(calendar_zone).date()
    # The existing parser reads a UTC calendar date; this synthetic frozen
    # instant gives it the date in the user's requested calendar timezone.
    calendar_context = TimeContext(
        now=datetime.combine(local_date, time(12), tzinfo=UTC), source="injected"
    )
    intent = parse_temporal_intent(message, time_context=calendar_context, default_window_days=recent_days)
    if intent.mode == MODE_AMBIGUOUS:
        reason = intent.degradations[0] if intent.degradations else "conflicting time expressions"
        raise ClarificationRequired(f"Could not resolve the requested time scope: {reason}")

    if intent.precision == PRECISION_TIMESTAMP:
        # Relative hours/days are elapsed UTC durations, never shifted to IST.
        intent = parse_temporal_intent(message, time_context=utc_context, default_window_days=recent_days)
        if intent.mode == MODE_AMBIGUOUS:
            reason = intent.degradations[0] if intent.degradations else "conflicting time expressions"
            raise ClarificationRequired(f"Could not resolve the requested time scope: {reason}")
        start_utc = intent.start_at
        end_utc = min(intent.end_at, instant) if intent.end_at is not None else None
    else:
        start_utc = (
            datetime.combine(intent.start_date, time.min, tzinfo=calendar_zone).astimezone(UTC)
            if intent.start_date is not None
            else None
        )
        if intent.end_date is None:
            end_utc = None
        else:
            next_local_midnight = datetime.combine(
                intent.end_date + timedelta(days=1), time.min, tzinfo=calendar_zone
            ).astimezone(UTC)
            # For a scope including today, the request instant is the exclusive
            # upper bound; future articles/posts cannot satisfy today's scope.
            end_utc = min(next_local_midnight, instant)

    if start_utc is not None and end_utc is not None and start_utc >= end_utc:
        raise ClarificationRequired("The requested time interval is empty at the request instant")

    strict = bool(start_utc is not None or end_utc is not None) and intent.is_explicit and intent.mode not in {
        MODE_DEFAULT_RECENT,
        MODE_LATEST,
    }
    limitations: list[str] = []
    if intent.mode in {MODE_DEFAULT_RECENT, MODE_LATEST}:
        limitations.extend((
            f"vague_recent_window_days={recent_days}",
            "recent-window policy is not an exhaustive latest-content guarantee",
        ))
    if intent.precision != PRECISION_TIMESTAMP and (start_utc is not None or end_utc is not None):
        limitations.append("calendar dates interpreted in " + zone_label)

    return TimeScope(
        as_of=instant,
        start_utc=start_utc,
        end_utc=end_utc,
        strict=strict,
        mode=intent.mode,
        limitations=tuple(limitations),
    )


__all__ = ["ClarificationRequired", "TimeScope", "resolve"]
