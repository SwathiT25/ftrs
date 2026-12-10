"""The Social Media pages added in PR #23 must check the Social Media (social-monitor) module permission on the server.

Post Viewer, Entity Tracking and Social Analytics were mounted with sign-in only, so an account an admin had denied the
module could still read them through the API; every other platform's routes carry require_module_access.
"""
import pytest
from fastapi.testclient import TestClient

from socialmon_backend import dependencies as deps
from socialmon_backend.main import app

PATHS = ["/api/post-viewer/platforms", "/post-viewer/platforms", "/api/entity-tracking/taxonomy", "/api/entities/taxonomy",
         "/entity-tracking/taxonomy", "/api/social-analytics/trending", "/social-analytics/trending", "/api/signal/trending"]


@pytest.fixture
def as_user():
    def use(user):
        app.dependency_overrides[deps.get_current_user] = lambda: user
        return TestClient(app, raise_server_exceptions=False)
    yield use
    app.dependency_overrides.clear()


@pytest.mark.parametrize("path", PATHS)
def test_account_without_the_module_is_refused(as_user, path):
    client = as_user({"id": 9, "role": "user", "allowed_modules": ["news-media"]})
    assert client.get(path).status_code == 403


@pytest.mark.parametrize("path", PATHS)
def test_admin_is_not_refused_by_the_module_check(as_user, path):
    client = as_user({"id": 1, "role": "admin", "allowed_modules": None})
    assert client.get(path).status_code != 403        # may still fail later for want of a database in this offline suite
