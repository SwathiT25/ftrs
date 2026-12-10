"""Unit tests for platform configuration settings."""

import os
from geoint.platform.config import Settings, get_settings


def test_settings_default_values():
    settings = Settings()
    assert settings.service_name == "geoint"
    assert settings.service_slug == "satellite"
    assert settings.api_prefix == "/api/v1/satellite"


def test_settings_singleton():
    s1 = get_settings()
    s2 = get_settings()
    assert s1 is s2
