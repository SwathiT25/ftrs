import pytest

from config import settings


def test_env_overrides_default(monkeypatch):
    monkeypatch.setenv("TMC_SCHEMA", "tmc_alt")
    assert settings.schema_name() == "tmc_alt"


def test_default_schema_is_tmc(monkeypatch):
    monkeypatch.delenv("TMC_SCHEMA", raising=False)
    monkeypatch.setattr(settings, "_FILE_ENV", {})
    assert settings.schema_name() == "tmc"


@pytest.mark.parametrize("bad", ["Tmc", "tmc; DROP", "1tmc", "t-m", "a" * 60, "raw.x"])
def test_invalid_schema_rejected(monkeypatch, bad):
    monkeypatch.setenv("TMC_SCHEMA", bad)
    with pytest.raises(ValueError):
        settings.schema_name()


def test_dsn_has_no_fallback(monkeypatch):
    monkeypatch.delenv("TMC_PG_DSN", raising=False)
    monkeypatch.setattr(settings, "_FILE_ENV", {})
    with pytest.raises(RuntimeError, match="TMC_PG_DSN"):
        settings.resolve_dsn()


def test_cli_dsn_wins(monkeypatch):
    monkeypatch.setenv("TMC_PG_DSN", "postgresql://env")
    assert settings.resolve_dsn("postgresql://cli") == "postgresql://cli"


def test_bool_parsing(monkeypatch):
    monkeypatch.setenv("TMC_OS_VERIFY_TLS", "TRUE")
    assert settings.get_bool("TMC_OS_VERIFY_TLS") is True
    monkeypatch.setenv("TMC_OS_VERIFY_TLS", "false")
    assert settings.get_bool("TMC_OS_VERIFY_TLS", True) is False


def test_no_other_project_env_is_read():
    src = (settings.ROOT / "config" / "settings.py").read_text()
    assert "TM_Data" not in src and "Gdelt" not in src
