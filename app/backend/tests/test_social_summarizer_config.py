"""Social Summarizer config: no hardcoded hosts or credentials, schedulers off unless asked for."""
import pytest

from social_summarizer_backend import main as sms_main
from social_summarizer_backend.services import summarizer_service as svc

_DB_KEYS = ("DB_HOST", "DB_NAME", "DB_USER", "DB_PASSWORD", "DB_PORT")


def test_db_config_has_no_fallback(monkeypatch):
    for key in _DB_KEYS:
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(svc.ConfigError):
        svc.db_config()


def test_db_config_reads_the_environment_at_use(monkeypatch):
    for key in _DB_KEYS:
        monkeypatch.setenv(key, f"v-{key}")
    cfg = svc.db_config()
    assert cfg["host"] == "v-DB_HOST" and cfg["password"] == "v-DB_PASSWORD" and cfg["database"] == "v-DB_NAME"


def test_llm_has_no_fallback_endpoint(monkeypatch):
    monkeypatch.delenv("LLM_BASE", raising=False)
    monkeypatch.setattr(svc, "_client", None)
    with pytest.raises(svc.ConfigError):
        svc._llm()


def test_no_hardcoded_hosts_or_passwords_in_the_package():
    import pathlib, re
    root = pathlib.Path(svc.__file__).resolve().parents[1]
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"\b(?:10|192)\.\d{1,3}\.\d{1,3}\.\d{1,3}\b", text), path
        assert '"social-media"' not in text, path


@pytest.mark.parametrize("value, on", [(None, False), ("", False), ("false", False), ("true", True), ("1", True)])
def test_schedulers_are_off_by_default(monkeypatch, value, on):
    if value is None:
        monkeypatch.delenv("SOCIAL_SUMMARIZER_SCHEDULERS_ENABLED", raising=False)
    else:
        monkeypatch.setenv("SOCIAL_SUMMARIZER_SCHEDULERS_ENABLED", value)
    assert sms_main._schedulers_enabled() is on
