"""Pydantic response models for /api/auth/sessions/* (live-user dashboard)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class UserStatusOut(BaseModel):
    """One app_users account's live status.

    ``active_session_count`` greater than 1 means the same credentials are
    currently signed in from more than one place.
    """

    user_id: int
    username: str
    full_name: str
    role: Literal["admin", "user"]
    account_enabled: bool
    is_online: bool
    active_session_count: int
    last_seen_at: str | None = None


class RosterResponse(BaseModel):
    count: int
    users: list[UserStatusOut] = Field(default_factory=list)


class ActiveSessionOut(BaseModel):
    id: int
    user_id: int
    username: str
    full_name: str
    session_seq: int = Field(
        description="1, 2, 3... in login order for this specific user account -- "
        "distinguishes which concurrent login this is when the same credentials "
        "are signed in from more than one place."
    )
    ip_address: str
    user_agent: str
    login_at: str | None = None
    last_seen_at: str | None = None
    current_module: str | None = Field(
        None, description="Last module/page this session's browser reported via "
        "POST /api/auth/sessions/activity, or null if it never has."
    )
    current_path: str | None = None
    module_updated_at: str | None = None


class ActiveSessionsResponse(BaseModel):
    count: int
    sessions: list[ActiveSessionOut] = Field(default_factory=list)


class ModuleActivityEventOut(BaseModel):
    id: int
    user_id: int
    username: str
    full_name: str
    session_id: int
    session_seq: int = Field(
        description="1, 2, 3... in login order for this specific user account -- "
        "which of that user's sessions did this navigating, so the dashboard can "
        "group the log by user and then by session."
    )
    module: str
    path: str
    visited_at: str | None = None


class ModuleActivityResponse(BaseModel):
    count: int
    events: list[ModuleActivityEventOut] = Field(default_factory=list)


class HistoryEventOut(BaseModel):
    id: int
    user_id: int
    username: str
    full_name: str
    session_seq: int = Field(
        description="1, 2, 3... in login order for this specific user account -- "
        "distinguishes which concurrent login this is when the same credentials "
        "are signed in from more than one place."
    )
    ip_address: str
    user_agent: str
    login_at: str | None = None
    last_seen_at: str | None = None
    logged_out_at: str | None = None
    is_active: bool = Field(
        description="Same predicate as UserStatusOut.is_online/ActiveSessionOut's "
        "listing: open, not expired, seen within AUTH_ACTIVE_WINDOW_SECONDS. A "
        "session can have no logged_out_at yet and still be false here -- it's "
        "open but idle/gone dark, not counted as active anywhere else either."
    )


class HistoryResponse(BaseModel):
    count: int
    events: list[HistoryEventOut] = Field(default_factory=list)


class ChatActivityEventOut(BaseModel):
    id: int
    user_id: int
    username: str
    full_name: str
    session_id: int
    session_seq: int = Field(
        description="1, 2, 3... in login order for this specific user account -- "
        "distinguishes which concurrent login actually asked this, when the same "
        "credentials are signed in from more than one place."
    )
    chatbot: str
    question: str
    asked_at: str | None = None


class ChatActivityResponse(BaseModel):
    count: int
    events: list[ChatActivityEventOut] = Field(default_factory=list)


class ChatUsageSummaryOut(BaseModel):
    chatbot: str
    questions_today: int = Field(description="Questions asked today (database's own now()::date).")
    total_questions: int
    last_asked_at: str | None = None


class ChatUsageSummaryResponse(BaseModel):
    chatbots: list[ChatUsageSummaryOut] = Field(default_factory=list)


class ChatUsageDailyEntryOut(BaseModel):
    date: str
    questions: int


class ChatUsageDailyResponse(BaseModel):
    count: int
    entries: list[ChatUsageDailyEntryOut] = Field(default_factory=list)


class ChatActivityRecordedResponse(BaseModel):
    """Response for POST /api/auth/sessions/chat-activity.

    ``id`` is the new chat_activity row -- ChatbotPanel.jsx holds onto it and
    passes it back to POST .../chat-activity/{id}/complete once the RAG
    pipeline actually responds, so the row stops counting as "live". ``None``
    when nothing was recorded (no open session for this token); the caller
    treats that as a no-op, same as everywhere else this telemetry appears.
    """

    ok: bool = True
    id: int | None = None


class ChatLiveCountOut(BaseModel):
    chatbot: str
    live_count: int


class ChatLiveCountsResponse(BaseModel):
    chatbots: list[ChatLiveCountOut] = Field(default_factory=list)


class ModuleTimeEntryOut(BaseModel):
    """One account's time on one module, on one calendar day -- derived from the
    navigation log by session_store.module_time_breakdown, not stored directly."""

    user_id: int
    username: str
    date: str
    module: str
    minutes: float = Field(description="Minutes spent on this module on this day.")


class ModuleTimeSummaryResponse(BaseModel):
    count: int
    entries: list[ModuleTimeEntryOut] = Field(default_factory=list)
