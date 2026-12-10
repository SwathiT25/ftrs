"""Pydantic request/response models for /api/news/date-bounds and
/api/news/summarize."""

from __future__ import annotations

from pydantic import BaseModel, Field


class DateBoundsResponse(BaseModel):
    min_date: str | None = None
    max_date: str | None = None


class SummarizeRequest(BaseModel):
    keyword: str = Field(..., min_length=1, max_length=200)
    date_from: str = Field(..., description="YYYY-MM-DD")
    date_to: str = Field(..., description="YYYY-MM-DD")
    limit: int = Field(20, ge=1, le=50)


class SummarizeEventOut(BaseModel):
    id: str
    headline: str
    snippet: str
    url: str
    source: str | None = None
    scraped_at: str | None = None
    # Best-effort date extracted from the article's own wire-style dateline
    # (e.g. "New Delhi, July 3 :") -- the article's real date, which can be
    # weeks earlier than scraped_at. None when no dateline was found.
    dateline: str | None = None
    score: float


class SummarizeResponse(BaseModel):
    summary: str
    count: int
    events: list[SummarizeEventOut] = Field(default_factory=list)
