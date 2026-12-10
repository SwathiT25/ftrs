"""Pydantic request/response models for /api/news/date-bounds and
/api/news/summarize."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from ..services.sources import normalize_sources

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class DateBoundsResponse(BaseModel):
    min_date: str | None = None
    max_date: str | None = None


class SummarizeRequest(BaseModel):
    # Free-text keywords and/or v4 taxonomy codes (services/taxonomy_v4.py) -- at least one.
    keyword: str = Field("", max_length=1000)
    taxonomy_codes: list[str] = Field(default_factory=list)
    # Country codes (GET /api/summarizer/countries). Empty: no country focus.
    countries: list[str] = Field(default_factory=list, max_length=20)
    # Source filter: ["all"] or a subset of gdelt / satp / trusted (services/sources.py). Omitted or empty = all.
    sources: list[str] = Field(default_factory=lambda: ["all"])
    date_from: str = Field(..., description="YYYY-MM-DD")
    date_to: str = Field(..., description="YYYY-MM-DD")
    limit: int = Field(20, ge=1, le=50)
    # "summary": quick single-pass overview (today's only mode, unchanged).
    # "report": longer, more input articles, and a formally structured
    # Markdown report (title/executive summary/thematic sections) instead of
    # a few paragraphs. See summarizer_service._REPORT_SYSTEM_PROMPT.
    depth: Literal["summary", "report"] = "summary"
    # "current": today's behaviour, a curated reranked top-`limit` narrative,
    # unchanged cost. "complete": adds `all_sources` -- the full, unranked
    # inventory of every date-scoped article containing a search term, not
    # just the top-`limit` the narrative can name and stay readable. Costs
    # meaningfully more (an extra OpenSearch pass over the whole date-scoped
    # universe -- see summarizer_service._complete_relevant_sources), only paid
    # when explicitly requested.
    # IGNORED (kept so older clients and saved settings still validate): there is a single mode
    # now -- every relevant article is retrieved and summarized; see search_and_summarize.
    mode: Literal["current", "complete"] = "current"
    # Client-generated id (UUID) so POST /summarize/{request_id}/cancel can
    # stop this run. Optional: omitted means the run is not cancellable by id
    # (it is still cancelled if the client disconnects).
    request_id: str | None = Field(None, min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")

    @field_validator("sources")
    @classmethod
    def _validate_sources(cls, value: list[str]) -> list[str]:
        return normalize_sources(value)


class SummarizeEventOut(BaseModel):
    id: str
    headline: str
    snippet: str
    url: str
    source: str | None = None
    scraped_at: str | None = None
    # Which source family it came from: "gdelt" | "satp" | "trusted" (services/sources.source_kind).
    source_kind: str | None = None
    # Best-effort date extracted from the article's own wire-style dateline
    # (e.g. "New Delhi, July 3 :") -- the article's real date, which can be
    # weeks earlier than scraped_at. None when no dateline was found.
    dateline: str | None = None
    # Real publish timestamp (ISO-8601 with offset) when one could be resolved -- the UI's
    # "Published" badge and the emailed report read it. Without this field Pydantic silently
    # dropped it from every response.
    published_time: str | None = None
    score: float
    # Which individual, comma-split search term(s) this article matched (see
    # summarizer_service._split_keywords) -- e.g. ["India"] for a search of
    # "India,China,Pakistan" where the article only matched "India". Empty for
    # results from older callers that don't set it.
    matched_keywords: list[str] = Field(default_factory=list)


class SummarizeSourceOut(BaseModel):
    """One row of the "complete data mode" appendix -- unranked, so it
    carries no score/dateline the way SummarizeEventOut's curated cards do,
    just enough to identify and link to the article."""
    url: str
    headline: str
    source: str | None = None
    source_table: str
    source_kind: str | None = None
    published_time: str | None = None
    # Reranker relevance (0-1) when it could be checked -- every listed source cleared the same
    # relevance floor as the curated top-N.
    score: float | None = None
    matched_keywords: list[str] = Field(default_factory=list)


class SummarizeResponse(BaseModel):
    summary: str
    count: int
    # True when more taxonomy sub-topics were selected than one search runs
    # (SUMMARIZER_TAXONOMY_MAX_LEAVES); the first ones in taxonomy order were searched.
    taxonomy_truncated: bool = False
    # Human-readable description of what was searched (keywords, taxonomy names, countries) --
    # used as the report title in the PDF and email.
    query_label: str = ""
    events: list[SummarizeEventOut] = Field(default_factory=list)
    # Every article the summary was written over, in the numbering it cites (#1..#len(events)
    # are `events`; the rest are the other relevant articles it also covers).
    summary_sources: list[SummarizeEventOut] = Field(default_factory=list)
    # Populated only when the request set mode="complete" -- see
    # SummarizeRequest.mode and summarizer_service._complete_relevant_sources.
    all_sources: list[SummarizeSourceOut] = Field(default_factory=list)
    # True when all_sources is the genuinely complete date-scoped inventory;
    # False when the date range was too wide to resolve one and all_sources
    # instead holds a best-effort dedupe of the capped, reranked hits pool
    # (see search_and_summarize). Absent/False for mode="current" (empty
    # all_sources either way, so the distinction doesn't matter there).
    all_sources_complete: bool = False


class SendReportRequest(BaseModel):
    """The already-generated report, sent back verbatim rather than
    re-searched -- what gets emailed must match exactly what the analyst
    saw and chose to send, not a fresh (possibly different) query result."""
    # A list rather than one string: the Report Generator's ad-hoc "Send To"
    # field accepts a comma/semicolon-separated batch (the frontend splits it
    # before this ever arrives), sent to everyone in one message rather than
    # one request per recipient.
    to_emails: list[str] = Field(..., min_length=1, max_length=25)
    keyword: str = Field(..., min_length=1, max_length=1000)
    date_from: str = Field(..., description="YYYY-MM-DD")
    date_to: str = Field(..., description="YYYY-MM-DD")
    summary: str = Field(..., min_length=1)
    events: list[SummarizeEventOut] = Field(default_factory=list)
    summary_sources: list[SummarizeEventOut] = Field(default_factory=list)
    all_sources: list[SummarizeSourceOut] = Field(default_factory=list)

    @field_validator("to_emails")
    @classmethod
    def _validate_emails(cls, value: list[str]) -> list[str]:
        cleaned = [v.strip() for v in value if v.strip()]
        if not cleaned:
            raise ValueError("at least one recipient email is required")
        for email in cleaned:
            if len(email) < 3 or len(email) > 320 or not _EMAIL_RE.match(email):
                raise ValueError(f"{email!r} is not a valid email address")
        # Dedup while preserving order -- typing the same address twice (or
        # picking the analyst list and a matching temp address) must not
        # double-send to it.
        seen, deduped = set(), []
        for email in cleaned:
            key = email.lower()
            if key not in seen:
                seen.add(key)
                deduped.append(email)
        return deduped


class SendReportResponse(BaseModel):
    sent: bool = True
