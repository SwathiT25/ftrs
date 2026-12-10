"""access.json validation: strict, typed, and free of secrets."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from geoint.access.errors import ConfigurationError
from geoint.access.settings import parse_access_settings


def test_packaged_default_is_valid_and_enforcing():
    import fortress._config as cfg
    s = parse_access_settings(cfg.access_settings())
    assert s.mode == "enforce" and s.protect_core_gis is True      # the shipped default asks for a sign-in


def test_defaults_when_empty():
    s = parse_access_settings({})
    assert s.mode == "off" and s.password.min_length == 12 and s.lockout.max_failures == 5 and s.session.idle_hours == 12


def test_mode_override():
    assert parse_access_settings({"mode": "off"}, mode_override="enforce").mode == "enforce"
    with pytest.raises(ConfigurationError):
        parse_access_settings({}, mode_override="loud")


@pytest.mark.parametrize("bad,match", [
    ({"nonsense": 1}, "unknown key"),
    ({"password": {"min_length": 4}}, "between"),
    ({"password": {"min_length": "12"}}, "number"),
    ({"password": {"typo_field": 1}}, "unknown key"),
    ({"lockout": {"max_failures": 1}}, "between"),
    ({"session": {"idle_hours": 1000}}, "between"),
    ({"session": {"idle_hours": 200, "absolute_days": 1}}, "cannot exceed"),
    ({"store": {"engine": "mysql"}}, "sqlite"),
    ({"store": {"path": "/etc/passwd"}}, "relative"),
    ({"store": {"path": "../outside.db"}}, "relative"),
    ({"ip_allowlist": ["not-a-cidr"]}, "CIDR"),
    ({"protect_core_gis": "yes"}, "true/false"),
    ({"origin_check": "maybe"}, "one of"),
    ({"admin_password": "x"}, "secret-looking"),
    ({"password": {"api_key": "x"}}, "secret-looking"),
])
def test_invalid_settings_are_rejected_precisely(bad, match):
    with pytest.raises(ConfigurationError, match=match):
        parse_access_settings(bad)


def test_valid_full_settings():
    s = parse_access_settings({
        "mode": "shadow", "protect_core_gis": False, "store": {"engine": "postgres", "path": "access/x.sqlite"},
        "password": {"min_length": 16, "history": 10, "max_age_days": 90}, "lockout": {"max_failures": 3, "window_minutes": 5},
        "session": {"idle_hours": 1, "absolute_days": 1, "max_concurrent": 2, "bind_ip_subnet": True},
        "ip_allowlist": ["10.0.0.0/8", "192.0.2.1/32"],
        "two_person_admin_grants": True, "origin_check": "enforce", "locked": ["protect_core_gis"],
    })
    assert s.mode == "shadow" and s.store.engine == "postgres" and s.password.min_length == 16 and s.session.max_concurrent == 2
    assert s.ip_allowlist == ("10.0.0.0/8", "192.0.2.1/32") and not s.enforcing


def test_an_old_settings_file_with_an_mfa_block_is_accepted_and_ignored():
    """Two-step sign-in was removed; a settings file written before that still loads."""
    s = parse_access_settings({"mode": "enforce", "mfa": {"mode": "required", "required_roles": ["customer_admin"]}})
    assert s.mode == "enforce" and not hasattr(s, "mfa")
