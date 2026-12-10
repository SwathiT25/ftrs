"""Pydantic request/response models for /api/summarizer/alert-sessions/*."""

from __future__ import annotations

import re
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator, model_validator

from ..services.sources import normalize_sources

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_ALLOWED_INTERVALS = (6, 8, 12, 24)
_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _validate_custom_times(value: list[str] | None) -> list[str] | None:
    if value is None:
        return None
    for t in value:
        if not _HHMM_RE.match(t):
            raise ValueError(f"{t!r} is not a valid HH:MM (24h) time")
    deduped = sorted(set(value))
    if not deduped:
        raise ValueError("custom_times must not be empty when provided")
    return deduped


def _validate_timezone(value: str | None) -> str | None:
    """Must be a real IANA zone name ("Asia/Kolkata", not "IST"/"asia/kolkata"): an invalid one
    used to be stored and then broke every later read of the session (500 on the list page,
    so the session could no longer even be edited or deleted) and the ticker every 5 min."""
    if value is None:
        return None
    value = value.strip()
    try:
        ZoneInfo(value)
    except Exception:
        raise ValueError(f"{value!r} is not a valid IANA timezone name (e.g. 'Asia/Kolkata')") from None
    return value


def _validate_taxonomy_codes(value: list[str] | None) -> list[str] | None:
    """v4 taxonomy codes (services/taxonomy_v4.py): Domain/Topic/Category/Sub-Topic."""
    if value is None:
        return None
    from ..services import taxonomy_v4  # file-based, cheap, cached

    cleaned = sorted({v.strip() for v in value if v and v.strip()})
    unknown = taxonomy_v4.unknown_codes(cleaned)
    if unknown:
        raise ValueError(f"unknown taxonomy code(s): {unknown}")
    return cleaned


def _validate_emails(value: list[str]) -> list[str]:
    cleaned = [v.strip() for v in value if v.strip()]
    for email in cleaned:
        if len(email) < 3 or len(email) > 320 or not _EMAIL_RE.match(email):
            raise ValueError(f"{email!r} is not a valid email address")
    seen, deduped = set(), []
    for email in cleaned:
        key = email.lower()
        if key not in seen:
            seen.add(key)
            deduped.append(email)
    return deduped


class AlertSessionIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    keywords: str = Field("", max_length=1000)
    mode: Literal["current", "complete"] = "current"
    # Was `= 12`: since _validate_schedule_mode requires EXACTLY one of
    # interval_hours/custom_times, a caller that follows normal REST
    # convention and omits the field it isn't setting (rather than sending
    # `interval_hours: null` explicitly) got interval_hours defaulted to 12
    # -- which then collided with a provided custom_times and was rejected
    # as "exactly one ... must be set", even though the request's intent was
    # unambiguous. `None` matches AlertSessionPatch's own default below and
    # makes every caller state its schedule type explicitly, rather than
    # silently falling back to a 12h preset nobody chose.
    interval_hours: int | None = None
    custom_times: list[str] | None = None
    timezone: str = "Asia/Kolkata"
    status: Literal["active", "paused"] = "active"
    domain_codes: list[str] = Field(default_factory=list)
    category_codes: list[str] = Field(default_factory=list)
    topic_codes: list[str] = Field(default_factory=list)
    taxonomy_codes: list[str] = Field(default_factory=list)
    countries: list[str] = Field(default_factory=list, max_length=20)
    # Source filter: ["all"] or a subset of gdelt / satp / trusted (services/sources.py).
    sources: list[str] = Field(default_factory=lambda: ["all"])
    recipients: list[str] = Field(..., min_length=1, max_length=50)

    @field_validator("sources")
    @classmethod
    def _validate_sources(cls, value: list[str]) -> list[str]:
        return normalize_sources(value)

    @field_validator("taxonomy_codes")
    @classmethod
    def _validate_taxonomy(cls, value: list[str]) -> list[str]:
        return _validate_taxonomy_codes(value)

    @field_validator("interval_hours")
    @classmethod
    def _validate_interval(cls, value: int | None) -> int | None:
        if value is not None and value not in _ALLOWED_INTERVALS:
            raise ValueError(f"interval_hours must be one of {_ALLOWED_INTERVALS}")
        return value

    @field_validator("custom_times")
    @classmethod
    def _validate_custom_times_field(cls, value: list[str] | None) -> list[str] | None:
        return _validate_custom_times(value)

    @field_validator("recipients")
    @classmethod
    def _validate_recipients(cls, value: list[str]) -> list[str]:
        cleaned = _validate_emails(value)
        if not cleaned:
            raise ValueError("at least one recipient email is required")
        return cleaned

    @field_validator("timezone")
    @classmethod
    def _validate_timezone_field(cls, value: str) -> str:
        return _validate_timezone(value)

    @model_validator(mode="after")
    def _validate_schedule_mode(self) -> "AlertSessionIn":
        if (self.interval_hours is None) == (self.custom_times is None):
            raise ValueError("exactly one of interval_hours or custom_times must be set")
        return self


class AlertSessionPatch(BaseModel):
    """PUT body -- every field optional, only the keys actually present are updated (see
    alert_session_store.update_session)."""
    name: str | None = Field(None, min_length=1, max_length=200)
    keywords: str | None = Field(None, max_length=1000)
    mode: Literal["current", "complete"] | None = None
    interval_hours: int | None = None
    custom_times: list[str] | None = None
    timezone: str | None = None
    status: Literal["active", "paused", "deleted"] | None = None
    domain_codes: list[str] | None = None
    category_codes: list[str] | None = None
    topic_codes: list[str] | None = None
    taxonomy_codes: list[str] | None = None
    countries: list[str] | None = None
    sources: list[str] | None = None
    recipients: list[str] | None = None

    @field_validator("sources")
    @classmethod
    def _validate_sources(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else normalize_sources(value)

    @field_validator("taxonomy_codes")
    @classmethod
    def _validate_taxonomy(cls, value: list[str] | None) -> list[str] | None:
        return _validate_taxonomy_codes(value)

    @field_validator("interval_hours")
    @classmethod
    def _validate_interval(cls, value: int | None) -> int | None:
        if value is not None and value not in _ALLOWED_INTERVALS:
            raise ValueError(f"interval_hours must be one of {_ALLOWED_INTERVALS}")
        return value

    @field_validator("custom_times")
    @classmethod
    def _validate_custom_times_field(cls, value: list[str] | None) -> list[str] | None:
        return _validate_custom_times(value)

    @field_validator("recipients")
    @classmethod
    def _validate_recipients(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned = _validate_emails(value)
        if not cleaned:
            raise ValueError("at least one recipient email is required")
        return cleaned

    @field_validator("timezone")
    @classmethod
    def _validate_timezone_field(cls, value: str | None) -> str | None:
        return _validate_timezone(value)

    @model_validator(mode="after")
    def _reject_explicit_nulls(self) -> "AlertSessionPatch":
        """Omitting a field leaves it unchanged; sending it as an explicit null used to slip
        through (the router only drops UNSET fields) -- `recipients: null` silently deleted every
        recipient, and null name/mode/timezone/status hit NOT NULL constraints (500).
        interval_hours/custom_times are the exception: null is how a caller switches schedule
        type, and the router clears the other one (see routers/alert_sessions.py)."""
        non_nullable = ("name", "mode", "timezone", "status", "recipients")
        bad = [f for f in non_nullable if f in self.model_fields_set and getattr(self, f) is None]
        if bad:
            raise ValueError(f"{', '.join(bad)} cannot be null (omit the field to leave it unchanged)")
        if "interval_hours" in self.model_fields_set and "custom_times" in self.model_fields_set \
                and (self.interval_hours is None) == (self.custom_times is None):
            raise ValueError("exactly one of interval_hours or custom_times must be set")
        return self


class AlertSessionOut(BaseModel):
    id: int
    name: str
    keywords: str
    mode: str
    interval_hours: int | None
    custom_times: list[str] | None = None
    timezone: str
    status: str
    domain_codes: list[str]
    category_codes: list[str]
    topic_codes: list[str]
    taxonomy_codes: list[str] = Field(default_factory=list)
    countries: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=lambda: ["all"])
    recipients: list[str]
    created_by: int
    created_by_name: str | None = None
    created_at: str
    updated_at: str
    alert_times: list[str]
    current_window: dict[str, str] | None = None
    last_run: dict[str, Any] | None = None
    next_run: str | None = None


class RunDeliveryOut(BaseModel):
    email: str
    status: str
    error: str | None = None
    sent_at: str


class RunArticleOut(BaseModel):
    article_url: str
    headline: str
    source: str
    published_at: str | None = None
    matched_topic_code: str | None = None


class AlertRunOut(BaseModel):
    id: int
    session_id: int
    run_at: str
    window_start: str
    window_end: str
    status: str
    article_count: int
    summary: str | None = None
    error: str | None = None
    matched_topic_codes: list[str]
    config_snapshot: dict[str, Any]


class AlertRunDetailOut(AlertRunOut):
    articles: list[RunArticleOut]
    deliveries: list[RunDeliveryOut]
