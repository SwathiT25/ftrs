"""Offline authorization regressions: unauthenticated reads, admin-only rule edits, watchlist ownership,
generic 500s, no wildcard CORS, S2 read auth, news helper routers, feedback image sniffing."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from tests.test_frontend_audit_access_control_luna import (  # noqa: E402
    install_offline_driver_stubs,
    request,
)


@pytest.fixture(scope="module")
def adsb():
    install_offline_driver_stubs()
    from adsb_backend import main_v3

    return main_v3


@pytest.fixture()
def no_db(adsb, monkeypatch):
    monkeypatch.setattr(adsb, "pool", SimpleNamespace(acquire=lambda: pytest.fail("unauthenticated call touched DB")))


ADSB_PUBLIC_PATHS = {"/api/health", "/api/time", "/api/auth/register", "/api/auth/login", "/api/auth/logout", "/api/auth/forgot-password"}


def _route_dependency_names(route):
    names = set()

    def walk(dep):
        for sub in dep.dependencies:
            names.add(getattr(sub.call, "__name__", str(sub.call)))
            walk(sub)

    walk(route.dependant)
    return names


def test_every_adsb_route_requires_auth_except_public_allowlist(adsb):
    from fastapi.routing import APIRoute

    open_routes = []
    for r in adsb.app.routes:
        if isinstance(r, APIRoute) and r.path not in ADSB_PUBLIC_PATHS:
            names = _route_dependency_names(r)
            if not names & {"get_current_user", "get_current_admin", "get_optional_admin"}:
                open_routes.append((sorted(r.methods), r.path))
    # included routers (auth/users/sessions from news) are checked by their own suites
    assert open_routes == []


@pytest.mark.parametrize("path", [
    "/api/flights", "/api/flights/ABC123", "/api/flights/history", "/api/anomalies", "/api/predictions",
    "/api/airports", "/api/rules", "/api/statistics", "/api/vip/flights", "/api/border-events",
    "/api/aircraft/registry/overrides", "/api/registry/sync-history", "/api/pol/profile",
])
def test_adsb_data_reads_reject_anonymous_without_database(adsb, no_db, path):
    r = request(adsb.app, "get", path)
    assert r.status_code == 401, (path, r.status_code)


def test_adsb_health_and_time_stay_public(adsb):
    paths = {r.path: _route_dependency_names(r) for r in adsb.app.routes if hasattr(r, "dependant")}
    assert "get_current_user" not in paths["/api/health"]
    assert "get_current_user" not in paths["/api/time"]


@pytest.mark.parametrize("method,path,payload", [
    ("post", "/api/rules/custom", {"name": "x"}),
    ("put", "/api/rules/custom/R1", {}),
    ("delete", "/api/rules/custom/R1", None),
])
def test_custom_rule_writes_need_admin(adsb, no_db, monkeypatch, method, path, payload):
    assert request(adsb.app, method, path, payload).status_code == 401

    async def plain_user(_request):
        return {"id": 3, "role": "user", "email": "u@x"}

    monkeypatch.setattr(adsb, "get_current_user", plain_user)
    assert request(adsb.app, method, path, payload).status_code == 403


class _Conn:
    def __init__(self, added_by):
        self.added_by = added_by
        self.executed = []

    async def fetchrow(self, sql, *args):
        if "SELECT added_by" in sql:
            return None if self.added_by is None else {"added_by": self.added_by}
        return {"id": args[0], "is_active": True}

    async def execute(self, sql, *args):
        self.executed.append(sql)

    async def fetchval(self, *a):
        return 1


def _acquire(conn):
    class A:
        async def __aenter__(self):
            return conn

        async def __aexit__(self, *_):
            return False

    return lambda: A()


@pytest.mark.parametrize("role,identity,added_by,expect", [
    ("user", "me@x", "other@x", 403),
    ("user", "me@x", "Admin", 403),
    ("user", "me@x", "me@x", 200),
    ("admin", "boss@x", "other@x", 200),
])
def test_watchlist_delete_and_toggle_are_ownership_checked(adsb, monkeypatch, role, identity, added_by, expect):
    conn = _Conn(added_by)
    monkeypatch.setattr(adsb, "pool", SimpleNamespace(acquire=_acquire(conn)))

    async def noop():
        return None

    monkeypatch.setattr(adsb, "init_watchlist_db", noop)

    async def user():
        return {"id": 1, "role": role, "email": identity}

    adsb.app.dependency_overrides[adsb.get_current_user] = user
    try:
        for method, path in (("delete", "/api/watchlist/5"), ("patch", "/api/watchlist/5/toggle")):
            r = request(adsb.app, method, path)
            assert r.status_code == expect, (method, r.status_code, r.text)
    finally:
        adsb.app.dependency_overrides.clear()


def test_watchlist_missing_item_is_404(adsb, monkeypatch):
    conn = _Conn(None)
    monkeypatch.setattr(adsb, "pool", SimpleNamespace(acquire=_acquire(conn)))

    async def noop():
        return None

    monkeypatch.setattr(adsb, "init_watchlist_db", noop)

    async def user():
        return {"id": 1, "role": "user", "email": "me@x"}

    adsb.app.dependency_overrides[adsb.get_current_user] = user
    try:
        assert request(adsb.app, "delete", "/api/watchlist/5").status_code == 404
    finally:
        adsb.app.dependency_overrides.clear()


def test_adsb_500s_do_not_leak_driver_errors(adsb, monkeypatch):
    class Boom:
        def acquire(self):
            raise RuntimeError("password authentication failed for user adsb_admin at 10.10.180.241")

    monkeypatch.setattr(adsb, "pool", Boom())

    async def user():
        return {"id": 1, "role": "user", "email": "me@x"}

    adsb.app.dependency_overrides[adsb.get_current_user] = user
    try:
        r = request(adsb.app, "get", "/api/rules")
    finally:
        adsb.app.dependency_overrides.clear()
    assert r.status_code == 500
    assert "adsb_admin" not in r.text and "10.10" not in r.text


def test_adsb_has_no_wildcard_cors(adsb):
    for mw in adsb.app.user_middleware:
        if getattr(mw.cls, "__name__", "") == "CORSMiddleware":
            origins = mw.kwargs.get("allow_origins", [])
            assert "*" not in origins
            assert not mw.kwargs.get("allow_credentials")


# ---------------------------------------------------------------- S2 reads

def test_all_s2_routes_require_a_session():
    install_offline_driver_stubs()
    from fastapi.routing import APIRoute
    from s2grid_backend import main as s2main

    unguarded = [r.path for r in s2main.router.routes if isinstance(r, APIRoute)
                 and "get_current_user" not in _route_dependency_names(r)]
    assert unguarded == []


@pytest.mark.parametrize("path", ["/api/s2/meta", "/api/s2/map", "/api/s2/events", "/api/s2/news", "/api/s2/series"])
def test_s2_reads_reject_anonymous(path):
    install_offline_driver_stubs()
    from s2grid_backend import main as s2main
    from auth.deps import get_current_user
    from fastapi import HTTPException

    async def anon():
        raise HTTPException(status_code=401, detail="no")

    s2main.app.dependency_overrides[get_current_user] = anon
    try:
        assert request(s2main.app, "get", path).status_code == 401
    finally:
        s2main.app.dependency_overrides.clear()


# ---------------------------------------------------------------- news helper routers

def test_news_country_and_recent_routers_require_user():
    install_offline_driver_stubs()
    from auth.deps import require_user
    from news_backend.routers import country, news

    for mod in (country, news):
        assert any(d.dependency is require_user for d in mod.router.dependencies), mod.__name__


# ---------------------------------------------------------------- feedback images

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16
GIF = b"GIF89a" + b"\x00" * 16
WEBP = b"RIFF\x00\x00\x00\x00WEBPVP8 "


@pytest.fixture(scope="module")
def cstore():
    install_offline_driver_stubs()
    from feedback_backend import customer_store

    return customer_store


@pytest.mark.parametrize("data,mime", [(PNG, "image/png"), (JPEG, "image/jpeg"), (GIF, "image/gif"), (WEBP, "image/webp")])
def test_sniff_accepts_only_raster(cstore, data, mime):
    assert cstore.sniff_image_type(data) == mime


@pytest.mark.parametrize("data", [
    b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>",
    b"<html><script>alert(1)</script></html>",
    b"<?xml version='1.0'?><svg/>",
    b"GIF",
    b"",
])
def test_sniff_rejects_svg_html_and_junk(cstore, data):
    assert cstore.sniff_image_type(data) is None


class _Cur:
    def __init__(self):
        self.rows = []

    def execute(self, sql, params=None):
        self.rows.append(params)


def test_save_image_rejects_svg_even_when_client_claims_png(cstore, tmp_path, monkeypatch):
    monkeypatch.setattr(cstore, "_UPLOAD_DIR", tmp_path)
    # Uploads prefer backend/data/feedback_uploads when backend/data exists (the live mounted data folder).
    monkeypatch.setattr(cstore, "_DATA_UPLOAD_DIR", tmp_path / "no-data-dir" / "feedback_uploads")
    cur = _Cur()
    with pytest.raises(cstore.FeedbackError) as exc:
        cstore._save_image(cur, 1, 1, {"filename": "x.png", "content_type": "image/png",
                                       "content": b"<svg><script>1</script></svg>"}, 7)
    assert exc.value.status_code == 400
    assert cur.rows == [] and list(tmp_path.iterdir()) == []


def test_save_image_derives_extension_and_type_from_bytes(cstore, tmp_path, monkeypatch):
    monkeypatch.setattr(cstore, "_UPLOAD_DIR", tmp_path)
    # Uploads prefer backend/data/feedback_uploads when backend/data exists (the live mounted data folder).
    monkeypatch.setattr(cstore, "_DATA_UPLOAD_DIR", tmp_path / "no-data-dir" / "feedback_uploads")
    cur = _Cur()
    cstore._save_image(cur, 1, 1, {"filename": "evil.html", "content_type": "text/html", "content": PNG}, 7)
    params = cur.rows[0]
    assert params[3].endswith(".png") and params[4] == "image/png"
    assert [p.suffix for p in (tmp_path / "1").iterdir()] == [".png"]


def test_download_never_serves_stored_client_type(cstore, tmp_path, monkeypatch):
    from feedback_backend import customer_routes

    f = tmp_path / "legacy.html"
    f.write_bytes(b"<html><script>alert(1)</script></html>")
    monkeypatch.setattr(customer_routes.customer_store, "image_file", lambda *_a: (f, "x.html", None))
    resp = customer_routes.download_feedback_image(1, 1, {"id": 1})
    assert resp.media_type == "application/octet-stream"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["content-disposition"].startswith("attachment")


def test_download_serves_raster_inline_with_nosniff(cstore, tmp_path, monkeypatch):
    from feedback_backend import customer_routes

    f = tmp_path / "a.png"
    f.write_bytes(PNG)
    monkeypatch.setattr(customer_routes.customer_store, "image_file", lambda *_a: (f, "a.png", "image/png"))
    resp = customer_routes.download_feedback_image(1, 1, {"id": 1})
    assert resp.media_type == "image/png"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["content-disposition"].startswith("inline")
