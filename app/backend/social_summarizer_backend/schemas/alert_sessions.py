"""Pydantic request models for /api/social-summarizer/alert-sessions/*.

user_id is deliberately absent -- sessions are scoped to the authenticated caller
(Depends(require_user) in routers/alert_sessions.py) rather than a client-supplied field,
the same ownership model the News Alert Sessions use.
"""

from __future__ import annotations

import re
from typing import List, Literal, Optional
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


class AlertSessionRequest(BaseModel):
    name: str = Field("Alert Session", min_length=1, max_length=200)
    keyword: str = Field("", max_length=1000)
    handles: List[str] = Field(default_factory=list, max_length=200)
    channels: List[str] = Field(default_factory=list, max_length=20)
    to_emails: List[str] = Field(default_factory=list, max_length=50)
    schedule_mode: Literal["preset", "custom"] = "preset"
    interval_hours: int = Field(24, ge=1, le=24)
    custom_times: List[str] = Field(default_factory=list, max_length=24)
    timezone: str = "Asia/Kolkata"
    enabled: bool = True
    mode: str = "summary"
    lookback: str = "24h"
    start_date: Optional[str] = None
    end_date: Optional[str] = None

    @field_validator("custom_times")
    @classmethod
    def _validate_custom_times(cls, value: List[str]) -> List[str]:
        for t in value:
            if not _HHMM_RE.match(t):
                raise ValueError(f"{t!r} is not a valid HH:MM (24h) time")
        return sorted(set(value))

    @field_validator("timezone")
    @classmethod
    def _validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except Exception:
            raise ValueError(f"{value!r} is not a valid IANA timezone name (e.g. 'Asia/Kolkata')") from None
        return value

    @field_validator("to_emails")
    @classmethod
    def _validate_emails(cls, value: List[str]) -> List[str]:
        cleaned = [v.strip() for v in value if v.strip()]
        for email in cleaned:
            if len(email) > 320 or not _EMAIL_RE.match(email):
                raise ValueError(f"{email!r} is not a valid email address")
        return cleaned
