"""Pydantic request models for /api/social-summarizer/* (Report Generator surface)."""

from __future__ import annotations

import re
from typing import List, Optional

from pydantic import BaseModel, Field, field_validator

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class GenerateReportRequest(BaseModel):
    keyword: Optional[str] = ""
    start_date: Optional[str] = ""
    end_date: Optional[str] = ""
    handles: List[str] = Field(default_factory=list)
    channels: List[str] = Field(default_factory=list)
    limit: int = Field(20, ge=1, le=200)
    depth: str = "summary"
    mode: Optional[str] = None


class SendReportRequest(BaseModel):
    to_emails: List[str] = Field(default_factory=list, max_length=50)
    keyword: Optional[str] = ""
    date_from: Optional[str] = ""
    date_to: Optional[str] = ""
    summary: Optional[str] = ""
    events: Optional[List[dict]] = Field(default_factory=list)
    all_sources: Optional[List[dict]] = Field(default_factory=list)

    @field_validator("to_emails")
    @classmethod
    def _validate_emails(cls, value: List[str]) -> List[str]:
        cleaned = [v.strip() for v in value if v.strip()]
        for email in cleaned:
            if len(email) > 320 or not _EMAIL_RE.match(email):
                raise ValueError(f"{email!r} is not a valid email address")
        if not cleaned:
            raise ValueError("at least one recipient email is required")
        return cleaned


class AddHandleRequest(BaseModel):
    platform: str = Field(..., min_length=1, max_length=40)
    handle: str = Field(..., min_length=1, max_length=200)
    display_name: Optional[str] = None
    category: Optional[str] = "Custom"
