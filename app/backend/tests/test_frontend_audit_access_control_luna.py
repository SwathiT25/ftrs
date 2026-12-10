"""Offline authorization regressions for the frontend-audit security slot."""

from __future__ import annotations

import sys
import asyncio
import ast
import importlib.util
import importlib.machinery
import json
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace
from urllib.parse import urlsplit

import pytest
from fastapi import HTTPException

BACKEND = Path(__file__).resolve().parents[1]
ADSB_MUTATION_CASES = [
    ("/api/rules/RULE-X", "put", {"monitored_geofences": []}),
    ("/api/rules/reset", "post", {}),
    ("/api/rules/reset/RULE-X", "post", {}),
    ("/api/rules/custom", "post", {"name": "x"}),
    ("/api/rules/custom/RULE-X", "put", {}),
    ("/api/rules/custom/RULE-X", "delete", None),
    ("/api/geofences", "post", {"id": "g1", "name": "Zone", "lat": 28, "lon": 78, "radius_km": 5}),
    ("/api/geofences/g1", "delete", None),
    ("/api/watchlist", "post", {"icao_hex": "ABC123"}),
    ("/api/watchlist/1", "delete", None),
    ("/api/watchlist/1/toggle", "patch", None),
    ("/api/aircraft/registry/override", "post", {"hex": "ABC123"}),
    ("/api/aircraft/registry/override/ABC123", "delete", None),
]
# Authenticated-user (not admin-only) routes: anonymous must get 401.
ADSB_USER_AUTH_CASES = [
    ("/api/border-events/1", "put", {"status": "RESOLVED", "resolved_by": "spoof"}),
    ("/api/chat", "post", {"message": "hi"}),
    ("/api/chats", "post", {"title": "t", "messages": []}),
    ("/api/chats", "get", None),
    ("/api/chats/1", "get", None),
    ("/api/chats/1", "delete", None),
    ("/api/watchlist/search", "post", {"query": "abc"}),
]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


@pytest.fixture(scope="module", autouse=True)
def restore_offline_import_state():
    before = dict(sys.modules)
    yield
    prefixes = ("adsb_backend", "s2grid_backend", "auth", "app")
    stub_names = (
        "asyncpg", "twilio", "numpy", "pandas", "psycopg", "psycopg2",
    )
    for name in list(sys.modules):
        if name not in before and (name.startswith(prefixes) or name in stub_names or name.startswith(tuple(f"{stub}." for stub in stub_names))):
            sys.modules.pop(name, None)
    for name in stub_names:
        if name in before:
            sys.modules[name] = before[name]


def install_package_stub(name: str) -> ModuleType:
    module = ModuleType(name)
    module.__path__ = []
    module.__spec__ = importlib.machinery.ModuleSpec(name, loader=None, is_package=True)
    sys.modules[name] = module
    return module


def install_module_stub(name: str) -> ModuleType:
    module = ModuleType(name)
    module.__spec__ = importlib.machinery.ModuleSpec(name, loader=None)
    sys.modules[name] = module
    return module


def install_offline_driver_stubs():
    """Supply fail-on-use DB/notification imports where host wheels are absent."""
    def unavailable(*_args, **_kwargs):
        raise AssertionError("offline access-control test unexpectedly touched an external service")

    if importlib.util.find_spec("asyncpg") is None:
        asyncpg = install_module_stub("asyncpg")
        asyncpg.create_pool = unavailable
        asyncpg.Pool = type("Pool", (), {})
    if importlib.util.find_spec("twilio") is None:
        install_package_stub("twilio")
        install_module_stub("twilio.rest").Client = unavailable
    if importlib.util.find_spec("numpy") is None:
        install_module_stub("numpy").nan = float("nan")
    if importlib.util.find_spec("pandas") is None:
        install_module_stub("pandas").DataFrame = type("DataFrame", (), {})
    if importlib.util.find_spec("psycopg") is None:
        install_package_stub("psycopg")
        rows = install_module_stub("psycopg.rows")
        rows.dict_row = object()
        types = install_package_stub("psycopg.types")
        json_types = install_module_stub("psycopg.types.json")
        json_types.Jsonb = lambda value: value
        types.json = json_types
        sys.modules["psycopg"].rows = rows
        sys.modules["psycopg"].types = types
        sys.modules["psycopg"].connect = unavailable
    if importlib.util.find_spec("psycopg2") is None:
        pg = install_package_stub("psycopg2")
        extras = install_module_stub("psycopg2.extras")
        extras.RealDictCursor = object()
        pool = install_module_stub("psycopg2.pool")
        pool.PoolError = type("PoolError", (Exception,), {})
        pool.ThreadedConnectionPool = type("ThreadedConnectionPool", (), {})
        errors = install_module_stub("psycopg2.errors")
        errors.UniqueViolation = type("UniqueViolation", (Exception,), {})
        pg.extras, pg.pool, pg.errors = extras, pool, errors
        pg.InterfaceError = type("InterfaceError", (Exception,), {})
        pg.connect = unavailable


def request(app, method, path, payload=None, *, extra_headers=()):
    parsed = urlsplit(path)
    body = json.dumps(payload).encode() if payload is not None else b""
    headers = [(b"host", b"offline.test"), *extra_headers]
    if payload is not None:
        headers.extend([(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())])
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": method.upper(), "scheme": "http", "path": parsed.path,
        "raw_path": parsed.path.encode(), "query_string": parsed.query.encode(),
        "root_path": "", "headers": headers, "server": ("offline.test", 80),
        "client": ("offline.test", 1), "state": {}, "extensions": {},
    }
    messages = []
    sent = False

    async def send():
        async def receive():
            nonlocal sent
            if sent:
                return {"type": "http.disconnect"}
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        async def capture(message):
            messages.append(message)

        await app(scope, receive, capture)

    asyncio.run(send())
    start = next(m for m in messages if m["type"] == "http.response.start")
    response_body = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    text = response_body.decode()
    return SimpleNamespace(status_code=start["status"], text=text, json=lambda: json.loads(text))


@pytest.fixture(scope="module")
def adsb():
    install_offline_driver_stubs()
    from adsb_backend import main_v3

    return main_v3


@pytest.mark.parametrize("path,method,payload", ADSB_MUTATION_CASES)
def test_adsb_mutations_reject_missing_auth_without_database(adsb, path, method, payload):
    response = request(adsb.app, method, path, payload)
    assert response.status_code == 401, (path, response.status_code, response.text)


@pytest.mark.parametrize("path,method,payload", ADSB_USER_AUTH_CASES)
def test_adsb_user_routes_reject_missing_auth_without_database(adsb, monkeypatch, path, method, payload):
    monkeypatch.setattr(adsb, "pool", SimpleNamespace(acquire=lambda: pytest.fail("unauthenticated call touched DB")))
    response = request(adsb.app, method, path, payload)
    assert response.status_code == 401, (path, response.status_code, response.text)


def test_chat_delete_and_border_resolver_are_scoped_to_caller(adsb, monkeypatch):
    calls = []

    class Conn:
        async def execute(self, sql, *args):
            calls.append((sql, args))
            return "DELETE 0"

        async def fetchrow(self, sql, *args):
            calls.append((sql, args))
            return {"id": 1}

    class Acquire:
        async def __aenter__(self):
            return Conn()

        async def __aexit__(self, *_a):
            return False

    monkeypatch.setattr(adsb, "pool", SimpleNamespace(acquire=lambda: Acquire()))

    async def platform_user():
        return {"id": 5, "role": "user", "full_name": "Real Name", "is_platform_account": True}

    original = adsb.get_current_user
    adsb.app.dependency_overrides[original] = platform_user
    request_ = request
    try:
        _run_scoped(adsb, calls, request_)
    finally:
        adsb.app.dependency_overrides.pop(original, None)


def _run_scoped(adsb, calls, request):
    r = request(adsb.app, "delete", "/api/chats/9", None)
    assert r.status_code == 404
    assert calls[-1][1] == (9, "p:5")

    calls.clear()
    r = request(adsb.app, "put", "/api/border-events/3", {"status": "RESOLVED", "resolved_by": "spoof"})
    assert r.status_code == 200, r.text
    assert calls[-1][1][2] == "Real Name"


def test_optional_admin_never_synthesizes_identity(adsb):
    with pytest.raises(HTTPException) as exc:
        from starlette.requests import Request

        asyncio.run(adsb.get_optional_admin(Request({"type": "http", "headers": [], "method": "GET", "path": "/", "query_string": b"", "server": ("test", 80), "client": ("test", 1), "scheme": "http"})))
    assert exc.value.status_code == 401


def test_geofence_mutation_serializes_concurrent_adds_without_lost_update(adsb, monkeypatch):
    monkeypatch.setattr(adsb.rules, 'RULE_CONFIG_EDIT_LOCK', asyncio.Lock())
    state = {"geofences": []}
    lock = asyncio.Lock()

    class Transaction:
        async def __aenter__(self):
            await lock.acquire()

        async def __aexit__(self, *_args):
            lock.release()

    class Connection:
        def transaction(self):
            return Transaction()

        async def fetchrow(self, _sql):
            assert 'FOR UPDATE' in _sql
            return {"monitored_geofences": list(state["geofences"])}

        async def execute(self, _sql, payload):
            assert 'SET monitored_geofences = $1::jsonb' in _sql
            assert 'enabled =' not in _sql
            state["geofences"] = json.loads(payload)

    async def run():
        conn = Connection()
        return await asyncio.gather(
            adsb.mutate_geofence(conn, add={"id": "a", "name": "A", "lat": 1, "lon": 2, "radius_km": 3}),
            adsb.mutate_geofence(conn, add={"id": "b", "name": "B", "lat": 4, "lon": 5, "radius_km": 6}),
        )

    asyncio.run(run())
    assert {item["id"] for item in state["geofences"]} == {"a", "b"}


def test_optional_admin_rejects_verified_non_admin(adsb, monkeypatch):
    from starlette.requests import Request

    async def ordinary_user(_request):
        return {"id": 9, "role": "user", "is_active": True}

    monkeypatch.setattr(adsb, "get_current_user", ordinary_user)
    scope = {"type": "http", "headers": [], "method": "GET", "path": "/", "query_string": b"", "server": ("test", 80), "client": ("test", 1), "scheme": "http"}
    with pytest.raises(HTTPException) as exc:
        asyncio.run(adsb.get_optional_admin(Request(scope)))
    assert exc.value.status_code == 403


def test_rule_and_geofence_mutations_use_admin_dependency(adsb):
    protected = {
        ("/api/geofences", "POST"),
        ("/api/geofences/{geofence_id:path}", "DELETE"),
        ("/api/rules/{rule_code}", "PUT"),
        ("/api/rules/reset", "POST"),
        ("/api/rules/reset/{rule_code}", "POST"),
        ("/api/rules/custom", "POST"),
        ("/api/rules/custom/{rule_code}", "PUT"),
        ("/api/rules/custom/{rule_code}", "DELETE"),
        ("/api/watchlist", "POST"),
        ("/api/watchlist/{item_id}", "DELETE"),
        ("/api/watchlist/{item_id}/toggle", "PATCH"),
        ("/api/aircraft/registry/override", "POST"),
        ("/api/aircraft/registry/override/{hex_code}", "DELETE"),
    }
    routes = {
        (route.path, method): route
        for route in adsb.app.routes
        for method in getattr(route, "methods", set())
    }
    for key in protected:
        assert {adsb.get_optional_admin, adsb.get_current_admin} & {
            dep.call for dep in routes[key].dependant.dependencies
        }


def test_verified_platform_identity_lookup_failure_fails_closed(adsb, monkeypatch):
    import auth.security
    import auth.user_store

    monkeypatch.setattr(auth.security, "decode_access_token", lambda _token: {"sub": "42"})

    class BrokenStore:
        def get_by_id(self, _user_id):
            raise RuntimeError("offline fixture: directory unavailable")

    monkeypatch.setattr(auth.user_store, "user_store", BrokenStore())
    with pytest.raises(HTTPException) as exc:
        adsb._platform_user("signature-verified-platform-token")
    assert exc.value.status_code == 503


def test_platform_actor_is_taken_from_verified_user(adsb, monkeypatch):
    import auth.security
    import auth.user_store

    monkeypatch.setattr(auth.security, "decode_access_token", lambda _token: {"sub": "42"})

    class FixtureStore:
        def get_by_id(self, user_id):
            assert user_id == 42
            return {"id": 42, "username": "verified-admin", "email": "admin@example.test", "full_name": "Verified Admin", "role": "admin", "is_active": True}

    monkeypatch.setattr(auth.user_store, "user_store", FixtureStore())
    user = adsb._platform_user("signature-verified-platform-token")
    assert user["role"] == "admin"
    assert user["email"] == "admin@example.test"
    assert user["full_name"] == "Verified Admin"


@pytest.mark.parametrize("failure", ["security_import", "store_import", "decode", "lookup"])
def test_platform_auth_outage_never_falls_back_to_admin_cookie(adsb, monkeypatch, failure):
    import builtins
    import auth.security
    import auth.user_store

    def unavailable(*_args, **_kwargs):
        raise RuntimeError("private offline infrastructure failure")

    # A supplied local cookie must not even be queried on a platform outage.
    monkeypatch.setattr(adsb, "pool", SimpleNamespace(acquire=lambda: pytest.fail("cookie DB fallback on auth outage")))
    monkeypatch.setattr(auth.security, "decode_access_token", unavailable if failure == "decode" else lambda _token: {"sub": "42"})
    monkeypatch.setattr(auth.user_store, "user_store", SimpleNamespace(get_by_id=unavailable))
    original_import = builtins.__import__

    def fixture_import(name, *args, **kwargs):
        if name == {"security_import": "auth.security", "store_import": "auth.user_store"}.get(failure):
            raise ImportError("private offline import failure")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fixture_import)
    response = request(adsb.app, "post", "/api/rules/reset", {}, extra_headers=[
        (b"authorization", b"Bearer offline-platform-token"),
        (b"cookie", b"session_token=offline-local-admin-cookie"),
    ])
    assert response.status_code == 503, response.text
    assert "private offline" not in response.text


@pytest.mark.parametrize("with_cookie", [False, True])
def test_invalid_platform_token_retains_independent_cookie_compatibility(adsb, monkeypatch, with_cookie):
    import auth.security

    def invalid_token(_token):
        raise auth.security.TokenError("offline invalid signature")

    monkeypatch.setattr(auth.security, "decode_access_token", invalid_token)
    queries = []

    class CookiePool:
        def acquire(self):
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def fetchrow(self, sql, token):
            assert "FROM user_sessions s" in sql
            assert token == "offline-local-admin-cookie"
            queries.append(sql)
            return {"id": 7, "email": "local-admin@example.test", "role": "admin", "is_active": True,
                    "is_approved": True, "full_name": "Local Admin", "phone_number": None, "allowed_menus": ["admin"]}

    monkeypatch.setattr(adsb, "pool", CookiePool())
    from starlette.requests import Request

    headers = [(b"authorization", b"Bearer offline-invalid-token")]
    if with_cookie:
        headers.append((b"cookie", b"session_token=offline-local-admin-cookie"))
    fixture_request = Request({"type": "http", "headers": headers})
    if with_cookie:
        user = asyncio.run(adsb.get_current_admin(fixture_request))
        assert user["id"] == 7
        assert len(queries) == 1
    else:
        with pytest.raises(HTTPException) as exc:
            asyncio.run(adsb.get_current_admin(fixture_request))
        assert exc.value.status_code == 401
        assert queries == []


@pytest.mark.parametrize("request_type,requested_data", [
    ("email_change", {"email": "a@example.test", "metadata": {"new_password": "NeverStore123!"}}),
    ("phone_change", {"phone_number": "123", "PASSWORD": "NeverStore123!"}),
    ("password_change", {"new_password": "NeverStore123!", "extra": "reject"}),
])
def test_generic_change_requests_reject_password_fields_before_database(adsb, request_type, requested_data):
    from fastapi import HTTPException

    async def fixture_user():
        return {"id": 4, "role": "user"}

    adsb.app.dependency_overrides[adsb.get_current_user] = fixture_user
    try:
        response = request(adsb.app, "post", "/api/user/requests", {"request_type": request_type, "requested_data": requested_data})
        assert response.status_code == 400
    finally:
        adsb.app.dependency_overrides.clear()


def test_password_change_request_uses_hashed_reset_queue(adsb, monkeypatch):
    raw_password = "AuditStrong!123"
    statements = []

    class Connection:
        async def execute(self, sql, *params):
            statements.append((sql, params))

    class PoolFixture:
        def acquire(self):
            return self

        async def __aenter__(self):
            return Connection()

        async def __aexit__(self, *_args):
            return False

    async def fixture_user():
        return {"id": 4, "role": "user", "email": "local@example.test", "is_platform_account": False}

    monkeypatch.setattr(adsb, "pool", PoolFixture())
    adsb.app.dependency_overrides[adsb.get_current_user] = fixture_user
    try:
        response = request(adsb.app, "post", "/api/user/requests", {
            "request_type": "password_change", "requested_data": {"new_password": raw_password},
        })
        assert response.status_code == 200, response.text
        inserts = [entry for entry in statements if "INSERT INTO password_reset_requests" in entry[0]]
        assert len(inserts) == 1
        assert raw_password not in repr(inserts[0])
        assert "user_change_requests" not in repr(statements)
        assert inserts[0][1][0] == 4
        assert inserts[0][1][1] != raw_password
        assert inserts[0][1][2]
    finally:
        adsb.app.dependency_overrides.clear()


def test_platform_password_request_does_not_touch_adsb_users(adsb):
    async def platform_user():
        return {"id": 4, "role": "user", "is_platform_account": True}

    adsb.app.dependency_overrides[adsb.get_current_user] = platform_user
    try:
        response = request(adsb.app, "post", "/api/user/requests", {
            "request_type": "password_change", "requested_data": {"new_password": "AuditStrong!123"},
        })
        assert response.status_code == 400
    finally:
        adsb.app.dependency_overrides.clear()


def test_legacy_password_request_serialization_drops_all_secret_payload(adsb):
    assert adsb._public_change_request_data(
        "password_change", {"new_password": "legacy-secret", "nested": {"password": "also-secret"}}
    ) == {}
    assert adsb._public_change_request_data(
        "email_change", {"email": "a@example.test", "nested": {"passwd": "legacy-secret", "note": "kept"}}
    ) == {"email": "a@example.test", "nested": {"note": "kept"}}
    assert adsb._public_change_request_data("password_change", ["malformed", {"nested": "secret"}]) == {}


def test_password_request_list_routes_never_return_legacy_password_or_hash(adsb, monkeypatch):
    password = "legacy-plaintext-marker"
    password_hash = "legacy-password-hash-marker"
    salt = "legacy-salt-marker"
    legacy_data = {"new_password": password, "password_hash": password_hash, "salt": salt}
    created = datetime(2026, 10, 4, tzinfo=timezone.utc)

    class Connection:
        async def fetch(self, sql, *_params):
            if "FROM user_change_requests r" in sql:
                return [{
                    "id": 2, "user_id": 4, "user_email": "user@example.test",
                    "user_full_name": "Fixture User", "request_type": "password_change",
                    "requested_data": legacy_data, "status": "pending", "created_at": created,
                }]
            return [{
                "id": 2, "request_type": "password_change", "requested_data": legacy_data,
                "status": "pending", "created_at": created, "resolved_at": None,
            }]

    class Pool:
        def acquire(self):
            return self

        async def __aenter__(self):
            return Connection()

        async def __aexit__(self, *_args):
            pass

    async def fixture_user():
        return {"id": 4, "role": "user"}

    async def fixture_admin():
        return {"id": 9, "role": "admin"}

    monkeypatch.setattr(adsb, "pool", Pool())
    adsb.app.dependency_overrides[adsb.get_current_user] = fixture_user
    adsb.app.dependency_overrides[adsb.get_current_admin] = fixture_admin
    try:
        for path in ("/api/user/requests", "/api/admin/requests"):
            response = request(adsb.app, "get", path)
            assert response.status_code == 200, response.text
            assert response.json()[0]["requested_data"] == {}
            assert all(marker not in response.text for marker in (password, password_hash, salt))
    finally:
        adsb.app.dependency_overrides.clear()


def test_s2_api_get_and_post_attach_platform_bearer_header():
    source_path = BACKEND.parent / "src" / "pages" / "S2Grid" / "api.js"
    source = source_path.read_text()
    get_source = source.split("export async function s2Get", 1)[1].split("export async function s2Post", 1)[0]
    post_source = source.split("export async function s2Post", 1)[1].split("export function isAbort", 1)[0]
    expected_header = "Authorization: `Bearer ${token}`"

    assert "const token = getToken()" in get_source
    assert expected_header in get_source
    assert "const token = getToken()" in post_source
    assert expected_header in post_source


@pytest.mark.parametrize("path,method,payload", [
    ("/api/s2/alerts/rules", "get", None),
    ("/api/s2/alerts/log", "get", None),
    ("/api/s2/alerts/unread-count", "get", None),
    ("/api/s2/alerts/rules", "post", {}),
    ("/api/s2/alerts/rules/delete", "post", {"id": 1}),
    ("/api/s2/alerts/test", "post", {"id": 1}),
])
def test_s2_alert_access_requires_auth_without_database(path, method, payload):
    install_offline_driver_stubs()
    from s2grid_backend import main as s2main
    from auth.deps import get_current_user

    async def no_identity():
        raise HTTPException(status_code=401, detail="offline unauthenticated fixture")

    s2main.app.dependency_overrides[get_current_user] = no_identity
    try:
        response = request(s2main.app, method, path, payload)
        assert response.status_code == 401, (path, response.status_code, response.text)
    finally:
        s2main.app.dependency_overrides.clear()


def test_s2_alert_mutations_require_auth_but_not_admin_role():
    install_offline_driver_stubs()
    from s2grid_backend import main as s2main
    from auth.deps import get_current_user

    post_routes = [r for r in s2main.router.routes if getattr(r, "path", None) == "/api/s2/alerts/rules" and "POST" in getattr(r, "methods", set())]
    assert post_routes, [(getattr(r, "path", None), getattr(r, "methods", None)) for r in s2main.app.routes]
    dependency_callables = {dep.call for dep in post_routes[0].dependant.dependencies}
    assert get_current_user in dependency_callables
    assert all(getattr(dep.call, "__name__", "") != "require_admin" for dep in post_routes[0].dependant.dependencies)


def test_s2_unread_count_uses_cursor_and_preserves_contract(monkeypatch):
    install_offline_driver_stubs()
    from s2grid_backend import main as s2main
    from auth.deps import get_current_user

    calls = []

    def fixture_query(sql, params):
        calls.append((sql, params))
        return [{"count": 3, "max_id": 812}]

    monkeypatch.setattr(s2main.service, "write_q", fixture_query)
    assert s2main.service.api_alert_unread_count(809) == {"count": 3, "max_id": 812}
    assert calls[0][1] == (809,)
    assert "FROM alerts.log" in calls[0][0]
    assert "id > %s" in calls[0][0]

    count_route = next(r for r in s2main.router.routes if getattr(r, "name", None) == "alert_unread_count")
    assert get_current_user in {dep.call for dep in count_route.dependant.dependencies}
    assert any(
        getattr(constraint, "ge", None) == 0
        for constraint in count_route.dependant.query_params[0].field_info.metadata
    )


def test_unified_adsb_aliases_cover_protected_child_routes():
    # Verify aliases without importing unified_api's unrelated production
    # integrations (Yukta/OpenTelemetry and external data services).
    tree = ast.parse((BACKEND / "unified_api.py").read_text())
    assignments = {
        node.targets[0].id: ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id in {"_ADSB_PREFIX", "_ADSB_BARE_PREFIXES"}
    }
    assert assignments["_ADSB_PREFIX"] == "/api/adsb"
    assert {"/api/rules", "/api/watchlist", "/api/geofences"} <= set(assignments["_ADSB_BARE_PREFIXES"])


def test_geofence_generic_replace_rejected_before_storage(adsb, monkeypatch):
    async def admin(_request):
        return {'id': 7, 'role': 'admin', 'email': 'admin@example.test'}

    monkeypatch.setattr(adsb, 'get_current_user', admin)
    try:
        result = request(adsb.app, 'put', '/api/rules/GEO-001', {'monitored_geofences': []})
        assert result.status_code == 400, result.text
    finally:
        adsb.app.dependency_overrides.clear()


def test_geofence_create_rejects_non_url_safe_id_before_database(adsb, monkeypatch):
    class NoDatabase:
        def acquire(self):
            raise AssertionError('invalid geofence ID reached database')

    async def admin(_request):
        return {'id': 7, 'role': 'admin', 'email': 'admin@example.test'}

    monkeypatch.setattr(adsb, 'pool', NoDatabase())
    monkeypatch.setattr(adsb, 'get_current_user', admin)
    try:
        result = request(adsb.app, 'post', '/api/geofences', {
            'id': 'zone/one', 'name': 'Zone', 'lat': 1, 'lon': 2, 'radius_km': 3,
        })
        assert result.status_code == 422, result.text
    finally:
        adsb.app.dependency_overrides.clear()


def test_geofence_delete_path_converter_preserves_legacy_slash_id(adsb, monkeypatch):
    state = {'monitored_geofences': [{'id': 'zone/one', 'name': 'Legacy Zone'}]}

    class Transaction:
        async def __aenter__(self):
            pass

        async def __aexit__(self, *_args):
            pass

    class Connection:
        def transaction(self):
            return Transaction()

        async def fetchrow(self, sql):
            assert 'FOR UPDATE' in sql
            return dict(state)

        async def execute(self, sql, payload):
            assert 'SET monitored_geofences' in sql
            state['monitored_geofences'] = json.loads(payload)

    class Pool:
        def acquire(self):
            return self

        async def __aenter__(self):
            return Connection()

        async def __aexit__(self, *_args):
            pass

    async def admin(_request):
        return {'id': 7, 'role': 'admin', 'email': 'admin@example.test'}

    monkeypatch.setattr(adsb, 'pool', Pool())
    monkeypatch.setattr(adsb.rules, 'RULE_CONFIG_EDIT_LOCK', asyncio.Lock())
    monkeypatch.setattr(adsb.rules, '_RULES_CACHE', {'GEO-001': {'monitored_geofences': list(state['monitored_geofences'])}})
    monkeypatch.setattr(adsb, 'get_current_user', admin)
    try:
        result = request(adsb.app, 'delete', '/api/geofences/zone/one')
        assert result.status_code == 200, result.text
        assert state['monitored_geofences'] == []
    finally:
        adsb.app.dependency_overrides.clear()


@pytest.mark.parametrize('method,path,payload', [
    ('post', '/api/geofences', {'id': 'x', 'name': 'X', 'lat': 1, 'lon': 2, 'radius_km': 3}),
    ('delete', '/api/geofences/x', None),
])
def test_geofence_non_admin_rejected_before_storage(adsb, monkeypatch, method, path, payload):
    async def user(_request):
        return {'id': 8, 'role': 'user'}

    monkeypatch.setattr(adsb, 'get_current_user', user)
    try:
        assert request(adsb.app, method, path, payload).status_code == 403
    finally:
        adsb.app.dependency_overrides.clear()


def test_geofence_postcommit_cache_failure_reports_saved_and_trusted_actor(adsb, monkeypatch):
    state = {'monitored_geofences': []}

    class Transaction:
        async def __aenter__(self):
            pass

        async def __aexit__(self, *_args):
            pass

    class Connection:
        def transaction(self):
            return Transaction()

        async def fetchrow(self, sql):
            assert 'FOR UPDATE' in sql
            return dict(state)

        async def execute(self, sql, payload):
            assert 'SET monitored_geofences' in sql
            state['monitored_geofences'] = json.loads(payload)

    class Pool:
        def acquire(self):
            return self

        async def __aenter__(self):
            return Connection()

        async def __aexit__(self, *_args):
            pass

    async def admin(_request):
        return {'id': 7, 'role': 'admin', 'email': 'admin@example.test'}

    monkeypatch.setattr(adsb, 'pool', Pool())
    monkeypatch.setattr(adsb.rules, 'RULE_CONFIG_EDIT_LOCK', asyncio.Lock())
    monkeypatch.setattr(adsb.rules, '_RULES_CACHE', {})
    monkeypatch.setattr(adsb, 'get_current_user', admin)
    try:
        result = request(adsb.app, 'post', '/api/geofences', {
            'id': 'x', 'name': 'X', 'lat': 1, 'lon': 2, 'radius_km': 3,
            'added_by': 'forged@example.test',
        })
        assert result.status_code == 200, result.text
        assert result.json()['cache_refreshed'] is False
        assert result.json()['cache_refresh_action']
        assert state['monitored_geofences'][0]['added_by'] == 'admin@example.test'
        assert request(adsb.app, 'post', '/api/geofences', {
            'id': 'x', 'name': 'X', 'lat': 1, 'lon': 2, 'radius_km': 3,
        }).status_code == 409
        assert request(adsb.app, 'delete', '/api/geofences/x').status_code == 200
        assert state['monitored_geofences'] == []
        assert request(adsb.app, 'delete', '/api/geofences/x').status_code == 404
    finally:
        adsb.app.dependency_overrides.clear()


def test_geofence_generic_edit_and_delayed_commit_cache_order(adsb, monkeypatch):
    state = {'rule_code': 'GEO-001', 'enabled': True, 'monitored_geofences': []}
    db_lock = asyncio.Lock()
    statements = []
    monkeypatch.setattr(adsb.rules, 'RULE_CONFIG_EDIT_LOCK', asyncio.Lock())
    monkeypatch.setattr(adsb.rules, '_RULES_CACHE', {'GEO-001': dict(state)})

    class Transaction:
        async def __aenter__(self):
            await db_lock.acquire()

        async def __aexit__(self, *_args):
            db_lock.release()
            # Deliberately yield after storage unlock, before cache publication.
            await asyncio.sleep(0)

    class Connection:
        def transaction(self):
            return Transaction()

        async def fetchrow(self, sql, *_args):
            assert 'FOR UPDATE' in sql
            return dict(state)

        async def execute(self, sql, *params):
            statements.append(sql)
            if 'SET monitored_geofences' in sql:
                state['monitored_geofences'] = json.loads(params[0])
            else:
                assert 'SET enabled = $1' in sql
                assert 'monitored_geofences' not in sql
                state['enabled'] = params[0]

    async def reload_cache(_conn):
        adsb.rules._RULES_CACHE['GEO-001'] = json.loads(json.dumps(state))
        return True

    monkeypatch.setattr(adsb.rules, 'load_rules_from_db', reload_cache)

    async def run():
        conn = Connection()
        await asyncio.wait_for(asyncio.gather(
            adsb.mutate_geofence(conn, add={'id': 'a'}),
            adsb.rules.update_rule_config_in_db(conn, 'GEO-001', {'enabled': False}),
            adsb.mutate_geofence(conn, add={'id': 'b'}),
        ), timeout=2)

    asyncio.run(run())
    assert state['enabled'] is False
    assert {g['id'] for g in state['monitored_geofences']} == {'a', 'b'}
    assert adsb.rules._RULES_CACHE['GEO-001'] == state
    assert len(statements) == 3


def test_registry_override_does_not_persist_disabled_legacy_boundary_event(adsb, monkeypatch):
    statements = []

    class Connection:
        async def execute(self, sql, *_params):
            statements.append(sql)

        async def fetchrow(self, _sql, *_params):
            return {'hex': '400123', 'reg_country': 'United Kingdom',
                    'aircraft_category': 'Military', 'in_inner_zone': True,
                    'border_zone': 'BREACH', 'border_proximity_km': 0}

    class Pool:
        def acquire(self):
            return self

        async def __aenter__(self):
            return Connection()

        async def __aexit__(self, *_args):
            pass

    async def admin():
        return {'id': 7, 'role': 'admin', 'email': 'admin@example.test'}

    # The route depends on get_current_user directly (since the verification queue), so override the
    # dependency rather than the module attribute; an admin's direct override needs auto_approve.
    monkeypatch.setitem(adsb.app.dependency_overrides, adsb.get_current_user, admin)
    monkeypatch.setattr(adsb, 'pool', Pool())
    monkeypatch.setattr(adsb.rules, '_RULES_CACHE', {
        'RULE-005': {'enabled': False}, 'MIL-001': {'enabled': False},
    })
    result = request(adsb.app, 'post', '/api/aircraft/registry/override', {
        'hex': '400123', 'reg_country': 'United Kingdom', 'aircraft_category': 'Military', 'auto_approve': True,
    })
    assert result.status_code == 200, result.text
    assert result.json()['data']['anomaly_alert_triggered'] is False
    assert not any('INSERT INTO flight_tracking_adsb.flight_anomalies' in sql for sql in statements)


@pytest.mark.parametrize("identity,status", [("anonymous", 401), ("non_admin", 403)])
def test_actual_unified_dispatch_protects_all_mutation_aliases(adsb, monkeypatch, identity, status):
    monkeypatch.setattr(adsb, "pool", SimpleNamespace(acquire=lambda: pytest.fail("unauthorized mutation touched DB")))
    if identity == "non_admin":
        async def verified_non_admin(_request):
            return {"id": 42, "role": "user", "is_active": True}

        monkeypatch.setattr(adsb, "get_current_user", verified_non_admin)
    tree = ast.parse((BACKEND / 'unified_api.py').read_text())
    names = {'_starts_with_boundary', '_strip_prefix', '_unified_asgi'}
    code = ast.Module(body=[ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0)] + [
        node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names
    ], type_ignores=[])
    assignments = {
        node.targets[0].id: ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id in {'_ADSB_PREFIX', '_ADSB_BARE_PREFIXES'}
    }
    namespace = {
        '_MERGED_DOCS_PATHS': set(), '_SOCIALMON_PREFIX': '/api/socialmon',
        '_NEWSMON_PREFIX': '/api/newsmon',   # _unified_asgi reads it on every request; no ADS-B path starts with it, so no child is needed
        '_SOCIAL_MONITOR_BROKER_PREFIX': '/api/social-monitor',
        '_ADSB_PREFIX': assignments['_ADSB_PREFIX'],
        '_ADSB_BARE_PREFIXES': assignments['_ADSB_BARE_PREFIXES'], '_adsb_app': adsb.app,
    }
    exec(compile(ast.fix_missing_locations(code), 'offline-unified-dispatch', 'exec'), namespace)
    checked = []
    for child_path, method, payload in ADSB_MUTATION_CASES:
        aliases = [assignments['_ADSB_PREFIX'] + child_path]
        if any(child_path == prefix or child_path.startswith(prefix + '/') for prefix in assignments['_ADSB_BARE_PREFIXES']):
            aliases.append(child_path)
        for alias in aliases:
            result = request(namespace['_unified_asgi'], method, alias, payload)
            assert result.status_code == status, (method, alias, result.text)
            checked.append((method, alias))
    assert len(checked) == 24
    assert len(set(checked)) == 24
