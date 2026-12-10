"""The Daily Digest is switched off in every app that mounts its router (the ADS-B app mounts a copy of it too)."""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
except Exception:                                                      # pragma: no cover
    TestClient = None

from summarizer_backend.routers import digest  # noqa: E402

pytestmark = pytest.mark.skipif(TestClient is None, reason="fastapi test client not available")

PREFIX = "/api/summarizer/digest"
ROUTES = [("GET", "/status"), ("GET", "/settings"), ("GET", "/history"), ("GET", "/filters"),
          ("PUT", "/settings"), ("POST", "/run-now"), ("POST", "/enabled"), ("DELETE", "/history/abc")]


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(digest.router)
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("method,path", ROUTES)
def test_every_digest_route_is_404_even_without_a_token(client, method, path):
    r = client.request(method, PREFIX + path, json={} if method in {"PUT", "POST"} else None)
    assert r.status_code == 404, (method, path, r.status_code, r.text[:120])


def test_the_scheduler_and_router_are_not_started_by_the_summarizer_app():
    src = open(os.path.join(os.path.dirname(__file__), "..", "summarizer_backend", "main.py")).read()
    live = [ln for ln in src.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    assert not any("digest_scheduler" in ln or "digest.router" in ln or "import digest" in ln for ln in live)
