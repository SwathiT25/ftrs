"""S2 alert switches: a bad schema name turns v4.1 alerts off (instead of mounting routes that 500), and startup says
which pollers run and warns about the combinations that have silently misbehaved before."""

import logging
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from s2grid_backend import config, main  # noqa: E402


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("S2_ALERTS_V41", "S2_ALERTS_V41_SCHEMA", "S2_ALERTS_ENABLED", "S2_SOURCE", "S2_ALERTS_V41_EMAIL", "S2_DAY_TZ"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("S2_PG_DSN", "host=x dbname=gdelt")
    monkeypatch.setattr(config, "_bad_schema_logged", False)


def test_v41_alerts_on_with_the_default_schema(monkeypatch):
    monkeypatch.setenv("S2_ALERTS_V41", "true")
    assert config.alerts_v41_enabled() is True


@pytest.mark.parametrize("schema", ["alerts", "public", "Bad-Name", "1abc"])
def test_a_bad_schema_name_switches_v41_alerts_off(monkeypatch, caplog, schema):
    monkeypatch.setenv("S2_ALERTS_V41", "true")
    monkeypatch.setenv("S2_ALERTS_V41_SCHEMA", schema)
    with caplog.at_level(logging.ERROR, logger="backend.s2grid.config"):
        assert config.alerts_v41_enabled() is False
        assert config.alerts_v41_enabled() is False       # logged once, not on every meta call
    assert sum("v41 alerts are OFF" in r.getMessage() for r in caplog.records) == 1


def test_flag_off_or_no_dsn_stays_off(monkeypatch):
    assert config.alerts_v41_enabled() is False
    monkeypatch.setenv("S2_ALERTS_V41", "true")
    monkeypatch.delenv("S2_PG_DSN")
    assert config.alerts_v41_enabled() is False


def test_a_stale_thematic_source_setting_is_served_as_v41_with_one_warning(monkeypatch, caplog):
    """S2_SOURCE=thematic is retired (its schemas are dropped): the v4.1 source is served and the log says so."""
    monkeypatch.setattr(config, "_retired_source_logged", False)
    monkeypatch.setenv("S2_SOURCE", "thematic")
    monkeypatch.setenv("S2_ALERTS_V41", "true")
    with caplog.at_level(logging.INFO, logger="backend.s2grid_main"):
        main._log_effective_config()
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "source=v41" in text and "day_tz=Asia/Kolkata" in text and "v41_alerts=True" in text
    assert [r for r in caplog.records if r.levelno == logging.WARNING and "retired" in r.getMessage()]


def test_the_legacy_poller_never_counts_as_running_even_with_the_old_flag_on(monkeypatch, caplog):
    monkeypatch.setenv("S2_SOURCE", "v41")
    monkeypatch.setenv("S2_ALERTS_V41", "true")
    monkeypatch.setenv("S2_ALERTS_ENABLED", "true")          # the old flag cannot bring the thematic alerts back
    with caplog.at_level(logging.INFO, logger="backend.s2grid_main"):
        main._log_effective_config()
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "legacy_alerts=False" in text and "v41_alerts=True" in text
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_startup_is_quiet_for_the_intended_setup(monkeypatch, caplog):
    monkeypatch.setenv("S2_SOURCE", "v41")
    monkeypatch.setenv("S2_ALERTS_V41", "true")
    monkeypatch.setenv("S2_ALERTS_ENABLED", "false")
    with caplog.at_level(logging.INFO, logger="backend.s2grid_main"):
        main._log_effective_config()
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert "v41_alerts=True" in " ".join(r.getMessage() for r in caplog.records)
