"""Pydantic request/response models for /api/auth."""

from __future__ import annotations

from pydantic import BaseModel, Field

from .users import MAX_PASSWORD_CHARS, MIN_PASSWORD_CHARS, UserOut


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    # No min_length here: an existing account may predate a change to the
    # strength rules, and rejecting a short password at the schema layer would
    # also leak that the rules exist before the credentials are even checked.
    password: str = Field(..., min_length=1, max_length=MAX_PASSWORD_CHARS)


class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=MIN_PASSWORD_CHARS, max_length=MAX_PASSWORD_CHARS)
    full_name: str = Field("", max_length=200)
    phone: str = Field("", max_length=20)


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int = Field(..., description="Token lifetime in seconds")
    user: UserOut
    log_id: int | None = None


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=MAX_PASSWORD_CHARS)
    new_password: str = Field(
        ..., min_length=MIN_PASSWORD_CHARS, max_length=MAX_PASSWORD_CHARS
    )


class ForgotPasswordRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=255)


class ForgotPasswordResponse(BaseModel):
    ok: bool
    detail: str


class ResetPasswordRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=255)
    otp: str = Field(..., pattern=r"^\d{6}$")
    new_password: str = Field(
        ..., min_length=MIN_PASSWORD_CHARS, max_length=MAX_PASSWORD_CHARS
    )


class RecordActivityRequest(BaseModel):
    """Self-reported "I just navigated here" ping from the frontend router.

    Any authenticated account may call this for its own session -- it is not
    admin-gated, unlike the rest of /api/auth/sessions/* -- since every
    analyst's browser reports its own navigation, not just admins'.
    """

    module: str = Field(..., min_length=1, max_length=200)
    path: str = Field("", max_length=500)


class RecordChatActivityRequest(BaseModel):
    """Self-reported "I just asked this chatbot a question" ping, fired by
    ChatbotPanel.jsx right after a successful send.

    Same not-admin-gated reasoning as RecordActivityRequest above -- every
    analyst reports their own chat usage, not just admins'. ``question`` is
    capped generously (not to the UI's own input limit, if any) since this is
    telemetry, not a security boundary, and truncating it would just make the
    live-user-tracking dashboard's feed misleading.
    """

    chatbot: str = Field(..., min_length=1, max_length=200)
    question: str = Field(..., min_length=1, max_length=4000)
