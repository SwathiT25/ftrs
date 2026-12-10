"""Pydantic request/response models for /api/chat and /api/sessions/*."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator

from rag_pipeline_updated.conversation import MAX_SUBMITTED_QUERY_CHARS


class ChatRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=MAX_SUBMITTED_QUERY_CHARS, description="User question or follow-up")
    session_id: str | None = Field(
        default=None,
        max_length=128,
        pattern=r"^[A-Za-z0-9_-]{1,128}$",
        description="Existing session id; a new UUID4 is generated and returned if omitted",
    )
    stream: bool = Field(
        default=False,
        description="Reserved for future streaming support. Only non-streaming responses are produced today.",
    )

    @field_validator("query")
    @classmethod
    def _query_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("query must not be blank")
        return value


class CitationOut(BaseModel):
    id: str
    url: str
    title: str
    snippet: str


class IndiaRelevanceOut(BaseModel):
    level: int
    weight_guidance: str


class ChatResponse(BaseModel):
    session_id: str
    turn_id: str | None = Field(
        default=None,
        description="Set when this turn was recorded in session memory; use with "
        "GET /api/sessions/{session_id}/turns/{turn_id}/citations to fetch these "
        "citations again later. None on the rare fail-closed case where the turn "
        "wasn't recorded despite a successful answer.",
    )
    query: str
    answer: str
    citations: list[CitationOut] = Field(default_factory=list)
    india_relevance: IndiaRelevanceOut | None = None
    retrieval_metrics: dict[str, Any] = Field(default_factory=dict)
    degradations: list[str] = Field(default_factory=list)
    # Additive, bounded per-turn routing diagnostics.  This is application-
    # generated metadata only; it contains no prompts, credentials, or raw
    # evidence text.
    routing_diagnostics: dict[str, Any] = Field(default_factory=dict)
    timestamp: str


class CapsuleSourceRefOut(BaseModel):
    ordinal: int
    heading: str
    sourceurl: str


class ConversationTurnOut(BaseModel):
    turn_id: str
    session_id: str
    submitted_query: str
    resolved_query: str
    as_of: str = ""
    topic: str = ""
    entities: list[str] = Field(default_factory=list)
    query_intent: list[str] = Field(default_factory=list)
    dimensions: list[str] = Field(default_factory=list)
    answer_outline: list[str] = Field(default_factory=list)
    follow_up_hooks: list[str] = Field(default_factory=list)
    source_refs_conversation_reference_only: list[CapsuleSourceRefOut] = Field(default_factory=list)
    # Full answer and failure state for audit/history
    answer_markdown: str = ""
    ok: bool = False
    failed_stage: str | None = None
    error_text: str = ""
    error_id: str = ""
    created_at: str = ""


class SessionHistoryResponse(BaseModel):
    session_id: str
    turn_count: int
    turns: list[ConversationTurnOut] = Field(default_factory=list)


class FullHistoryResponse(BaseModel):
    turn_count: int
    turns: list[ConversationTurnOut] = Field(default_factory=list)


class CurrentSessionResponse(BaseModel):
    session_id: str | None = None


class ClaimSessionResponse(BaseModel):
    session_id: str
    owned: bool
    claimed: bool


class SessionDeleteResponse(BaseModel):
    session_id: str
    cleared: bool


class TurnDeleteResponse(BaseModel):
    session_id: str
    turn_id: str
    deleted: bool


class TurnCitationsResponse(BaseModel):
    session_id: str
    turn_id: str
    citations: list[CitationOut] = Field(default_factory=list)
