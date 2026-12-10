"""Places from Excel: export the list, add rows, upload. New names are added (with who added them), existing ones updated."""
from __future__ import annotations

import asyncio
import io

import pytest
from fastapi import FastAPI, UploadFile
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from geoint import sdk
from geoint.modules.medium_resolution.store import schema
from fortress.api.routes import ImportCommitRequest, delete_own_location, import_create_commit, import_create_preview, router
from geoint.sdk import ModuleManifest, scope
from geoint.sdk.scope import Scope

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class Backend:
    def __init__(self):
        self.rows = {1: "Alpha"}
        self.registered = []

    def locations(self, source):
        return [{"location_id": i, "location_name": n} for i, n in self.rows.items()] if source == "historical" else []

    def unregister_location(self, location_id):
        self.rows.pop(location_id, None)

    def register_location(self, **kw):
        self.registered.append(kw)
        self.rows[kw["location_id"]] = kw["name"]


@pytest.fixture()
def api(tmp_path, monkeypatch):
    db = tmp_path / "ops.duckdb"
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(db))
    monkeypatch.setenv("GEOINT_MASTER_DB_PATH", str(tmp_path / "master.duckdb"))
    schema._SCHEMA_READY.clear()
    schema.ensure_schema(db)
    backend = Backend()
    sdk.set_current(sdk.CustomerRuntime(manifest=ModuleManifest(id="t", display_name="T", version="1", requires_sdk=">=1.0,<2", mosaic_backend=backend)))
    app = FastAPI()
    app.include_router(router)
    yield TestClient(app), backend
    sdk.reset()


def _sheet(rows, header=("location_name", "latitude", "longitude", "radius_m")) -> bytes:
    wb = Workbook()
    wb.active.append(list(header))
    for r in rows:
        wb.active.append(list(r))
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _upload(c, content: bytes, name="places.xlsx"):
    return c.post("/fortress/locations/import/preview", files={"file": (name, content, XLSX)})


def test_new_names_are_previewed_as_new_and_added_on_save(api):
    c, backend = api
    p = _upload(c, _sheet([("North Pass", 34.5, 78.25, 2500), ("South Pass", "33.0", "77.5", None)])).json()
    assert p["counts"]["new"] == 2 and p["requires_commit"] is True
    assert all(r["status"] == "new" for r in p["rows"])
    done = c.post("/fortress/locations/import/commit", json={"import_id": p["import_id"]}).json()
    assert done["added"] == 2 and done["skipped"] == 0
    names = {l["location_name"]: l for l in c.get("/fortress/locations").json()}
    assert {"North Pass", "South Pass"} <= set(names)
    assert names["North Pass"]["radius_m"] == 2500 and names["South Pass"]["radius_m"] == 3000        # empty radius = the default
    assert names["North Pass"]["created_by"] == "api" and names["North Pass"]["source"] == "ui"       # who added it is kept
    assert {r["name"] for r in backend.registered} == {"North Pass", "South Pass"}                    # visible to the catalog at once


def test_a_name_twice_in_one_file_is_a_problem_and_left_out(api):
    c, _ = api
    p = _upload(c, _sheet([("Dup Place", 30, 78, 3000), ("dup  place", 31, 79, 3000), ("Other", 32, 80, 3000)])).json()
    assert p["counts"]["new"] == 2 and p["counts"]["rejected"] == 1
    done = c.post("/fortress/locations/import/commit", json={"import_id": p["import_id"]}).json()
    assert done["added"] == 2 and done["skipped"] == 1


def test_a_name_that_exists_in_the_catalog_is_skipped_not_duplicated(api):
    c, _ = api
    p = _upload(c, _sheet([("Alpha", 30, 78, 3000), ("Fresh", 31, 79, 3000)])).json()
    done = c.post("/fortress/locations/import/commit", json={"import_id": p["import_id"]}).json()
    assert done["added"] == 1 and done["skipped"] == 1 and "already exists" in done["skipped_rows"][0]["error"]


def test_bad_rows_are_reported_and_a_file_with_nothing_usable_is_refused(api):
    c, _ = api
    p = _upload(c, _sheet([("Bad Lat", 95, 78, 3000), ("No Coords", None, None, 3000)])).json()
    assert p["counts"]["rejected"] == 2 and p["requires_commit"] is False
    assert c.post("/fortress/locations/import/commit", json={"import_id": p["import_id"]}).status_code == 400


def test_a_file_without_the_needed_columns_is_refused(api):
    c, _ = api
    assert _upload(c, _sheet([("X", 1)], header=("location_name", "notes"))).status_code == 400
    assert _upload(c, b"not a sheet", "places.txt").status_code == 400


def test_the_export_is_a_real_excel_file_that_can_be_uploaded_again(api):
    c, _ = api
    c.post("/fortress/locations", json={"location_name": "Round Trip", "center_lat": 30.5, "center_lon": 78.5, "radius_m": 1200})
    r = c.get("/fortress/locations/export")
    assert r.status_code == 200 and r.headers["content-type"].startswith(XLSX) and "attachment" in r.headers["content-disposition"]
    ws = load_workbook(io.BytesIO(r.content)).active
    header = [cell.value for cell in ws[1]]
    assert header[:6] == ["location_name", "latitude", "longitude", "radius_m", "timezone", "active"] and "added_by" in header
    assert [cell.value for cell in ws[2]][0] == "Round Trip"
    # the same file goes back in: the place already exists, so it is an update (here: nothing changes), not a duplicate
    p = _upload(c, r.content).json()
    assert p["counts"]["valid"] == 1 and p["counts"]["new"] == 0
    assert c.post("/fortress/locations/import/commit", json={"import_id": p["import_id"]}).json()["unchanged"] == 1


def test_the_template_has_an_example_row_and_a_how_to_page(api):
    c, _ = api
    wb = load_workbook(io.BytesIO(c.get("/fortress/locations/export?template=true").content))
    assert wb.sheetnames == ["Places", "How to fill"] and wb["Places"].max_row == 2


def test_create_only_import_adds_new_places_but_never_updates_existing(api):
    c, backend = api
    scope.set_password_confirmer(lambda user_id, password: "ok" if password == "right" else "bad")   # a region-limited user re-enters their password to commit
    token = scope.set_scope(Scope(actor="user:member@example.org", user_id="member", locations=frozenset({1})))
    try:
        upload = UploadFile(filename="places.xlsx", file=io.BytesIO(_sheet([
            ("Alpha", 30, 78, 9000), ("Fresh place", 31, 79, 2500),
        ])))
        preview = asyncio.run(import_create_preview(upload))
        assert preview["counts"]["new"] == 1 and preview["counts"]["rejected"] == 1
        assert preview["requires_commit"] is True
        with pytest.raises(Exception) as refused:
            import_create_commit(ImportCommitRequest(import_id=preview["import_id"], password="wrong"))
        assert getattr(refused.value, "status_code", None) == 403                    # a wrong password saves nothing
        done = import_create_commit(ImportCommitRequest(import_id=preview["import_id"], password="right"))
        assert done["added"] == 1 and done["changed"] == 0 and done["skipped"] == 1
        assert backend.rows[1] == "Alpha"
        from fortress.api.routes import _location_rows
        fresh = next(row for row in schema.with_ops_read(lambda conn: _location_rows(conn)) if row["location_name"] == "Fresh place")
        assert fresh["created_by"] == "user:member@example.org"

        wrong = scope.set_scope(Scope(actor="user:other@example.org", user_id="other", locations=frozenset({fresh["location_id"]})))
        with pytest.raises(Exception) as denied:
            delete_own_location(fresh["location_id"])
        assert getattr(denied.value, "status_code", None) == 404
        scope.reset_scope(wrong)
        removed = delete_own_location(fresh["location_id"])
        assert removed.status_code == 204
        assert not any(row["location_name"] == "Fresh place" for row in schema.with_ops_read(lambda conn: _location_rows(conn)))
    finally:
        scope.reset_scope(token)
        scope.set_password_confirmer(None)


# ------------------------------------------------------------------------------------------------ the adder can see what they added
def test_the_person_who_adds_places_is_told_to_the_access_layer():
    got = []
    scope.on_locations_created(lambda user_id, ids: got.append((user_id, ids)))
    token = scope.set_scope(scope.Scope(actor="user:a@x.org", user_id="u1", locations=frozenset({1}), enforcing=True))
    try:
        scope.locations_created([7, 8])
    finally:
        scope.reset_scope(token)
    assert got[-1] == ("u1", [7, 8])
    token = scope.set_scope(scope.Scope(actor="user:root", user_id="u2", locations=None, enforcing=True))     # sees every place already
    try:
        n = len(got)
        scope.locations_created([9])
    finally:
        scope.reset_scope(token)
    assert len(got) == n
    scope._created_hooks.clear()
