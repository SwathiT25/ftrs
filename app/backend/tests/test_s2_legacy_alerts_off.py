"""The old thematic S2 alerts can never fire: not from the poller, not from the manual trigger, and the environment
cannot switch them back on. Offline: any database access fails the test."""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from s2grid_backend import config, main, service  # noqa: E402


@pytest.fixture(autouse=True)
def _no_database(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("a legacy alert path touched the database")

    monkeypatch.setattr(service.psycopg, "connect", boom)
    monkeypatch.setattr(service, "write_q", boom)
    monkeypatch.setattr(service, "q", boom)


def test_the_switch_is_a_constant_and_is_off():
    assert config.LEGACY_THEMATIC_ALERTS_ENABLED is False
    assert config.legacy_alerts_enabled() is False


@pytest.mark.parametrize("value", ["true", "1", "yes", "TRUE", "on"])
def test_no_environment_value_turns_it_back_on(monkeypatch, value):
    for name in ("S2_ALERTS_ENABLED", "LEGACY_THEMATIC_ALERTS_ENABLED", "S2_LEGACY_ALERTS"):
        monkeypatch.setenv(name, value)
    assert config.legacy_alerts_enabled() is False


def test_the_poller_loop_returns_at_once_without_touching_anything():
    assert service.poller_loop(interval=0) is None            # would loop forever, and hit the database, if it ran


def test_a_tick_evaluates_and_sends_nothing():
    assert service.check_all_rules() is None                   # no advisory lock taken, no rule read


def test_the_manual_trigger_fires_nothing():
    out = service.api_alert_test({"id": 1})
    assert "error" in out and "taxonomy" in out["error"].lower()


def test_a_legacy_rule_cannot_be_created():
    out = service.api_alert_rules_post({"name": "x", "user_id": 1, "countries": ["IN"]})
    assert "error" in out and "taxonomy" in out["error"].lower()


def test_startup_does_not_start_the_poller_thread(monkeypatch):
    started = []

    class _Thread:
        def __init__(self, target=None, daemon=None, **k):
            self.target = target

        def start(self):
            started.append(self.target)

    monkeypatch.setenv("S2_PG_DSN", "host=x dbname=gdelt")
    monkeypatch.setenv("S2_ALERTS_ENABLED", "true")           # even with the old flag on
    monkeypatch.setattr(main.threading, "Thread", _Thread)
    monkeypatch.setattr(service, "ensure_alerts_schema", lambda: None)
    monkeypatch.setattr(service, "load_taxonomy", lambda: None)
    monkeypatch.setattr(main.config, "s2_source", lambda: "thematic")     # so no v4.1 threads either
    import asyncio

    async def run():
        async with main.lifespan(None):
            pass

    asyncio.run(run())
    assert service.poller_loop not in started
    assert service.warm_series_loop not in started            # the thematic series warmer is gone (v41 serves /api/s2/series)
    assert started == []                                      # no legacy background thread at all
