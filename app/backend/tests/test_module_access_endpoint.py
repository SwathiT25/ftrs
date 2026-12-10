"""GET /api/auth/module-access/{key}: what nginx's auth_request asks before proxying /api/factcheck/ (no database)."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from auth.deps import get_current_user
from news_backend.routers import auth as auth_router


def _client(monkeypatch, user, allowed):
    monkeypatch.setattr(auth_router.user_store, "get_user_allowed_modules", lambda uid, role: list(allowed))
    app = FastAPI()
    app.include_router(auth_router.router)
    if user is not None:
        app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app)


USER = {"id": 7, "username": "analyst", "role": "user"}


def test_user_with_the_module_is_allowed(monkeypatch):
    r = _client(monkeypatch, USER, ["propaganda-detection"]).get("/api/auth/module-access/propaganda-detection")
    assert r.status_code == 204


def test_user_without_the_module_is_refused(monkeypatch):
    r = _client(monkeypatch, USER, ["news-media"]).get("/api/auth/module-access/propaganda-detection")
    assert r.status_code == 403


def test_admin_is_always_allowed(monkeypatch):
    r = _client(monkeypatch, {**USER, "role": "admin"}, []).get("/api/auth/module-access/propaganda-detection")
    assert r.status_code == 204


def test_unknown_module_is_404(monkeypatch):
    r = _client(monkeypatch, USER, ["propaganda-detection"]).get("/api/auth/module-access/not-a-module")
    assert r.status_code == 404


def test_failed_sign_in_is_passed_through(monkeypatch):
    """The endpoint sits behind the platform's own sign-in dependency: whatever it refuses with (401) reaches nginx as is."""
    from fastapi import HTTPException

    def refuse():
        raise HTTPException(status_code=401, detail="Not authenticated")

    client = _client(monkeypatch, None, [])
    client.app.dependency_overrides[get_current_user] = refuse
    assert client.get("/api/auth/module-access/propaganda-detection").status_code == 401
