"""Runtime-only LAADS bearer-token handling."""

from __future__ import annotations

import os
from dataclasses import dataclass


def mask_token(token: str | None) -> str:
    if not token:
        return "<missing>"
    if len(token) <= 8:
        return "<set>"
    return f"{token[:4]}…{token[-4:]}"


@dataclass
class RuntimeToken:
    """Token holder that is never serialized or returned by an API."""

    value: str

    @classmethod
    def from_environment(cls) -> "RuntimeToken | None":
        value = os.environ.get("LAADS_TOKEN", "").strip()
        return cls(value) if value else None

    @property
    def masked(self) -> str:
        return mask_token(self.value)


def authorization_headers(token: RuntimeToken) -> dict[str, str]:
    if not token.value:
        raise ValueError("LAADS_TOKEN is empty")
    return {"Authorization": f"Bearer {token.value}"}
