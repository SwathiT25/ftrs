"""Offline forgot-password privacy parity test; email delivery is mocked."""

import asyncio

from news_backend.routers import auth as auth_router
from news_backend.schemas.auth import ForgotPasswordRequest


def test_known_unknown_and_inactive_emails_have_identical_public_response(monkeypatch):
    sent = []

    class FakeUserStore:
        def get_by_email(self, email):
            return {
                "known@example.test": {"id": 7, "email": email, "is_active": True},
                "inactive@example.test": {"id": 8, "email": email, "is_active": False},
            }.get(email)

        def create_password_reset_otp(self, user_id):
            assert user_id == 7
            return "123456"

    async def offline_to_thread(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr(auth_router, "require_auth_ready", lambda: None)
    monkeypatch.setattr(auth_router, "user_store", FakeUserStore())
    monkeypatch.setattr(auth_router.asyncio, "to_thread", offline_to_thread)
    monkeypatch.setattr(auth_router, "send_otp_email", lambda **kwargs: sent.append(kwargs))

    async def request(email):
        return await auth_router.forgot_password(ForgotPasswordRequest(email=email))

    known = asyncio.run(request("known@example.test"))
    unknown = asyncio.run(request("unknown@example.test"))
    inactive = asyncio.run(request("inactive@example.test"))

    assert known.model_dump() == unknown.model_dump() == inactive.model_dump()
    assert sent == [{"to_email": "known@example.test", "otp": "123456", "ttl_minutes": auth_router.OTP_TTL_MINUTES}]
