"""Pydantic request/response models for /api/digest/*."""

from __future__ import annotations

import re
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator, model_validator

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class DigestSettingsIn(BaseModel):
    # Free-text keywords and/or v4 taxonomy codes -- at least one (see _keyword_or_taxonomy).
    keyword: str = Field("", max_length=1000)
    taxonomy_codes: list[str] = Field(default_factory=list)
    # A list rather than one string: the settings form's ad-hoc "Send To"
    # field accepts a comma/semicolon-separated batch (the frontend splits it
    # before this ever arrives), same as the Report Generator's send-report
    # flow -- every scheduled run goes to everyone in the list.
    to_emails: list[str] = Field(..., min_length=1, max_length=25)
    send_time: str = Field(..., description="24h HH:MM, e.g. 07:00")
    timezone: str = "Asia/Kolkata"
    enabled: bool = True
    # Optional narrowing filters on top of the keyword search -- gdelt.action_country
    # / event_root_code / event_code terms filters (see summarizer_service.py's
    # search_and_summarize). Empty list means "no restriction on this axis".
    countries: list[str] = Field(default_factory=list)
    root_codes: list[str] = Field(default_factory=list)
    event_codes: list[str] = Field(default_factory=list)
    # "current": the curated, reranked top-N narrative, unchanged cost.
    # "complete": also emails an "All Sources" link-list appendix -- the full,
    # unranked inventory of every article that day containing the keyword,
    # not just the top N the narrative can name and stay readable. Costs
    # meaningfully more per run (see summarizer_service._complete_relevant_sources)
    # -- a scheduled digest pays that cost once per day, not per viewer.
    # IGNORED (kept so older clients and saved settings still validate): there is a single mode
    # now -- every relevant article is retrieved and summarized; see search_and_summarize.
    mode: Literal["current", "complete"] = "current"

    @field_validator("timezone")
    @classmethod
    def _validate_timezone(cls, value: str) -> str:
        # Must be a real IANA name: "IST"/"asia/kolkata" used to be saved and then crash
        # scheduler.start() on the next restart, which stopped the whole platform booting.
        value = value.strip()
        try:
            ZoneInfo(value)
        except Exception:
            raise ValueError(f"{value!r} is not a valid IANA timezone name (e.g. 'Asia/Kolkata')") from None
        return value

    @field_validator("taxonomy_codes")
    @classmethod
    def _validate_taxonomy(cls, value: list[str]) -> list[str]:
        from ..services import taxonomy_v4

        cleaned = sorted({v.strip() for v in value if v and v.strip()})
        unknown = taxonomy_v4.unknown_codes(cleaned)
        if unknown:
            raise ValueError(f"unknown taxonomy code(s): {unknown}")
        return cleaned

    @model_validator(mode="after")
    def _keyword_or_taxonomy(self) -> "DigestSettingsIn":
        if not self.keyword.strip() and not self.taxonomy_codes:
            raise ValueError("enter a keyword or select a taxonomy topic")
        return self

    @field_validator("send_time")
    @classmethod
    def _validate_time(cls, value: str) -> str:
        if not _TIME_RE.match(value):
            raise ValueError("send_time must be 24h HH:MM, e.g. 07:00")
        return value

    @field_validator("to_emails")
    @classmethod
    def _validate_emails(cls, value: list[str]) -> list[str]:
        cleaned = [v.strip() for v in value if v.strip()]
        if not cleaned:
            raise ValueError("at least one recipient email is required")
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
    # Per-run tracking (digest_history columns added 2026-10-18); None on rows written before them.
    recipients: list[str] | None = None
    scheduled_for: str | None = None
    run_type: str | None = None           # 'scheduled' | 'test'
    attempt: int | None = None
    error_kind: str | None = None         # scheduler.classify_error


class DigestEnabledIn(BaseModel):
    enabled: bool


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
