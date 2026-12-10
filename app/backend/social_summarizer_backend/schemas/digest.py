"""Pydantic request models for /api/social-summarizer/digest/*.

user_id is deliberately absent from these models -- unlike the standalone sm_summarizer app
(which trusted a client-supplied user_id field), settings are always scoped to the
authenticated caller (Depends(require_user) in routers/digest.py), the same ownership model
the News Daily Digest uses.
"""

from __future__ import annotations

import re
from typing import List, Optional
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


class DigestSettingsIn(BaseModel):
    keyword: str = Field("", max_length=1000)
    handles: List[str] = Field(default_factory=list, max_length=200)
    channels: List[str] = Field(default_factory=list, max_length=20)
    to_emails: List[str] = Field(default_factory=list, max_length=50)
    send_time: str = "08:00"
    timezone: str = "Asia/Kolkata"
    enabled: bool = True
    mode: str = "summary"

    @field_validator("send_time")
    @classmethod
    def _validate_send_time(cls, value: str) -> str:
        if not _HHMM_RE.match(value):
            raise ValueError(f"{value!r} is not a valid HH:MM (24h) time")
        return value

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


class DigestEnabledIn(BaseModel):
    enabled: bool


class DigestHistoryEntry(BaseModel):
    id: str
    user_id: int
    date: str
    keyword: str
    count: int = 0
    status: str
    error: Optional[str] = None
    sent_at: str
