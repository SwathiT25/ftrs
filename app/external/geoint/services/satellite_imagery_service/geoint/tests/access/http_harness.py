"""Builds a small FastAPI app wired exactly like production (real engine, guard, policy table, access routes)
with stub handlers at every policy path, so authorization behaviour can be tested deterministically."""
from __future__ import annotations

import copy
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from geoint import sdk
from geoint.access.bootstrap import AccessEngine, build_access_engine
from geoint.platform.guards import install_guards
from geoint.platform.modules_loader import load_customer_runtime

PEPPER = "p" * 40
STRONG = "Tr1cky-Horse-Staple-7!"

# stub data for region resolvers: id -> location
CHANGE_RUNS = {"cr-east": 1, "cr-west": 2}
MOSAICS = {"101": 1, "202": 2}
ALERTS = {"7": 1, "8": 2}
CD_OUTPUTS = {"Alpha_2026-01-01_2026-01-05_mccanet": 1, "Bravo_2026-01-01_2026-01-05_mccanet": 2}
IMAGERY = {"ir-east": 1, "ir-west": 2}
LOCATIONS = [{"location_id": i, "location_name": f"Sector {i}"} for i in range(1, 6)]


class Clock:
    """Deterministic engine clock: expiries are driven by the test, not by wall time."""

    def __init__(self):
        self.now = datetime.now(timezone.utc).replace(microsecond=0)

    def __call__(self):
        return self.now

    def advance(self, **kw):
        self.now += timedelta(**kw)


class Harness:
    def __init__(self, tmp_path: Path, monkeypatch, *, mode="enforce", access_overrides: Optional[dict] = None, client_ip: str = "203.0.113.5",
                 customer: str = "fortress_sicd", real: bool = False):
        """``real=True`` keeps the customer's own backend/resolvers and mounts the engines' real routers (no stubs)."""
        env = {"ACCESS_PEPPER": PEPPER, "GEOINT_ACCESS_MODE": mode, "GEOINT_CUSTOMER_DATA_DIR": str(tmp_path / "data"), "GEOINT_ACCESS_DB_PATH": str(tmp_path / "customer.duckdb")}
        if os.environ.get("GEOINT_TEST_STORE") == "postgres":       # run the same suite against PostgreSQL
            from .conftest import pg_isolated_dsn
            env["GEOINT_ACCESS_DSN"] = pg_isolated_dsn()
            access_overrides = {**(access_overrides or {}), "store": {"engine": "postgres"}}
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        monkeypatch.setenv("GEOINT_CUSTOMER", customer)
        self.real = real
        from geoint.access import crypto
        monkeypatch.setattr(crypto, "SCRYPT_N", 2 ** 12)
        runtime = load_customer_runtime()
        # The engine tests exercise the strict policy (step-up with the password for admin writes); the module's shipped
        # production policy is deliberately simpler and is covered separately (test_production_policy.py).
        strict = {"step_up_minutes": 10, "two_person_admin_grants": False}   # two-person rule: see test_production_policy.py (it would leave the first admin pending)
        runtime.access_settings = {**runtime.access_settings, **strict, **(access_overrides or {})}
        if not real:
            runtime.manifest.region_resolvers = {
                "location": lambda v: int(v) if v.isdigit() else None,
                "change_run": CHANGE_RUNS.get, "imagery_run": IMAGERY.get,
                "mosaic": MOSAICS.get, "alert": lambda v: ALERTS.get(v),
                "cd_output": lambda v: CD_OUTPUTS.get(v, -1),
            }
            runtime.manifest.mosaic_backend = _FakeBackend()
        sdk.set_current(runtime)
        self.runtime = runtime
        self.engine: AccessEngine = build_access_engine(runtime)
        if not real:
            self.engine.service.location_lookup = lambda: LOCATIONS
        self.engine.start()
        self.clock = Clock()
        self.engine.service.clock = self.clock
        self.engine.service._last_now = None          # seeded with the real clock during start(); the test clock takes over
        self.svc = self.engine.service
        self.app = self._build_app()
        self.client_ip = client_ip

    # ------------------------------------------------------------------------------------------- app
    def _build_app(self) -> FastAPI:
        app = FastAPI()
        install_guards(app, [self.engine.guard()])
        eng = self.engine
        if self.real:
            app.include_router(eng.router)
            for spec in self.runtime.manifest.routers:
                app.include_router(spec.router)
            return app

        async def stub(request: Request):
            from geoint.sdk import scope
            vis = scope.visible_locations()
            return {"ok": True, "path": request.url.path, "visible": None if vis is None else sorted(vis),
                    "actor": scope.current_actor()}

        # handlers that mimic the real 404 body for unknown ids (what the guard must be indistinguishable from).
        # Registered BEFORE the generic stubs so they win (first match).
        @app.get("/fortress/change-runs/{change_run_id}", name="real_change_run")
        async def change_run(change_run_id: str):
            if change_run_id not in CHANGE_RUNS:
                raise HTTPException(status_code=404, detail="Change run not found")
            from geoint.sdk import scope
            return {"change_run_id": change_run_id, "visible": scope.visible_locations() and sorted(scope.visible_locations())}

        # stub handlers at every policy path except those the engine itself serves / the /rag mount serves
        access_prefix = f"{eng.manifest.api_prefix}/access"
        for rule in eng.policies._rules:
            if rule.template.startswith(access_prefix) or rule.template.startswith("/rag/"):
                continue
            path = rule.template
            for m in rule.methods:
                app.add_api_route(path, stub, methods=[m])

        app.include_router(eng.router)
        # a mounted sub-app (like the legacy /rag assistant): dependencies do not run there, the guard must still apply
        sub = FastAPI()

        @sub.post("/query")
        async def rag_query():
            from geoint.sdk import scope
            vis = scope.visible_locations()
            return {"rag": True, "visible": None if vis is None else sorted(vis)}

        app.mount("/rag", sub)
        return app

    # ------------------------------------------------------------------------------------------- clients
    def client(self, *, https: bool = False, ip: Optional[str] = None) -> TestClient:
        c = TestClient(self.app, base_url="https://testserver" if https else "http://testserver", client=(ip or self.client_ip, 50000))
        c.csrf = None
        return c

    # ------------------------------------------------------------------------------------------- helpers
    def make_user(self, email: str, roles=("watchstander",), *, locations=(), password=STRONG) -> str:
        admin = self.root_principal()
        r = self.svc.create_user(admin, email=email, full_name=email.split("@")[0], role_ids=list(roles), send_invite=False)
        self.svc.accept_invite(r["invite_token"], password)
        uid = r["user"]["user_id"]
        if locations:
            self.svc.set_user_regions(admin, uid, direct=[{"location_id": i} for i in locations])
        return uid

    def root_principal(self):
        from geoint.access.models import Principal
        if not hasattr(self, "_root"):
            with self.svc.store.read() as c:
                row = c.one("SELECT user_id FROM users WHERE email = 'root@example.org'")
            if row is None:
                self.svc.bootstrap_admin("root@example.org", STRONG)
                with self.svc.store.read() as c:
                    row = c.one("SELECT user_id FROM users WHERE email = 'root@example.org'")
            perms = frozenset(p["permission_id"] for p in self.svc.list_permissions())
            self._root = Principal(kind="user", subject=row["user_id"], label="root@example.org", roles=frozenset({"platform_admin"}),
                                   permissions=perms, region_scope="all", locations=None)
        return self._root

    def login(self, client: TestClient, email: str, password: str = STRONG):
        r = client.post(f"{self.engine.manifest.api_prefix}/access/login", json={"email": email, "password": password})
        if r.status_code == 200 and r.json().get("csrf"):
            client.csrf = r.json()["csrf"]
        return r

    def ok_login(self, email: str, password: str = STRONG, **kw) -> TestClient:
        c = self.client(**kw)
        r = self.login(c, email, password)
        assert r.status_code == 200 and r.json().get("authenticated"), r.text
        return c


class _FakeBackend:
    def ensure_schema(self): ...
    def locations(self, source): return LOCATIONS
    def mosaics(self, source, location_id=None): return []
    def mosaic(self, mosaic_id): return None
    def mosaic_counts(self, source): return {}
    def changes(self, source, location_id=None): return []
    def resolve_path(self, mosaic_id): return ""
    def sync_live(self, *a, **k): ...
    def database_path(self): return ""
    def register_live_mosaic(self, **k): return 0
    def register_live_change(self, change, *, location_id): ...
    def sync_historical(self, l, m, c): return {}
    def register_location(self, **k): ...
    def unregister_location(self, i): ...
    def ingestion(self): return None
    def health(self): return []


def post(c: TestClient, url: str, json: Any = None, **kw):
    headers = dict(kw.pop("headers", {}) or {})
    if c.csrf:
        headers["X-GeoInt-CSRF"] = c.csrf
    return c.post(url, json=json, headers=headers, **kw)


def put(c, url, json=None, **kw):
    headers = dict(kw.pop("headers", {}) or {})
    if c.csrf:
        headers["X-GeoInt-CSRF"] = c.csrf
    return c.put(url, json=json, headers=headers, **kw)


def delete(c, url, **kw):
    headers = dict(kw.pop("headers", {}) or {})
    if c.csrf:
        headers["X-GeoInt-CSRF"] = c.csrf
    return c.delete(url, headers=headers, **kw)
