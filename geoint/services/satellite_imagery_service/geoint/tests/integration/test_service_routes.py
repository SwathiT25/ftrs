"""Integration test verifying complete OpenAPI routes coverage."""

from geoint.main import app


def test_openapi_route_count():
    schema = app.openapi()
    paths = schema.get("paths", {})
    # The unified API exposes the current unified route set.
    # Keep a floor to catch accidental router loss without making the test brittle.
    assert len(paths) >= 160, f"Expected at least 160 active paths, got {len(paths)}"


def test_core_subrouters_mounted():
    schema = app.openapi()
    paths = set(schema.get("paths", {}).keys())

    expected_endpoints = [
        "/health",
        "/api/v1/health",
        "/api/v1/satellite/mosaics/locations",
        "/api/v1/satellite/alerts/list",
        "/api/v1/satellite/changedetect/status",
        "/api/v1/satellite/trend/locations",
        "/api/v1/satellite/query",
        "/query",
        "/mosaics/locations",
    ]

    for ep in expected_endpoints:
        assert ep in paths, f"Missing expected endpoint: {ep}"
