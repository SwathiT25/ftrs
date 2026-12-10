"""Pydantic request/response models for /api/digest/*."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field, field_validator

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class DigestSettingsIn(BaseModel):
    keyword: str = Field(..., min_length=1, max_length=200)
    email: str
    send_time: str = Field(..., description="24h HH:MM, e.g. 07:00")
    timezone: str = "Asia/Kolkata"
    enabled: bool = True
    # Optional narrowing filters on top of the keyword search -- gdelt.action_country
    # / event_root_code / event_code terms filters (see summarizer_service.py's
    # search_and_summarize). Empty list means "no restriction on this axis".
    countries: list[str] = Field(default_factory=list)
    root_codes: list[str] = Field(default_factory=list)
    event_codes: list[str] = Field(default_factory=list)

    @field_validator("send_time")
    @classmethod
    def _validate_time(cls, value: str) -> str:
        if not _TIME_RE.match(value):
            raise ValueError("send_time must be 24h HH:MM, e.g. 07:00")
        return value

    @field_validator("email")
    @classmethod
    def _validate_email(cls, value: str) -> str:
        if not _EMAIL_RE.match(value):
            raise ValueError("email must be a valid email address")
        return value


class DigestSettingsOut(DigestSettingsIn):
    updated_at: str | None = None


class DigestHistoryEntry(BaseModel):
    id: str
    date: str
    keyword: str
    count: int = 0
    status: str
    error: str | None = None
    sent_at: str


class CountryOption(BaseModel):
    code: str
    name: str


class RootCodeOption(BaseModel):
    code: str
    label: str


class EventCodeOption(BaseModel):
    code: str
    root_code: str
    label: str


class DigestFiltersResponse(BaseModel):
    countries: list[CountryOption]
    roots: list[RootCodeOption]
    events: list[EventCodeOption]
