"""Pydantic request/response models for /api/news/recent."""

from __future__ import annotations

from pydantic import BaseModel, Field


class TimelineEventOut(BaseModel):
    date: str | None = None
    event: str
    url: str


class NewsTopicOut(BaseModel):
    id: str
    headline: str
    snippet: str
    url: str
    source: str
    country: str
    published_at: str | None = None
    timeline: list[TimelineEventOut] = Field(default_factory=list)


class NewsRecentResponse(BaseModel):
    count: int
    topics: list[NewsTopicOut] = Field(default_factory=list)
