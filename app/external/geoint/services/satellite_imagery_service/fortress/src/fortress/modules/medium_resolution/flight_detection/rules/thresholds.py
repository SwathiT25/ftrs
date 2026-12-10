"""Settings and alert rules of aircraft counting. Pure functions, no I/O."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

DEFAULTS: dict[str, Any] = {
    "enabled": True,              # master switch (a place is still only counted when it is switched on)
    "min_confidence": 0.40,       # detections below this are not stored
    "alert_enabled": True,
    "alert_increase": 1,          # alert when the count rises by at least this much since the previous clear observation (0 = off)
    "alert_min_count": 0,         # alert when at least this many aircraft are present (0 = off)
    "min_visible_percent": 50.0,  # an observation with less of the ground visible than this is not used as the "previous clear observation"
    "alert_recent_days": 3,       # a count of a picture older than this is history, never an alert
}
_BOUNDS = {"min_confidence": (0.05, 0.99), "alert_increase": (0, 500), "alert_min_count": (0, 5000), "min_visible_percent": (0.0, 100.0), "alert_recent_days": (0, 60)}
_BOOLS = ("enabled", "alert_enabled")


class BadSetting(ValueError):
    pass


def clean_settings(patch: dict[str, Any]) -> dict[str, Any]:
    """Validate a settings patch. Unknown keys and out-of-range values are refused (the caller gets a sentence, nothing is half-saved)."""
    out: dict[str, Any] = {}
    for key, value in patch.items():
        if key not in DEFAULTS:
            raise BadSetting(f"Unknown setting: {key}")
        if key in _BOOLS:
            if not isinstance(value, bool):
                raise BadSetting(f"{key} must be true or false")
            out[key] = value
            continue
        try:
            number = float(value)
        except (TypeError, ValueError) as exc:
            raise BadSetting(f"{key} must be a number") from exc
        lo, hi = _BOUNDS[key]
        if not lo <= number <= hi:
            raise BadSetting(f"{key} must be between {lo:g} and {hi:g}")
        out[key] = int(number) if isinstance(DEFAULTS[key], int) else number
    return out


def parse_stored(raw: dict[str, str]) -> dict[str, Any]:
    """Stored text values -> typed settings, with defaults for anything missing or unreadable."""
    out = dict(DEFAULTS)
    for key, text in raw.items():
        if key not in DEFAULTS:
            continue
        try:
            out[key] = (text == "true") if key in _BOOLS else (int(float(text)) if isinstance(DEFAULTS[key], int) else float(text))
        except ValueError:
            pass
    return out


@dataclass(frozen=True)
class Verdict:
    rule: str                 # increase | min_count
    text: str


def evaluate(count: int, previous: Optional[int], previous_date: Optional[str], s: dict[str, Any]) -> list[Verdict]:
    """What this count means. With no previous clear observation there is nothing to compare, so the first count never reads as an increase (no alert storm on the first day)."""
    out: list[Verdict] = []
    inc = int(s.get("alert_increase", 0))
    if inc > 0 and previous is not None and count - previous >= inc:
        out.append(Verdict("increase", f"{count} aircraft, up by {count - previous} since {previous_date}"))
    floor = int(s.get("alert_min_count", 0))
    if floor > 0 and count >= floor:
        out.append(Verdict("min_count", f"{count} aircraft present (alert level {floor})"))
    return out


def title_of(place: str, count: int, verdicts: list[Verdict], previous: Optional[int]) -> str:
    delta = f", {count - previous:+d}" if previous is not None else ""
    return f"Aircraft · {place} · {count} aircraft{delta}"
