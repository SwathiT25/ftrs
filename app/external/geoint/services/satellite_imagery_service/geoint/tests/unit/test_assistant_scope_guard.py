"""A region-limited account never gets a model call (or data) for a sector it is not assigned to."""
from __future__ import annotations

import pytest

from geoint import sdk
from geoint.modules.assistant.application.scoped_data import out_of_scope_reply
from geoint.sdk import ModuleManifest, scope


class Backend:
    ROWS = {1: "Galwan Valley", 2: "Amo Chu Western Bhutan", 3: "Chuti Chang La_1", 4: "Chuti Chang La_2", 5: "Gangtok"}

    def locations(self, source):
        return [{"location_id": i, "location_name": n} for i, n in self.ROWS.items()] if source == "historical" else []


@pytest.fixture(autouse=True)
def runtime():
    sdk.set_current(sdk.CustomerRuntime(manifest=ModuleManifest(id="t", display_name="T", version="1", requires_sdk=">=1.0,<2", mosaic_backend=Backend())))
    yield
    sdk.reset()


def as_user(*ids):
    return scope.set_scope(scope.Scope(actor="user:x", locations=frozenset(ids), enforcing=True, user_id="u"))


def test_admins_are_never_blocked():
    assert out_of_scope_reply("What happened at Gangtok?") is None


def test_another_sector_gets_the_same_plain_refusal_naming_the_assigned_ones():
    tok = as_user(1)
    try:
        for q in ("What is the latest imagery date for Amo Chu Western Bhutan?", "compare gangtok and galwan valley", "any change at AMO CHU WESTERN BHUTAN last month?"):
            r = out_of_scope_reply(q)
            assert r and "Galwan Valley" in r and "Gangtok" not in r and "Amo Chu" not in r, (q, r)
    finally:
        scope.reset_scope(tok)


def test_questions_about_assigned_sectors_or_general_ones_pass_through():
    tok = as_user(1, 3)
    try:
        assert out_of_scope_reply("What changed at Galwan Valley in 2026?") is None
        assert out_of_scope_reply("What does NDVI stand for?") is None
        assert out_of_scope_reply("Show me Chuti Chang La_1") is None
        assert out_of_scope_reply("Show me Chuti Chang La") is None          # a prefix of an assigned sector's name is fine
    finally:
        scope.reset_scope(tok)


def test_a_user_with_no_sectors_is_told_to_ask_an_admin():
    tok = as_user()
    try:
        assert "ask an administrator" in out_of_scope_reply("tell me about Gangtok").lower()
    finally:
        scope.reset_scope(tok)


def test_region_limited_accounts_never_receive_server_folders():
    from geoint.modules.assistant.api import routes as assistant_api

    cd = assistant_api.ChangeDetectionDetails(images=assistant_api.ImagePaths(mask="/app/outputs/abc/change/x_mask.png", overlay="/app/outputs/abc/change/x_overlay.png"))
    tok = as_user(1)
    try:
        hidden = assistant_api._hide_server_paths(cd.model_copy(deep=True))
        assert hidden.images.mask == "x_mask.png" and "/" not in (hidden.images.overlay or "")
    finally:
        scope.reset_scope(tok)
    assert assistant_api._hide_server_paths(cd.model_copy(deep=True)).images.mask.startswith("/app/outputs")      # admins unchanged


def test_a_streamed_question_runs_with_the_callers_region_scope():
    """The streaming worker thread must inherit the request's scope (a plain thread starts without it, which let a region-limited account
    get answers about sectors it was not given)."""
    import asyncio

    from geoint.modules.assistant.api import routes as api
    from geoint.sdk import scope as _scope

    seen: dict = {}

    class FakePipeline:
        def run(self, query, **kwargs):
            seen["visible"] = _scope.visible_locations()
            return {"flow": "general", "answer": "ok"}

    original = api._get_pipeline
    api._get_pipeline = lambda: FakePipeline()
    token = _scope.set_scope(_scope.Scope(actor="user:a@example.org", locations=frozenset({1, 2})))
    try:
        response = api._stream("what changed?", "hybrid", None)

        async def drain():
            return [chunk async for chunk in response.body_iterator]

        asyncio.run(drain())
    finally:
        _scope.reset_scope(token)
        api._get_pipeline = original
    assert seen["visible"] == frozenset({1, 2})
