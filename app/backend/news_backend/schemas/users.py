"""Pydantic request/response models for /api/users."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

# Kept in sync with auth/security.py and the ck_app_users_role CHECK
# constraint. Declaring them as a Literal gives a free 422 on a bad role and
# renders the choice as an enum in /docs.
MIN_PASSWORD_CHARS = 8
MAX_PASSWORD_CHARS = 128


class UserOut(BaseModel):
    """A user account as returned to clients. Never carries a password."""

    id: int
    username: str
    full_name: str
    email: str
    phone: str = ""
    role: Literal["admin", "user"]
    is_active: bool
    created_at: str
    updated_at: str
    allowed_modules: list[str] = Field(default_factory=list)


class UserListResponse(BaseModel):
    count: int
    users: list[UserOut] = Field(default_factory=list)


class CreateUserRequest(BaseModel):
    username: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="Unique login name; stored lower-cased, no spaces",
    )
    password: str = Field(
        ...,
        min_length=MIN_PASSWORD_CHARS,
        max_length=MAX_PASSWORD_CHARS,
        description="Initial password; stored only as a PBKDF2 hash",
    )
    role: Literal["admin", "user"] = Field(
        "user",
        description="'admin' grants user management; 'user' grants everything else",
    )
    full_name: str = Field("", max_length=200, description="Display name")
    email: str = Field(
        ...,
        min_length=1,
        max_length=255,
        description=(
            "Contact address; not used for login. Required so the account is usable "
            "immediately as an alert/report recipient on the S2 Grid and Report "
            "Generator pages, both of which read this list."
        ),
    )
    phone: str = Field("", max_length=50, description="Contact number, e.g. for SMS alerts")


class UpdateUserRequest(BaseModel):
    """Partial update. Omitted fields are left unchanged."""

    full_name: str | None = Field(None, max_length=200)
    email: str | None = Field(None, max_length=255)
    phone: str | None = Field(None, max_length=50)
    role: Literal["admin", "user"] | None = Field(
        None, description="Changing this takes effect on the user's next request"
    )
    is_active: bool | None = Field(
        None, description="Setting false locks the account out on its next request"
    )


class ResetPasswordRequest(BaseModel):
    new_password: str = Field(
        ..., min_length=MIN_PASSWORD_CHARS, max_length=MAX_PASSWORD_CHARS
    )


class UserDeleteResponse(BaseModel):
    id: int
    deleted: bool


class SimpleOkResponse(BaseModel):
    ok: bool
    detail: str
