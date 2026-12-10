"""The compose-run checks: the gate, the Sakthi one-time setup."""
from __future__ import annotations

import pytest

from geoint.ops import gate, sakthi_setup


def _levels(results=None):
    return [(lvl, chk) for lvl, chk, _ in (results if results is not None else gate.RESULTS)]


@pytest.fixture(autouse=True)
def _clean():
    gate.RESULTS.clear()
    yield
    gate.RESULTS.clear()


def test_gate_refuses_an_admin_connection_that_sits_in_env(monkeypatch):
    monkeypatch.setenv("GEOINT_SAT_ADMIN_DSN", "postgresql://admin:x@h:5432/db")
    gate.check_leaks()
    assert ("FAIL", "secrets") in _levels()
    assert "postgresql" not in gate.RESULTS[0][2]                         # never echoes the value


def test_gate_is_quiet_without_an_admin_connection(monkeypatch):
    monkeypatch.delenv("GEOINT_SAT_ADMIN_DSN", raising=False)
    gate.check_leaks()
    assert gate.RESULTS == []


def test_gate_checks_the_key(monkeypatch):
    monkeypatch.setenv("GEOINT_ACCESS_MODE", "enforce")
    monkeypatch.setenv("ACCESS_PEPPER", "short")
    gate.check_secrets()
    assert [r[0] for r in gate.RESULTS] == ["FAIL"]
    gate.RESULTS.clear()
    monkeypatch.setenv("ACCESS_PEPPER", "p" * 40)
    gate.check_secrets()
    assert [r[0] for r in gate.RESULTS] == ["OK"]
    assert "p" * 40 not in " ".join(r[2] for r in gate.RESULTS)
    gate.RESULTS.clear()
    monkeypatch.setenv("ACCESS_ENC_KEY", "anything")                        # an old setting is simply ignored: nothing uses it any more
    gate.check_secrets()
    assert [r[0] for r in gate.RESULTS] == ["OK"]


def test_sakthi_setup_does_nothing_without_a_dsn(monkeypatch, capsys):
    monkeypatch.delenv("GEOINT_SAT_DB_DSN", raising=False)
    assert sakthi_setup.main() == 0
    assert "not set" in capsys.readouterr().out


def test_sakthi_setup_is_a_noop_when_already_set_up(monkeypatch, capsys):
    monkeypatch.setenv("GEOINT_SAT_DB_DSN", "postgresql://geoint_sat:pw@h:5432/db")
    monkeypatch.setattr(sakthi_setup, "ready", lambda dsn: (True, ""))
    monkeypatch.setattr(sakthi_setup, "provision", lambda *a: pytest.fail("must not provision an already prepared database"))
    monkeypatch.setenv("GEOINT_SAT_ADMIN_DSN", "postgresql://admin:x@h:5432/db")
    assert sakthi_setup.main() == 0
    assert "already set up" in capsys.readouterr().out


def test_sakthi_setup_explains_what_to_run_when_not_set_up(monkeypatch, capsys):
    monkeypatch.setenv("GEOINT_SAT_DB_DSN", "postgresql://geoint_sat:pw@h:5432/db")
    monkeypatch.setattr(sakthi_setup, "ready", lambda dsn: (False, "satellite_users: does not exist"))
    monkeypatch.delenv("GEOINT_SAT_ADMIN_DSN", raising=False)
    assert sakthi_setup.main() == 0
    out = capsys.readouterr().out
    assert ".env.admin" in out and "docker compose run --rm sakthi-setup" in out and "pw" not in out


def test_sakthi_setup_provisions_with_the_one_off_connection(monkeypatch, capsys):
    calls = []
    monkeypatch.setenv("GEOINT_SAT_DB_DSN", "postgresql://geoint_sat:pw@h:5432/db")
    state = {"n": 0}
    def fake_ready(dsn):
        state["n"] += 1
        return (state["n"] > 1, "satellite_users: does not exist")
    monkeypatch.setattr(sakthi_setup, "ready", fake_ready)
    monkeypatch.setattr(sakthi_setup, "provision", lambda admin, target: calls.append((admin, target)) or ["created the restricted role"])
    monkeypatch.setenv("GEOINT_SAT_ADMIN_DSN", "postgresql://admin:secret@h:5432/db")
    assert sakthi_setup.main() == 0
    assert len(calls) == 1
    out = capsys.readouterr().out
    assert "verified" in out and "secret" not in out
