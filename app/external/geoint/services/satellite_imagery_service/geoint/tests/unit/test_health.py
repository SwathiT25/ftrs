"""Unit test for service health endpoints."""

from starlette.testclient import TestClient
from geoint.main import app

client = TestClient(app, raise_server_exceptions=False)


def test_health_root():
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data.get("status") == "ok"


def test_health_v1():
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    data = response.json()
    assert data.get("status") == "ok"
