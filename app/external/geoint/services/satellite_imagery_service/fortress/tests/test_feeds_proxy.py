"""The administrator pass-through to the ingestion container: shape checks, token kept on the server, plain errors, administrators only."""
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fortress.modules.imagery.feeds.api import policy, routes
from fortress.modules.imagery.feeds.infrastructure import control_client as cc


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("GEOINT_INGEST_CONTROL_URL", "http://ingest:8780")
    monkeypatch.setenv("GEOINT_INGEST_CONTROL_TOKEN", "secret-token")


def mock(handler):
    return httpx.MockTransport(handler)


def test_call_sends_the_token_and_actor_and_never_exposes_the_token(env):
    seen = {}

    def h(req):
        seen.update(auth=req.headers["authorization"], by=req.headers.get("x-requested-by"), path=req.url.path, body=req.content)
        return httpx.Response(202, json={"request_id": 4})
    out = cc.call("POST", "/feeds/osm_sync/run", json={"options": {"quiet": True}}, actor="admin@x", transport=mock(h))
    assert out == {"request_id": 4} and seen["auth"] == "Bearer secret-token" and seen["by"] == "admin@x" and seen["path"] == "/feeds/osm_sync/run"


def test_errors_become_plain_sentences(env):
    with pytest.raises(cc.IngestionRefused) as e:
        cc.call("POST", "/feeds/x/run", transport=mock(lambda r: httpx.Response(422, json={"detail": "unknown option 'zz'"})))
    assert e.value.status == 422 and "zz" in e.value.detail
    with pytest.raises(cc.IngestionUnavailable, match="token"):
        cc.call("GET", "/feeds", transport=mock(lambda r: httpx.Response(401)))
    with pytest.raises(cc.IngestionUnavailable, match="HTTP 500"):
        cc.call("GET", "/feeds", transport=mock(lambda r: httpx.Response(500)))

    def boom(r): raise httpx.ConnectError("no route")
    with pytest.raises(cc.IngestionUnavailable, match="cannot be reached"):
        cc.call("GET", "/feeds", transport=mock(boom))


def test_not_connected_says_so(monkeypatch):
    monkeypatch.delenv("GEOINT_INGEST_CONTROL_URL", raising=False)
    monkeypatch.delenv("GEOINT_INGEST_CONTROL_TOKEN", raising=False)
    app = FastAPI(); app.include_router(routes.router)
    body = TestClient(app).get("/fortress/feeds").json()
    assert body["connected"] is False and body["feeds"] == [] and "not connected" in body["reason"]
    assert TestClient(app).post("/fortress/feeds/osm_sync/run", json={}).status_code == 503


def test_routes_pass_through_validate_names_and_map_status(env, monkeypatch):
    calls = []

    def fake(method, path, **kw):
        calls.append((method, path, kw.get("json"), kw.get("params")))
        if path.endswith("/bad/run"):
            raise cc.IngestionRefused(422, "unknown option")
        if path == "/feeds":
            return {"feeds": [{"feed": "osm_sync"}]}
        return {"ok": True}
    monkeypatch.setattr(cc, "call", fake)
    app = FastAPI(); app.include_router(routes.router)
    c = TestClient(app)
    assert c.get("/fortress/feeds").json() == {"connected": True, "reason": None, "feeds": [{"feed": "osm_sync"}]}
    assert c.post("/fortress/feeds/osm_sync/run", json={"options": {"quiet": True}}).status_code == 202
    assert calls[-1][:3] == ("POST", "/feeds/osm_sync/run", {"options": {"quiet": True}})
    assert c.post("/fortress/feeds/bad/run", json={}).status_code == 422
    assert c.post("/fortress/feeds/osm_sync/run", json={"options": "x"}).status_code == 422
    # a feed name that is not a plain name never reaches the container (no path tricks)
    assert c.post("/fortress/feeds/..%2Fadmin/run", json={}).status_code in (404, 422)
    assert c.post("/fortress/feeds/Bad-Name/run", json={}).status_code == 404
    c.post("/fortress/feeds/osm_sync/backfill?days=3&quiet=false")
    assert calls[-1][1] == "/feeds/osm_sync/backfill" and calls[-1][3] == {"days": 3.0, "quiet": "false"}
    assert c.post("/fortress/feeds/osm_sync/backfill?days=9999").status_code == 422
    for m, path, target in [("get", "/fortress/feeds/requests/7", "/requests/7"), ("post", "/fortress/feeds/requests/7/cancel", "/requests/7/cancel"),
                            ("get", "/fortress/feeds/runs/9", "/runs/9"), ("post", "/fortress/feeds/runs/9/cancel", "/runs/9/cancel"),
                            ("post", "/fortress/feeds/dead-letters/2/retry", "/dead-letters/2/retry"), ("post", "/fortress/feeds/osm_sync/pause", "/feeds/osm_sync/pause"),
                            ("post", "/fortress/feeds/osm_sync/resume", "/feeds/osm_sync/resume")]:
        assert getattr(c, m)(path).status_code in (200, 202) and calls[-1][1] == target
    assert c.get("/fortress/feeds/runs?feed=osm_sync&limit=5").status_code == 200 and calls[-1][3] == {"limit": 5, "feed": "osm_sync"}
    assert c.get("/fortress/feeds/runs?limit=9999").status_code == 422


def test_every_route_has_an_administrator_only_policy():
    pol_all = policy.route_policies()
    pol = {k: v for k, v in pol_all.items() if k[1].startswith("/fortress/feeds")}
    machine = {k: v for k, v in pol_all.items() if k[1].startswith("/internal/v1/")}
    assert len(machine) == 4 and all(v.public for v in machine.values())      # the container's machine routes: public to the guard, token-checked in the handler
    paths = {(m, r.path) for r in routes.router.routes for m in getattr(r, "methods", set()) if m not in ("HEAD", "OPTIONS")}
    assert paths == set(pol), f"policy and routes differ: {sorted(paths ^ set(pol))}"
    for spec in pol.values():
        assert spec.permission == "geoint.scan.run" and set(spec.roles_any) == {"customer_admin", "platform_admin"} and not spec.public
