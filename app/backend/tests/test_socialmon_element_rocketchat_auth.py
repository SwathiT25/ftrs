"""Element / Rocket.Chat routes of socialmon_backend require sign-in unless explicitly switched off.

They create, edit, delete and toggle the monitored rooms and channels; they used to be open by default."""

import importlib

import pytest
from fastapi.testclient import TestClient


def _app(monkeypatch, **env):
    for key in ("ELEMENT_REQUIRE_AUTH", "ROCKETCHAT_REQUIRE_AUTH"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    # socialmon's own login lookup needs DB settings to exist; an anonymous request is refused before any connection.
    monkeypatch.setenv("DB_USER", "test")
    monkeypatch.setenv("DB_PASSWORD", "test")
    monkeypatch.setenv("DB_HOST", "127.0.0.1")
    import socialmon_backend.main as main
    return importlib.reload(main)


@pytest.mark.parametrize("value, expected", [(None, True), ("true", True), ("TRUE", True), ("false", False), ("False", False)])
def test_switch_defaults_on(monkeypatch, value, expected):
    env = {} if value is None else {"ELEMENT_REQUIRE_AUTH": value, "ROCKETCHAT_REQUIRE_AUTH": value}
    main = _app(monkeypatch, **env)
    assert main.ELEMENT_REQUIRE_AUTH is expected and main.ROCKETCHAT_REQUIRE_AUTH is expected
    assert bool(main.ELEMENT_DEPS) is expected and bool(main.ROCKETCHAT_DEPS) is expected


@pytest.mark.parametrize("method, path", [
    ("post", "/api/platforms/element/rooms"),
    ("delete", "/api/platforms/element/rooms/1"),
    ("post", "/api/platforms/rocket-chat/channels"),
    ("delete", "/api/platforms/rocket-chat/channels/1"),
])
def test_anonymous_mutation_is_refused_by_default(monkeypatch, method, path):
    main = _app(monkeypatch)
    client = TestClient(main.app)
    response = getattr(client, method)(path, **({"json": {}} if method == "post" else {}))
    assert response.status_code in (401, 403), (path, response.status_code, response.text[:200])
