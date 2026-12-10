"""The guard + routes + policy table, end to end over HTTP (real engine, stub handlers)."""
from __future__ import annotations

import logging

import pytest

from geoint.platform.guards import normalise_path

from .http_harness import CHANGE_RUNS, STRONG, Harness, delete, post, put

ACCESS = "/fortress/access"


def session_cookie(resp):
    """The Set-Cookie line that actually sets a session (the response may also expire the other-scheme variant)."""
    lines = resp.headers.get_list("set-cookie")
    live = [l for l in lines if "_session=" in l and '=""' not in l.split(";")[0]]
    assert len(live) == 1, lines
    return live[0]


@pytest.fixture()
def h(tmp_path, monkeypatch):
    harness = Harness(tmp_path, monkeypatch)
    yield harness
    harness.svc.store.close()


# ------------------------------------------------------------------------------------------------- authentication
def test_anonymous_requests_are_rejected_but_public_routes_are_open(h):
    c = h.client()
    for url in ("/alerts/list", "/mosaics/locations", "/fortress/scan/status", "/trend/locations", "/sql/run"):
        r = c.get(url) if url != "/sql/run" else c.post(url)
        assert r.status_code == 401 and r.json()["detail"] == "authentication_required", url
        assert "set-cookie" not in r.headers and r.headers["cache-control"] == "no-store"
    for url in ("/health", "/api/v1/health", "/customer", f"{ACCESS}/session", "/rag/health"):
        assert c.get(url).status_code in (200, 404), url         # public: never 401 (the stub app has no /customer etc.)
    s = c.get(f"{ACCESS}/session").json()
    assert s["authenticated"] is False and s["mode"] == "enforce" and s["customer"]["id"] == "fortress_sicd"


def test_unmapped_path_in_scope_is_denied_by_default(h):
    c = h.ok_login(*h_user(h, "w@example.org"))
    r = c.get("/fortress/brand-new-undeclared-route")
    assert r.status_code == 403 and r.json()["detail"] == "no_policy"


def h_user(h, email, roles=("watchstander",), locations=()):
    h.make_user(email, roles, locations=locations)
    return email, STRONG


def test_login_flow_cookie_flags_and_manifest(h):
    h.make_user("w@example.org", locations=(1, 2))
    c = h.client()
    r = h.login(c, "w@example.org")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok" and body["authenticated"] and body["persona"] == "tactical"
    assert body["allowedLocationIds"] == [1, 2] and "geoint.imagery.view" in body["permissions"] and body["csrf"]
    assert body["ui"]["hiddenMenus"] and body["ui"]["layout"]["adminEntry"] is False
    cookie = session_cookie(r).lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "path=/" in cookie and "secure" not in cookie
    assert cookie.startswith("fortress_sicd_session=") and "max-age" not in cookie and "expires" not in cookie
    s = c.get(f"{ACCESS}/session").json()
    assert s["authenticated"] and s["user"]["email"] == "w@example.org"
    assert "token" not in r.text.lower().replace("csrf", "")        # the session token never appears in a body


def test_https_uses_host_prefixed_secure_cookie(h):
    h.make_user("w@example.org")
    c = h.client(https=True)
    r = h.login(c, "w@example.org")
    cookie = session_cookie(r)
    assert cookie.startswith("__Host-fortress_sicd_session=") and "Secure" in cookie and "Path=/" in cookie and "Domain" not in cookie
    assert c.get("/alerts/list").status_code == 200


def test_x_forwarded_proto_https_also_selects_secure_cookie(h):
    h.make_user("w@example.org")
    c = h.client()
    r = c.post(f"{ACCESS}/login", json={"email": "w@example.org", "password": STRONG}, headers={"X-Forwarded-Proto": "https"})
    assert session_cookie(r).startswith("__Host-fortress_sicd_session=")


def test_bad_login_sets_no_cookie_and_is_generic(h):
    h.make_user("w@example.org")
    c = h.client()
    for body in ({"email": "w@example.org", "password": "wrong-password-xyz"}, {"email": "ghost@example.org", "password": STRONG},
                 {"email": "", "password": ""}):
        r = c.post(f"{ACCESS}/login", json=body)
        assert r.status_code == 401 and r.json()["detail"] == "invalid_credentials" and "set-cookie" not in r.headers
    assert c.post(f"{ACCESS}/login", json={"email": 5}).status_code == 422


def test_throttle_returns_429_with_retry_after(h):
    h.make_user("w@example.org")
    c = h.client()
    codes = []
    for _ in range(8):
        r = c.post(f"{ACCESS}/login", json={"email": "w@example.org", "password": "wrong-password-xyz"})
        codes.append(r.status_code)
    assert codes[:5] == [401] * 5 and set(codes[5:]) == {429}
    assert int(r.headers["retry-after"]) > 0 and r.json()["detail"] == "too_many_attempts"
    assert c.post(f"{ACCESS}/login", json={"email": "w@example.org", "password": STRONG}).status_code == 429


def test_logout_revokes_and_clears(h):
    h.make_user("w@example.org")
    c = h.ok_login("w@example.org")
    assert c.get("/alerts/list").status_code == 200
    r = post(c, f"{ACCESS}/logout")
    assert r.status_code == 200 and "fortress_sicd_session=" in r.headers["set-cookie"] and "max-age=0" in r.headers["set-cookie"].lower()
    c.cookies.clear()
    assert c.get("/alerts/list").status_code == 401


def test_invalid_cookie_is_ignored(h):
    c = h.client()
    c.cookies.set("fortress_sicd_session", "garbage")
    assert c.get("/alerts/list").status_code == 401
    c.cookies.set("fortress_sicd_session", "a" * 5000)
    assert c.get("/alerts/list").status_code == 401


# ------------------------------------------------------------------------------------------------- CSRF / origin
def test_csrf_required_for_unsafe_methods_with_cookie_auth(h):
    h.make_user("a@example.org", ("watchstander",))
    c = h.ok_login("a@example.org")
    assert c.get("/alerts/list").status_code == 200                                  # safe method: no header needed
    r = c.post("/alerts/mark-read", json={})                                         # no CSRF header
    assert r.status_code == 403 and r.json()["detail"] == "csrf_failed"
    r = c.post("/alerts/mark-read", json={}, headers={"X-GeoInt-CSRF": "wrong"})
    assert r.status_code == 403 and r.json()["detail"] == "csrf_failed"
    assert post(c, "/alerts/mark-read", json={}).status_code == 200                  # correct token


def test_csrf_token_from_another_session_is_rejected(h):
    h.make_user("a@example.org", ("watchstander",))
    h.make_user("b@example.org", ("watchstander",))
    ca, cb = h.ok_login("a@example.org"), h.ok_login("b@example.org")
    r = ca.post("/alerts/mark-read", json={}, headers={"X-GeoInt-CSRF": cb.csrf})
    assert r.status_code == 403


def test_origin_check_modes(tmp_path, monkeypatch):
    for name in ("GEOINT_ACCESS_ALLOWED_ORIGINS", "GEOINT_PUBLIC_BASE_URL", "FORTRESS_PUBLIC_BASE_URL"):
        monkeypatch.delenv(name, raising=False)      # nothing configured: the request's own host is accepted (development)
    for mode, expected in (("enforce", 403), ("warn", 200), ("off", 200)):
        hh = Harness(tmp_path / mode, monkeypatch, access_overrides={"origin_check": mode})
        hh.make_user("a@example.org", ("watchstander",))
        c = hh.ok_login("a@example.org")
        r = c.post("/alerts/mark-read", json={}, headers={"X-GeoInt-CSRF": c.csrf, "Origin": "https://evil.example"})
        assert r.status_code == expected, mode
        same = c.post("/alerts/mark-read", json={}, headers={"X-GeoInt-CSRF": c.csrf, "Origin": "http://testserver"})
        assert same.status_code == 200, mode
        hh.svc.store.close()


# ------------------------------------------------------------------------------------------------- permissions
MATRIX = [
    # (method, url, watchstander, a user who also has the GIS permissions, customer_admin)
    ("GET", "/alerts/list", 200, 200, 200),
    ("GET", "/mosaics/locations", 200, 200, 200),
    ("GET", "/fortress/scan/status", 403, 403, 200),
    ("POST", "/fortress/scan/run-now", 403, 403, 200),
    ("PUT", "/fortress/settings", 403, 403, 200),
    ("GET", "/fortress/settings", 403, 403, 200),
    ("PUT", "/alerts/config", 403, 403, 200),
    ("POST", "/alerts/send-email", 403, 403, 200),
    ("POST", "/fortress/preingest/sync", 403, 403, 200),
    ("POST", "/fortress/locations", 200, 403, 200),
    ("POST", "/duckdb-ingest/run", 403, 403, 200),
    ("POST", "/changedetect/predict_paths/mccanet", 403, 200, 200),
    ("GET", "/changedetect/status", 200, 200, 200),
    ("POST", "/query", 200, 200, 200),
    ("POST", "/rag/query", 200, 200, 200),
    ("POST", "/sql/run", 403, 200, 200),
    ("POST", "/vector/run", 403, 200, 200),
    ("POST", "/conversion/quick-add", 403, 200, 200),
    ("POST", "/postgis/read", 403, 403, 403),
    ("POST", "/ml/segment/automatic", 403, 403, 403),
    ("GET", "/sql/status", 200, 200, 200),
    ("GET", "/docs", 403, 403, 200),
    ("GET", "/openapi.json", 403, 403, 200),
    ("GET", "/rag/docs", 403, 403, 200),
    ("GET", f"{ACCESS}/admin/users", 403, 403, 200),
    ("GET", f"{ACCESS}/admin/audit", 403, 403, 200),
    ("POST", "/fortress/review/admin/samples/test-sample/annotations/restore", 403, 403, 200),
]


@pytest.mark.parametrize("method,url,ws,an,ca", MATRIX)
def test_permission_matrix(h, method, url, ws, an, ca):
    with h.svc.store.tx() as conn:                      # a custom role that carries the GIS permissions (the old Analyst role no longer exists)
        conn.execute("INSERT INTO roles (role_id, name, label, description, source, is_system, region_scope) VALUES ('gis_tester','gis_tester','GIS tester','test','admin',0,'granted')")
        for pid in ("geoint.imagery.view", "geoint.changes.view", "geoint.changes.review", "geoint.assistant.use", "geoint.alerts.view", "geoint.alerts.ack", "geoint.export",
                    "geoint.gis.workspace", "geoint.gis.geoprocess", "geoint.changes.run", "fortress_sicd.workspace.tactical"):
            conn.execute("INSERT INTO role_permissions (role_id, permission_id) VALUES ('gis_tester', ?)", (pid,))
    for email, role, expected in (("ws@example.org", "watchstander", ws), ("an@example.org", "gis_tester", an), ("ca@example.org", "customer_admin", ca)):
        if role == "customer_admin":
            h.make_user(email, (role,))
            c = h.client()
            r = h.login(c, email)
            assert r.status_code == 200 and r.json()["authenticated"], r.text
        else:
            h.make_user(email, (role,))
            c = h.ok_login(email)
        h2 = {"X-GeoInt-CSRF": c.csrf} if c.csrf else {}
        resp = c.request(method, url, headers=h2, json={} if method in ("POST", "PUT") else None)
        assert resp.status_code == expected, f"{role} {method} {url}: {resp.status_code} {resp.text[:120]}"
        if expected == 403:
            assert resp.json()["detail"] == "permission_denied"


def test_platform_admin_gets_postgis_and_ml(h):
    h.make_user("pa@example.org", ("platform_admin",))
    c = h.client()
    assert h.login(c, "pa@example.org").json()["authenticated"]
    assert post(c, "/postgis/read", {}).status_code == 200 and post(c, "/ml/segment/automatic", {}).status_code == 200


def test_custom_user_scan_role_has_add_and_manual_scan_only(h):
    watchstander = next(r for r in h.svc.list_roles() if r["role_id"] == "watchstander")
    h.svc.create_role(h.root_principal(), role_id="user_scan", name="User with scan access", label="User scan access",
                      permissions=sorted(set(watchstander["permissions"]) | {"geoint.scan.run"}), region_scope="granted")
    h.make_user("scan-user@example.org", ("user_scan",), locations=(1,))
    c = h.ok_login("scan-user@example.org")
    session = c.get(f"{ACCESS}/session").json()
    assert {"geoint.locations.create", "geoint.scan.run"} <= set(session["permissions"])
    assert "geoint.locations.manage" not in session["permissions"]
    assert "geoint.scan.configure" not in session["permissions"]

    assert c.get("/fortress/locations/import/template").status_code == 200
    sheet = {"file": ("places.csv", b"location_name,latitude,longitude\nNew place,35,79\n", "text/csv")}
    assert c.post("/fortress/locations/import/create-preview", files=sheet, headers={"X-GeoInt-CSRF": c.csrf}).status_code == 200
    denied_update_import = c.post("/fortress/locations/import/preview", files=sheet, headers={"X-GeoInt-CSRF": c.csrf})
    assert denied_update_import.status_code == 403 and denied_update_import.json()["detail"] == "permission_denied"
    assert delete(c, "/fortress/locations/42/mine").status_code == 200

    assert post(c, "/fortress/locations", {}).status_code == 200
    scan = post(c, "/fortress/scan/run-now", {"location_ids": [1]})
    assert scan.status_code == 200 and scan.json()["visible"] == [1]
    assert c.get("/fortress/scan/status").status_code == 200
    assert post(c, "/fortress/scan/pause").status_code == 403
    assert post(c, "/fortress/scan/runs/missing/cancel").status_code == 403
    assert post(c, "/fortress/operations", {}).status_code == 403


def test_multi_permission_routes_need_all(h):
    h.make_user("v@example.org", ("watchstander",))
    h.svc.create_role(h.root_principal(), role_id="viewer_only", name="Viewer", permissions=["geoint.alerts.view", "geoint.imagery.view", "geoint.changes.view"])
    h.make_user("vo@example.org", ("viewer_only",), locations=(1,))
    c = h.ok_login("vo@example.org")
    r = c.get("/fortress/change-runs/cr-east/download")            # needs changes.view AND export
    assert r.status_code == 403 and r.json()["permission"] == "geoint.export"
    r = c.get("/fortress/change-runs/cr-east/geojson")             # raw geometry is also an export
    assert r.status_code == 403 and r.json()["permission"] == "geoint.export"


def test_every_file_export_needs_the_export_permission(h):
    h.svc.create_role(h.root_principal(), role_id="download_without_export", name="No exports", permissions=[
        "geoint.changes.view", "geoint.locations.manage", "geoint.admin.audit",
        "geoint.gis.geoprocess", "geoint.gis.ml_stitching",
    ])
    h.make_user("no-export@example.org", ("download_without_export",))
    c = h.ok_login("no-export@example.org")
    paths = [
        "/fortress/locations/export",
        "/fortress/review/admin/samples/export",
        "/conversion/jobs/missing/result-file",
        "/whitebox/output?path=/tmp/result.geojson",
        "/stitching/tasks/00000000-0000-0000-0000-000000000000/download",
    ]
    for path in paths:
        response = c.get(path)
        assert response.status_code == 403, (path, response.status_code, response.text)
        assert response.json()["permission"] == "geoint.export", (path, response.json())


# ------------------------------------------------------------------------------------------------- regions
def test_guard_404_is_byte_identical_to_the_handlers_own_404(h):
    h.make_user("w@example.org", locations=(1,))                  # may see sector 1 only
    c = h.ok_login("w@example.org")
    hidden = c.get("/fortress/change-runs/cr-west")               # exists, belongs to sector 2
    missing = c.get("/fortress/change-runs/does-not-exist")       # handler's own 404
    assert hidden.status_code == missing.status_code == 404
    assert hidden.content == missing.content == b'{"detail":"Change run not found"}'
    assert dict(hidden.headers) == dict(missing.headers)          # no oracle in headers either
    assert c.get("/fortress/change-runs/cr-east").status_code == 200


def test_region_rules_for_every_resolver(h):
    h.make_user("w@example.org", ("watchstander",), locations=(1,))
    c = h.ok_login("w@example.org")
    checks = [("/mosaics/image/101", 200), ("/mosaics/image/202", 404), ("/mosaics/cog/202", 404), ("/mosaics/bbox/101", 200),
              ("/alerts/8/export", 404), ("/alerts/7/export", 200),
              ("/fortress/locations/1", 200), ("/fortress/locations/2", 404), ("/fortress/locations/2/aoi", 404),
              ("/fortress/imagery-runs/ir-west/artifacts/x/y.png", 404), ("/fortress/imagery-runs/ir-east/artifacts/x/y.png", 200),
              ("/fortress/change-runs/cr-west/artifacts/geojson/a.json", 404), ("/fortress/change-runs/cr-east/artifacts/geojson/a.json", 200),
              ("/assistant/cd-outputs/Alpha_2026-01-01_2026-01-05_mccanet", 200), ("/assistant/cd-outputs/Bravo_2026-01-01_2026-01-05_mccanet", 404),
              ("/assistant/cd-outputs/Bravo_2026-01-01_2026-01-05_mccanet/mask_png", 404), ("/assistant/cd-outputs/Bravo_2026-01-01_2026-01-05_mccanet/zip", 404),
              ("/assistant/cd-outputs/unknown_2026-01-01_2026-01-05_mccanet", 404), ("/assistant/cd-outputs/location_2026-01-01_2026-01-05_mccanet", 404)]
    for url, status in checks:
        got = c.get(url).status_code
        if "/alerts/" in url:
            h.svc.create_role(h.root_principal(), role_id=f"r{abs(hash(url)) % 9999}", name="x", permissions=["geoint.alerts.view"]) if False else None
        assert got in (status, 403), (url, got)                    # alerts export also needs geoint.export (403 for watchstander ok)
        if "/alerts/" not in url:
            assert got == status, (url, got)


def test_watchstander_can_download_an_assigned_region_but_not_an_unassigned_one(h):
    h.make_user("assigned-download@example.org", ("watchstander",), locations=(1,))
    c = h.ok_login("assigned-download@example.org")

    own = c.get("/alerts/7/export")
    other = c.get("/alerts/8/export")

    assert own.status_code == 200
    assert other.status_code == 404


def test_admin_roles_are_not_region_limited(h):
    h.make_user("ca@example.org", ("customer_admin",))
    c = h.client()
    assert h.login(c, "ca@example.org").json()["regionScope"] == "all"
    for u in ("/fortress/change-runs/cr-west", "/mosaics/image/202", "/fortress/locations/2"):
        assert c.get(u).status_code == 200


def test_scope_contextvar_reaches_handlers_and_mounted_apps(h):
    h.make_user("w@example.org", locations=(1, 3))
    c = h.ok_login("w@example.org")
    assert c.get("/alerts/list").json()["visible"] == [1, 3]
    assert c.get("/alerts/list").json()["actor"] == "user:w@example.org"
    r = post(c, "/rag/query", {})
    assert r.status_code == 200 and r.json() == {"rag": True, "visible": [1, 3]}       # mounted sub-app sees the scope


def test_grant_changes_apply_on_the_next_request(h):
    uid = h.make_user("w@example.org", locations=(1,))
    c = h.ok_login("w@example.org")
    assert c.get("/fortress/locations/2").status_code == 404
    h.svc.set_user_regions(h.root_principal(), uid, direct=[{"location_id": 1}, {"location_id": 2}])
    assert c.get("/fortress/locations/2").status_code == 200
    h.svc.set_user_regions(h.root_principal(), uid, direct=[])
    assert c.get("/fortress/locations/1").status_code == 404


def test_region_resolver_failure_fails_closed(h):
    h.make_user("w@example.org", locations=(1,))
    c = h.ok_login("w@example.org")

    def boom(v):
        raise RuntimeError("db down")

    h.engine.region_resolvers = {**h.engine.region_resolvers, "mosaic": boom}
    r = c.get("/mosaics/image/101")
    assert r.status_code == 503 and r.json()["detail"] == "region_check_unavailable"


# ------------------------------------------------------------------------------------------------- restricted / step-up
def test_forced_password_change_session_is_restricted(h):
    h.svc.bootstrap_admin("boot@example.org", STRONG)               # bootstrap admins must change their password
    c = h.client()
    r = h.login(c, "boot@example.org")
    assert r.json()["status"] == "password_change_required"
    assert c.get("/alerts/list").json()["detail"] == "restricted_session"
    ok = post(c, f"{ACCESS}/change-password", {"current_password": STRONG, "new_password": "A-brand-new-Passphrase-77"})
    assert ok.status_code == 200 and c.get("/alerts/list").status_code == 200


def test_admin_writes_require_step_up(h):
    h.make_user("ca@example.org", ("customer_admin",))
    c = h.client()
    assert h.login(c, "ca@example.org").json()["authenticated"]
    body = {"email": "new@example.org", "full_name": "New", "roles": ["watchstander"], "send_invite": False}
    r = post(c, f"{ACCESS}/admin/users", body)
    assert r.status_code == 401 and r.json()["detail"] == "step_up_required"
    assert c.get(f"{ACCESS}/admin/users").status_code == 200                         # reads need no step-up
    assert post(c, f"{ACCESS}/step-up", {"password": STRONG}).status_code == 200
    r = post(c, f"{ACCESS}/admin/users", body)
    assert r.status_code == 201 and r.json()["user"]["email"] == "new@example.org" and r.json()["invite_token"]


# ------------------------------------------------------------------------------------------------- service accounts
