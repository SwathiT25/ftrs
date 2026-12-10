"""The scan control path cancels its own HTTP wait without calling change detection."""
from __future__ import annotations

import asyncio

import pytest

from geoint.modules.assistant.application import live_change_detection as live
from geoint.modules.assistant.infrastructure.live_config import ChangeDetectionConfig


def test_controlled_change_detection_request_is_cancelled_promptly(monkeypatch):
    state = {"cancelled": False}

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def post(self, *_args, **_kwargs):
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                state["cancelled"] = True
                raise

    monkeypatch.setattr(live.httpx, "AsyncClient", lambda **_kwargs: FakeClient())
    config = ChangeDetectionConfig(service_url="http://change.test/predict", output_dir="/tmp", request_timeout_s=60)
    actions = iter([None, "cancel"])

    with pytest.raises(live.ChangeDetectionCancelled):
        live.call_change_detection(
            config,
            "/before.png",
            "/after.png",
            "/tmp/out",
            control_action=lambda: next(actions, "cancel"),
        )

    assert state["cancelled"] is True
