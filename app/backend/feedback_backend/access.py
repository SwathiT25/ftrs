"""Who may use the management screens inside Feedback.

Usernames are stored lower-case (``auth.user_store._normalise_username``).
The match is case-insensitive so a token that still carries the typed form
of the name is accepted too.
"""

from __future__ import annotations

FULL_FEEDBACK_USERNAME = "developer_testing"


def has_full_feedback_access(user: dict | None) -> bool:
    """True only for the one account that may open every Feedback screen."""
    if not user:
        return False
    return (user.get("username") or "").strip().lower() == FULL_FEEDBACK_USERNAME
