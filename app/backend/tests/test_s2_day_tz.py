"""S2 cuts its calendar days in S2_DAY_TZ (default Asia/Kolkata): the zone is validated and reaches both read paths.

Offline: the connection call is replaced by a recorder, so nothing touches Postgres.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from s2grid_backend import config, service, service_v41 as v  # noqa: E402


def test_default_is_ist(monkeypatch):
    monkeypatch.delenv("S2_DAY_TZ", raising=False)
    assert config.s2_day_tz() == "Asia/Kolkata"
    monkeypatch.setenv("S2_DAY_TZ", "   ")
    assert config.s2_day_tz() == "Asia/Kolkata"


def test_explicit_zone_is_used(monkeypatch):
    monkeypatch.setenv("S2_DAY_TZ", "UTC")
    assert config.s2_day_tz() == "UTC"
    monkeypatch.setenv("S2_DAY_TZ", "America/Argentina/Buenos_Aires")
    assert config.s2_day_tz() == "America/Argentina/Buenos_Aires"


@pytest.mark.parametrize("bad", ["Mars/Olympus", "IST5", "Asia/Kolkata -c statement_timeout=0", "a b", "../etc", "UTC+5:30"])
def test_a_bad_zone_falls_back_to_ist_and_never_raises(monkeypatch, caplog, bad):
    monkeypatch.setattr(config, "_bad_day_tz_logged", set())
    monkeypatch.setenv("S2_DAY_TZ", bad)
    with caplog.at_level("ERROR", logger="backend.s2grid.config"):
        assert config.s2_day_tz() == "Asia/Kolkata"
        assert config.s2_day_tz() == "Asia/Kolkata"            # logged once per bad value, not on every query
    assert sum("not a valid IANA time zone" in r.getMessage() for r in caplog.records) == 1


def test_a_bad_zone_cannot_stop_the_s2_startup(monkeypatch):
    """The first thing the S2 lifespan does is describe the config; a platform-wide boot failure must not hang on it."""
    import asyncio
    from s2grid_backend import main
    monkeypatch.setenv("S2_DAY_TZ", "IST")
    monkeypatch.setattr(config, "_bad_day_tz_logged", set())
    monkeypatch.setattr(main.service, "load_taxonomy", lambda: None)
    monkeypatch.delenv("S2_PG_DSN", raising=False)

    async def run():
        async with main.lifespan(None):
            pass

    asyncio.run(run())                                           # must not raise


def test_a_failure_while_describing_the_config_is_contained(monkeypatch):
    import asyncio
    from s2grid_backend import main
    monkeypatch.setattr(main, "_log_effective_config", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(main.service, "load_taxonomy", lambda: None)
    monkeypatch.delenv("S2_PG_DSN", raising=False)

    async def run():
        async with main.lifespan(None):
            pass

    asyncio.run(run())


class _Stop(Exception):
    pass


def _record_connect(monkeypatch, module):
    seen = {}

    def fake_connect(dsn, **kw):
        seen.update(kw)
        raise _Stop()

    monkeypatch.setattr(module.psycopg, "connect", fake_connect)
    return seen


def test_legacy_reader_sets_the_session_zone(monkeypatch):
    monkeypatch.setenv("S2_DAY_TZ", "Asia/Kolkata")
    monkeypatch.setattr(service, "_dsn", lambda: "host=x")
    seen = _record_connect(monkeypatch, service)
    with pytest.raises(_Stop):
        service.q("select 1")
    assert "TimeZone=Asia/Kolkata" in seen["options"]


def test_v41_reader_sets_the_session_zone_and_keeps_its_limits(monkeypatch):
    monkeypatch.setenv("S2_DAY_TZ", "Asia/Kolkata")
    monkeypatch.setattr(v, "_dsn", lambda: "host=x")
    seen = _record_connect(monkeypatch, v)
    with pytest.raises(_Stop):
        v.q_v41("select 1")
    assert "TimeZone=Asia/Kolkata" in seen["options"]
    assert "statement_timeout=20000" in seen["options"] and "lock_timeout=3000" in seen["options"]


def test_alert_write_connection_stays_on_utc(monkeypatch):
    monkeypatch.setattr(service, "_dsn", lambda: "host=x")
    seen = _record_connect(monkeypatch, v)
    with pytest.raises(_Stop):
        v._new_alert_conn()
    assert "TimeZone=UTC" in seen["options"]
