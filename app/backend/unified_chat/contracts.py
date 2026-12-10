"""Serializable request and evidence contracts for unified News/Social chat."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ChatMode(str, Enum):
    NEWS = "news"
    SOCIAL = "social"
    HYBRID = "hybrid"


class TurnRequest(ContractModel):
    message: str = Field(min_length=1, max_length=4000)
    mode: ChatMode | None = None
    session_id: UUID | None = None
    request_id: UUID = Field(default_factory=uuid4)
    depth: Literal["standard"] = "standard"
    stream: bool = False

    @field_validator("message")
    @classmethod
    def message_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("message must not be blank")
        return value


class RetrievalQuery(ContractModel):
    id: str = Field(min_length=1, max_length=80)
    semantic_query: str = Field(min_length=1, max_length=1000)
    keyword_query: str = Field(min_length=1, max_length=1000)
    entities: tuple[str, ...] = Field(default=(), max_length=3)
    platforms: tuple[str, ...] = Field(default=(), max_length=12)
    author: str | None = Field(default=None, max_length=200)

    @field_validator("id", "semantic_query", "keyword_query")
    @classmethod
    def required_text_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("query id and query strings must not be blank")
        return value.strip()

    @field_validator("entities", "platforms")
    @classmethod
    def list_items_must_not_be_blank(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        cleaned = tuple(value.strip() for value in values)
        if any(not value for value in cleaned):
            raise ValueError("entity and platform values must not be blank")
        return cleaned


class SourcePlan(ContractModel):
    source: Literal["news", "social"]
    subqueries: tuple[RetrievalQuery, ...] = Field(min_length=1, max_length=4)
    coverage_goals: tuple[str, ...] = Field(default=(), max_length=16)

    @model_validator(mode="after")
    def subquery_ids_are_unique(self) -> "SourcePlan":
        ids = [query.id for query in self.subqueries]
        if len(ids) != len(set(ids)):
            raise ValueError("subquery ids must be unique within a source plan")
        return self

    @field_validator("coverage_goals")
    @classmethod
    def coverage_goals_must_not_be_blank(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        cleaned = tuple(value.strip() for value in values)
        if any(not value for value in cleaned):
            raise ValueError("coverage goals must not be blank")
        return cleaned


class UnifiedPlan(ContractModel):
    standalone_query: str = Field(min_length=1, max_length=2000)
    news: SourcePlan | None = None
    social: SourcePlan | None = None
    india_relevance: str = Field(max_length=1000)
    route: Literal["analysis", "listing", "chitchat"]
    ambiguities: tuple[str, ...] = Field(default=(), max_length=16)
    reading_note: str | None = Field(default=None, max_length=200)

    @field_validator("reading_note")
    @classmethod
    def reading_note_blank_is_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("standalone_query", "india_relevance")
    @classmethod
    def plan_text_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("plan text fields must not be blank")
        return value.strip()

    @model_validator(mode="after")
    def source_plan_keys_match_sources(self) -> "UnifiedPlan":
        if self.news is not None and self.news.source != "news":
            raise ValueError("news field must contain a News SourcePlan")
        if self.social is not None and self.social.source != "social":
            raise ValueError("social field must contain a Social SourcePlan")
        return self


class TimeScope(ContractModel):
    as_of: datetime
    start_utc: datetime | None = None
    end_utc: datetime | None = None
    strict: bool
    allow_day_precision: bool = False
    mode: str = Field(min_length=1, max_length=64)
    limitations: tuple[str, ...] = ()

    @field_validator("as_of", "start_utc", "end_utc")
    @classmethod
    def normalize_aware_datetimes(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("time scope datetimes must be timezone-aware")
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def bounds_are_ordered_and_not_future(self) -> "TimeScope":
        if self.start_utc is not None and self.end_utc is not None:
            if self.start_utc >= self.end_utc:
                raise ValueError("time scope must satisfy start_utc < end_utc")
        if self.end_utc is not None and self.end_utc > self.as_of:
            raise ValueError("time scope end_utc must not be after as_of")
        return self

    def contains(self, timestamp: datetime | None) -> bool:
        """Return whether an aware timestamp is within the half-open UTC bounds."""
        if timestamp is None or timestamp.tzinfo is None or timestamp.utcoffset() is None:
            return False
        instant = timestamp.astimezone(timezone.utc)
        if self.start_utc is not None and instant < self.start_utc:
            return False
        if self.end_utc is not None and instant >= self.end_utc:
            return False
        return True


    def admits(self, timestamp: datetime | None, precision: TimestampPrecision) -> bool:
        """Admit exact instants or fully contained date-only publication days.

        Date-only values are UTC-normalized calendar dates in the source schema;
        they do not become verified instants. Partial boundary days and estimated
        scrape times cannot establish strict interval membership.
        """
        if precision == TimestampPrecision.VERIFIED:
            return self.contains(timestamp) and timestamp < self.as_of
        if precision != TimestampPrecision.DAY or not self.allow_day_precision or timestamp is None:
            return False
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            return False
        day_start = timestamp.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = day_start + timedelta(days=1)
        return (self.start_utc is None or day_start >= self.start_utc) and day_end <= (self.end_utc or self.as_of)


class TimestampPrecision(str, Enum):
    VERIFIED = "verified"
    ESTIMATED = "estimated"
    DAY = "day"
    UNKNOWN = "unknown"


class EvidenceItem(ContractModel):
    id: str = Field(min_length=3, max_length=80)
    source: Literal["news", "social"]
    native_id: str = Field(min_length=1, max_length=300)
    title: str = Field(default="", max_length=1000)
    url: str | None = Field(default=None, max_length=4000)
    text: str = Field(default="", max_length=12000)
    published_at: datetime | None = None
    timestamp_precision: TimestampPrecision
    subquery_id: str = Field(min_length=1, max_length=80)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("published_at")
    @classmethod
    def published_at_must_be_aware(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("published_at must be timezone-aware")
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def evidence_id_matches_source_prefix(self) -> "EvidenceItem":
        prefix = "N-" if self.source == "news" else "S-"
        suffix = self.id.removeprefix(prefix)
        if not self.id.startswith(prefix) or not suffix.isdigit() or int(suffix) < 1:
            raise ValueError(f"{self.source} evidence id must use prefix {prefix} and a positive number")
        return self


class BranchStatus(str, Enum):
    COMPLETE = "complete"
    NO_HITS = "no_hits"
    PARTIAL = "partial"
    DEPENDENCY_ERROR = "dependency_error"
    BUDGET_EXHAUSTED = "budget_exhausted"


class BranchResult(ContractModel):
    source: Literal["news", "social"]
    status: BranchStatus
    evidence: tuple[EvidenceItem, ...] = Field(default=(), max_length=48)
    limitations: tuple[str, ...] = ()
    covered_subqueries: tuple[str, ...] = ()
    metrics: dict[str, float | int | str | bool] = Field(default_factory=dict)
    # Pagination (all optional; defaults keep single-page behaviour). ``continuation`` is an opaque
    # server-side cursor (see pagination.py): ``exclude=True`` keeps it out of every model_dump /
    # model_dump_json (prompts, traces, API payloads) and ``repr=False`` out of logs. Read it as an
    # attribute only where state is persisted server-side.
    has_more: bool = False
    estimated_total: int | None = Field(default=None, ge=0)
    continuation: str | None = Field(default=None, exclude=True, repr=False, max_length=16000)
    incomplete_reason: Literal["cap", "timeout", "budget", "error"] | None = None

    @model_validator(mode="after")
    def evidence_sources_match_branch(self) -> "BranchResult":
        if any(item.source != self.source for item in self.evidence):
            raise ValueError("branch evidence must match the branch source")
        return self


class Claim(ContractModel):
    text: str = Field(min_length=1, max_length=4000)
    evidence_ids: tuple[str, ...] = ()
    premises: tuple[str, ...] = ()
    contradictions: tuple[str, ...] = ()
    uncertainty: str = Field(default="", max_length=2000)


class BranchMemo(ContractModel):
    source: Literal["news", "social"]
    claims: tuple[Claim, ...] = Field(default=(), max_length=32)
    limitations: tuple[str, ...] = ()
    status: str = Field(min_length=1, max_length=64)


class RequestContext(ContractModel):
    owner_id: str = Field(min_length=1, max_length=300)
    submitted_query: str = Field(min_length=1, max_length=4000)
    mode: ChatMode
    request_id: UUID
    session_id: UUID | None = None
    as_of: datetime
    scope: TimeScope
    deadline: float = Field(ge=0)
    # Resolved standalone question from the planner (set via model_copy after
    # planning); stages that reason about the question fall back to the raw text.
    standalone_query: str | None = Field(default=None, max_length=2000)

    @property
    def question(self) -> str:
        """Resolved standalone question when known, else the raw submitted text."""
        return self.standalone_query or self.submitted_query

    @field_validator("submitted_query")
    @classmethod
    def query_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("submitted_query must not be blank")
        return value

    @field_validator("as_of")
    @classmethod
    def request_time_must_be_aware_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("as_of must be timezone-aware")
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def scope_uses_the_request_instant(self) -> "RequestContext":
        if self.scope.as_of != self.as_of:
            raise ValueError("scope.as_of must equal the request as_of instant")
        return self


class TurnResponse(ContractModel):
    request_id: UUID
    session_id: UUID | None = None
    turn_id: str = Field(min_length=1, max_length=200)
    mode: ChatMode
    status: Literal["complete", "partial", "clarification_required", "failed"]
    answer_markdown: str = Field(max_length=20000)
    citations: tuple[dict[str, Any], ...] = ()
    coverage: dict[str, Any] = Field(default_factory=dict)
    timings_ms: dict[str, float] = Field(default_factory=dict)
    mode_selection: dict[str, Any] = Field(default_factory=dict)
    next_action: str | None = Field(default=None, max_length=1000)
