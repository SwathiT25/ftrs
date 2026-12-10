import pytest

from geoint.platform.prod_guard import UnsafeConfiguration, enforce, find_problems

GOOD = {
    "APP_ENV": "production", "GEOINT_ACCESS_MODE": "enforce", "GEOINT_CUSTOMER": "Fortress_SICD",
    "GEOINT_CONVERSION_ROOTS": "/data/workspace", "GEOINT_SSO_MODE": "production", "GEOINT_SSO_CLIENT_SECRET": "s" * 40,
    "GEOINT_ACCESS_ALLOWED_ORIGINS": "http://a:8096",
}


def test_safe_production_config_starts():
    assert find_problems(GOOD)[0] == []
    enforce(GOOD)


@pytest.mark.parametrize("change", [
    {"AUTH_ENFORCED": "false"}, {"MEDIA_DEV_BEARER_TOKEN": "x"}, {"GEOINT_ACCESS_MODE": "off"}, {"GEOINT_ACCESS_MODE": "shadow"},
    {"GEOINT_CUSTOMER": ""}, {"GEOINT_CONVERSION_ROOTS": ""}, {"GEOINT_CONVERSION_ROOTS": "/"},
    {"GEOINT_SSO_CLIENT_SECRET": ""}, {"GEOINT_SSO_CLIENT_SECRET": "short"}, {"GEOINT_SSO_MODE": "development"},
    {"GEOINT_ACCESS_ALLOWED_ORIGINS": ""},
])
def test_unsafe_value_refuses_to_start_in_production(change):
    with pytest.raises(UnsafeConfiguration):
        enforce({**GOOD, **change})


def test_non_production_only_warns():
    enforce({**GOOD, "APP_ENV": "dev", "GEOINT_ACCESS_MODE": "off"})


def test_effective_mode_from_access_json_is_checked():
    with pytest.raises(UnsafeConfiguration):
        enforce({k: v for k, v in GOOD.items() if k != "GEOINT_ACCESS_MODE"}, effective_access_mode="off")
